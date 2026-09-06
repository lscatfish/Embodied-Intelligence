# SPDX-License-Identifier: Apache-2.0
"""渲染档案存取服务对象（issue #1410：设备档案 profile 系统的存储层）。

本模块是 **profile 的唯一文件 I/O 层**（与 `store/layout_store.py` 平行）：
`ProfileStore` 把一份命名渲染档案序列化为 `data/sim_profiles/<名>.yaml`
（save/load/list/delete + `active.txt` 激活指针），消费方（runner 启动装配、
后续 #1411 面板路由）只吃 `ProfileData` DTO，不做 I/O。

档案字段口径与分工：

- `camera` 节：`focal` / `distortion` / `exposure` / `grain` /
  `horizontal_fov_deg` 五键。
  `distortion` 实测值（k1/k2/p1/p2/k3，OpenCV 惯例次序，键序固定），喂
  `RenderState` 畸变初值；`horizontal_fov_deg` 为相机水平视场角（度，
  #1413 与焦距同一语义：物理变焦，喂 RenderState 视场角初值，默认 60°、
  校验单一实现 `config/mount.validate_camera_fov`）；`exposure` 为通光量
  （线性域曝光增益，#1414，喂 RenderState 曝光初值，默认 1.0、范围 0.25~4.0、
  校验单一实现 `config/mount.validate_exposure`——旧档案的 exposure 空映射
  占位（{}）按默认 1.0 兼容加载，不判损坏）；`grain` 为出图颗粒幅度
  （线性域均匀亮度噪声 ±，#1419，喂 RenderState 颗粒初值，默认 0.012 对齐
  真机实测、范围 0.0~0.05、校验单一实现 `config/mount.validate_grain`——
  缺键按默认兼容加载，不判损坏）；`focal` 为预留节，当前占位为空映射；
- `tray_print` 节：`ring_line_width`（托盘框线线宽，米，默认 0.2mm，#1350）；
- `materials` 节：{surface: 材质档案名}，surface 白名单与 config/mount.py
  同源（`MATERIAL_SURFACES`）；
- `blocks` 节：{color: {height}}，逐块高度（米，#1422）——颜色名限定九色
  （BlockColor 值，未知颜色拒绝）、height 经 `world/entities.validate_block_height`
  单源校验（有限正数、10~60mm 量程）；空映射 = 未覆盖（世界块取默认布局高度）；
  **缺 blocks 键兼容旧档案**（#1409/#1422 之间生成的档案节内为空映射占位，
  缺键按空映射加载不判损坏，与 camera 节 fov/exposure 缺键兼容同一口径；
  新写出的档案始终含该键——save 侧 DTO 必含）。

**与 simulator.yaml 的关系**：profile 覆盖畸变/线宽/材质三个渲染面，lighting/
render/camera 安装外参等仍从 simulator.yaml 加载（`config/mount.py`）；simulator.yaml
里的畸变/线宽旧键经 `config/mount.migrate_legacy_knobs`（#1412）启动搬迁进档案。
`merge_into_active` 是「读激活档案 → 覆盖给定节 → 写回」的全仓单源实现（#1412
评审 P1-1），面板 save 端点与旧键搬迁共用。

激活指针：`<root>/active.txt` 记录当前激活档案名（同 layout_store last.txt 模式）；
`load_active` 指针缺失 → `default` 档案缺失则补建、已存在只补写指针不覆盖（对齐
runtime_config「缺失补默认、存在即跳过」——用户对 default 档案的定制不被指针丢失
重置）+ 警告（口径：active.txt 缺失视为无指针 → 补默认；指针指向的档案缺失/损坏
→ SimulatorError 原样抛出，不静默回退）。作为唯一 I/O 层，本模块把 OS 层读失败
（文件被独占/ACL 异常/磁盘错误）收敛为 SimulatorError（`read_active` 视为失效指针
返回 None），对外不泄漏 OSError。

**异步消费方义务**（仓库强制：禁止在事件循环中调用阻塞 I/O）：本模块为同步
API——异步消费方（#1411 之后的 web 路由）必须经 `asyncio.to_thread` 下放
（同 layout_store.write_snapshot 分工：磁盘 I/O 不进事件循环）。

**序列化取舍**：用 `yaml.safe_dump` 整写整读（同 layout.yaml 口径）——档案是机器
整体重写、无用户注释/未知节需保留；与 config/mount.py 的 ruamel round-trip
（保留 simulator.yaml 人工注释）是两种正当风格，此处取整写整读更简单直接。
数值/映射校验辅助与 layout_store 共享（`num`/`mapping`/`require` 单一实现）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType

import yaml

from simulator.config.mount import (
    CAMERA_LENS_KEYS,
    DEFAULT_CAMERA_FOV_DEG,
    DEFAULT_EXPOSURE,
    DEFAULT_GRAIN,
    DEFAULT_MATERIALS,
    DEFAULT_TRAY_LINE_WIDTH_M,
    MATERIAL_SURFACES,
    validate_camera_fov,
    validate_exposure,
    validate_grain,
    validate_tray_line_width,
)
from simulator.store.layout_store import mapping, num, require
from simulator.world.entities import BlockColor, validate_block_height
from simulator.world.errors import SimulatorError

# 档案根目录：锚定仓库根（本文件位于 <root>/src/simulator/store/profile_store.py），
# 不随启动工作目录漂移（同 LAYOUT_DIR_DEFAULT 手法）。data/ 已整体 gitignore。
PROFILE_DIR_DEFAULT = Path(__file__).resolve().parents[3] / "data" / "sim_profiles"
# 每份档案 = <root>/<名>.yaml + 激活指针文件名
PROFILE_FILE_SUFFIX = ".yaml"
ACTIVE_FILE = "active.txt"
# 缺失指针时自动创建的内置默认档案名
DEFAULT_PROFILE_NAME = "default"
# 档案名白名单：中英文字母/数字/下划线/连字符，长度 1-32（文件系统安全过滤）
_PROFILE_NAME_RE = re.compile(r"^[0-9A-Za-z_\-\u4e00-\u9fff]{1,32}$")
# camera 节子键白名单（focal 为预留节，当前仅空映射合法；exposure 为 #1414
# 通光量数值键（线性域曝光增益）；grain 为 #1419 出图颗粒幅度数值键（线性域 ±）；
# horizontal_fov_deg 为 #1413 相机水平视场角，度）
_CAMERA_KEYS = ("focal", "distortion", "exposure", "grain", "horizontal_fov_deg")
# camera 节内的映射子键（exposure/grain/horizontal_fov_deg 是数值键，不从 _CAMERA_KEYS 泛化）
_CAMERA_MAPPING_KEYS = ("focal", "distortion")
# 畸变五系数键序（OpenCV 惯例次序，键序单一来源 = config/mount.CAMERA_LENS_KEYS，
# issue #1412 评审遗留 S-4：load 消费/merge_into_active 落位/档案 schema/runner
# 装配共用同一份定义，防止两份键序漂移导致畸变静默错位）；名字保留
# DISTORTION_KEYS 供档案域消费方（runner 装配、键序契约测试）沿用
DISTORTION_KEYS = CAMERA_LENS_KEYS
# 顶层节白名单
_PROFILE_SECTIONS = ("version", "camera", "tray_print", "materials", "blocks")

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProfileData:
    """一份已校验的渲染档案纯数据（不碰 I/O 的 DTO）。

    - `camera`：{focal: {}, distortion: {k1..k3: float}, exposure: float,
      grain: float, horizontal_fov_deg: float}；
    - `tray_print`：{ring_line_width: float}；
    - `materials`：{surface: 材质档案名}；
    - `blocks`：{color: {height: float}}，逐块高度（米，#1422——颜色名=九色
      BlockColor 值、height 经 validate_block_height 校验；空映射 = 未覆盖）。

    值全部经 `load_data`/`save` 校验（MappingProxyType 冻结）；默认档案由
    `default_profile()` 构造（现行各默认值汇聚）。
    """

    camera: Mapping[str, Mapping[str, object]]
    tray_print: Mapping[str, object]
    materials: Mapping[str, str]
    blocks: Mapping[str, Mapping[str, object]]


def default_profile() -> ProfileData:
    """内置默认档案：畸变全零、线宽默认 0.2mm、相机视场角 60°、通光量 1.0、
    颗粒 0.012、材质默认两节（与 simulator.yaml 各节现行默认一致，config/mount.py
    单一来源——改默认只动 mount.py）。"""
    return ProfileData(
        camera=MappingProxyType(
            {
                "focal": MappingProxyType({}),  # 预留
                "distortion": MappingProxyType({key: 0.0 for key in DISTORTION_KEYS}),
                "exposure": DEFAULT_EXPOSURE,  # #1414 通光量（线性域曝光增益）
                "grain": DEFAULT_GRAIN,  # #1419 出图颗粒幅度（线性域 ±，对齐真机实测）
                "horizontal_fov_deg": DEFAULT_CAMERA_FOV_DEG,  # #1413
            }
        ),
        tray_print=MappingProxyType({"ring_line_width": DEFAULT_TRAY_LINE_WIDTH_M}),
        materials=MappingProxyType(dict(DEFAULT_MATERIALS)),
        blocks=MappingProxyType({}),  # #1422 空映射 = 未覆盖（世界块取默认布局高度）
    )


def _effective_exposure(raw: object, path: Path) -> float:
    """camera.exposure 兼容解析（#1414）：键自旧 schema 的**空映射占位**（{}）
    迁移为数值——缺键/空映射按默认 1.0 加载不判损坏（与 #1413
    horizontal_fov_deg 缺键兼容同一口径；拒绝会令全部既有档案启动失败）；
    其余（非数值/越界/非空映射）经 validate_exposure 单一实现抛 SimulatorError。
    """
    if raw is None or raw == {}:
        return DEFAULT_EXPOSURE
    return validate_exposure(raw, where=f"{path}: camera.exposure")


def _effective_grain(raw: object, path: Path) -> float:
    """camera.grain 兼容解析（#1419）：**缺键兼容旧档案**——#1419 之前生成的
    档案无此键，按默认 0.012 加载不判损坏（与 #1413 fov / #1414 exposure 缺键
    兼容同一口径；拒绝会令全部既有档案启动失败）；值非法（非数值/越界）经
    validate_grain 单一实现抛 SimulatorError。
    """
    if raw is None:
        return DEFAULT_GRAIN
    return validate_grain(raw, where=f"{path}: camera.grain")


def _validate_block_spec(color: object, spec: object, path: Path) -> None:
    """blocks 节单条校验（load/save 同源，#1422）：颜色名合法（九色 BlockColor 值，
    未知颜色拒绝）+ 值必须是恰好含 height 键的映射 + height 经
    `world/entities.validate_block_height` 单源校验（有限正数、10~60mm 量程，
    越界/非数值 SimulatorError 带路径）。"""
    if not isinstance(color, str) or not color.strip():
        raise SimulatorError(f"{path}: `blocks` 键必须是颜色名（非空字符串），得到 {color!r}")
    try:
        BlockColor(color)
    except ValueError:
        valid = ", ".join(c.value for c in BlockColor)
        raise SimulatorError(f"{path}: `blocks.{color}` 颜色名非法（合法颜色：{valid}）") from None
    if not isinstance(spec, Mapping):
        raise SimulatorError(f"{path}: `blocks.{color}` 必须是键值映射（含 height 键，#1422）")
    # 共享 mapping() 校验辅助只认 dict（防未知键白名单查找）：DTO 侧的
    # MappingProxyType 先 dict() 归一（yaml 原始 dict 同路径无副作用）
    height_map = mapping(dict(spec), path, f"blocks.{color}", ("height",))
    height = num(require(height_map, path, "height"), path, f"blocks.{color}.height")
    validate_block_height(height, where=f"{path}: blocks.{color}.height")


class ProfileStore:
    """渲染档案存取服务对象（唯一文件 I/O 层，issue #1410）。

    root 为档案根目录（默认 `data/sim_profiles/`，测试可注入 tmp_path）。每份档案 =
    `<root>/<名>.yaml`（单文件，无子目录）；激活指针在 `<root>/active.txt`。
    save/load/delete/write_active 均做命名白名单校验（`_check_name`），非法名抛
    SimulatorError；save 与 load 走同一份校验（能保存就能载入）。
    """

    def __init__(self, root: Path = PROFILE_DIR_DEFAULT) -> None:
        self.root = Path(root)

    # ---------- 命名安全过滤（文件系统白名单） ----------

    @staticmethod
    def _check_name(name: str) -> None:
        if not isinstance(name, str) or not _PROFILE_NAME_RE.fullmatch(name):
            raise SimulatorError(f"非法档案名 {name!r}：档案名仅允许中英文字母/数字/下划线/连字符，长度 1-32")

    # ---------- 序列化与校验 ----------

    @staticmethod
    def _validate_data(data: ProfileData, path: Path) -> None:
        """ProfileData 结构校验（save 前把关，与 load 侧 `_validate` 同口径）：四节
        均须为键值映射、camera 含 focal/distortion（distortion 五键齐全）、exposure
        与 horizontal_fov_deg（0.25~4.0 / 40~80° 范围，validate_exposure /
        validate_camera_fov 单一实现）、tray_print 含 ring_line_width、blocks 每个
        值为映射——畸形 DTO（调用方任意构造的公开 dataclass）一律 SimulatorError
        带目标路径，不泄漏裸 KeyError/TypeError。"""
        for key in ("camera", "tray_print", "materials", "blocks"):
            if not isinstance(getattr(data, key), Mapping):
                raise SimulatorError(f"{path}: `{key}` 必须是键值映射")
        camera = data.camera
        for key in _CAMERA_MAPPING_KEYS:
            if key not in camera or not isinstance(camera[key], Mapping):
                raise SimulatorError(f"{path}: `camera.{key}` 必须是键值映射")
        for key in DISTORTION_KEYS:
            if key not in camera["distortion"]:
                raise SimulatorError(f"{path}: `camera.distortion` 缺少 `{key}` 键")
        if "horizontal_fov_deg" not in camera:
            raise SimulatorError(f"{path}: `camera` 缺少 `horizontal_fov_deg` 键")
        validate_camera_fov(camera["horizontal_fov_deg"], where=f"{path}: camera.horizontal_fov_deg")
        if "exposure" not in camera:
            raise SimulatorError(f"{path}: `camera` 缺少 `exposure` 键")
        validate_exposure(camera["exposure"], where=f"{path}: camera.exposure")
        if "grain" not in camera:
            raise SimulatorError(f"{path}: `camera` 缺少 `grain` 键")
        validate_grain(camera["grain"], where=f"{path}: camera.grain")
        if "ring_line_width" not in data.tray_print:
            raise SimulatorError(f"{path}: `tray_print` 缺少 `ring_line_width` 键")
        for color, spec in data.blocks.items():
            _validate_block_spec(color, spec, path)

    @staticmethod
    def _to_yaml(data: ProfileData) -> dict:
        """ProfileData → 纯 dict（yaml.safe_dump 可直接序列化；结构契约同 load 白名单）。

        调用方（save）必须先过 `_validate_data`——本方法按契约以字典键直接取值，
        不再做异常收敛。"""
        return {
            "version": 1,
            "camera": {
                **{key: dict(data.camera[key]) for key in _CAMERA_MAPPING_KEYS},
                "exposure": data.camera["exposure"],
                "grain": data.camera["grain"],
                "horizontal_fov_deg": data.camera["horizontal_fov_deg"],
            },
            "tray_print": {"ring_line_width": data.tray_print["ring_line_width"]},
            "materials": dict(data.materials),
            "blocks": {color: dict(spec) for color, spec in data.blocks.items()},
        }

    @staticmethod
    def _validate(raw: object, path: Path) -> None:
        """档案结构校验（load 读文件与 save 写盘同源）：顶层映射 + 节白名单 +
        (a) 未知键拒绝；(b) 数值有限性（`.nan`/`.inf`，#1103 同族问题）；
        (c) 缺必填键拒绝——损坏一律 SimulatorError 带路径。"""
        if not isinstance(raw, dict):
            raise SimulatorError(f"{path}: 顶层必须是键值映射（{_PROFILE_SECTIONS} 各节）")
        mapping(raw, path, "顶层", _PROFILE_SECTIONS)
        if raw.get("version") != 1:
            raise SimulatorError(f"{path}: 不支持的档案版本: {raw.get('version')!r}（当前仅支持 version 1）")
        camera = mapping(require(raw, path, "camera"), path, "camera", _CAMERA_KEYS)
        # focal 为预留节：允许键集为空（未知键拒绝），后续票扩展白名单时
        # 同步本处
        mapping(require(camera, path, "focal"), path, "camera.focal", ())
        distortion = mapping(require(camera, path, "distortion"), path, "camera.distortion", DISTORTION_KEYS)
        for key in DISTORTION_KEYS:
            num(require(distortion, path, key), path, f"camera.distortion.{key}")
        # camera.exposure（#1414）：**缺键/旧空映射占位（{}）兼容旧档案**——
        # #1414 之前生成的档案 exposure 为预留空映射，按默认 1.0 加载不判损坏
        # （拒绝会让全部既有档案启动失败，与 #1413 fov 缺键兼容同一红线）；
        # 值非法（非数值/越界）仍 SimulatorError。
        _effective_exposure(camera.get("exposure"), path)
        # camera.grain（#1419）：**缺键兼容旧档案**按默认 0.012 加载不判损坏
        # （与 fov/exposure 缺键兼容同一红线）；值非法（非数值/越界）仍
        # SimulatorError。save 侧要求 DTO 必含该键（_validate_data）。
        _effective_grain(camera.get("grain"), path)
        # camera.horizontal_fov_deg（#1413）：**缺键兼容旧档案**——#1413 之前生成的
        # 档案无此键，按默认 60° 加载不判损坏（拒绝会让全部既有档案启动失败，违背
        # 「默认行为不变」红线）；值非法（越界/非数值）仍 SimulatorError。save 侧面
        # 要求 DTO 必含该键（_validate_data）——新写出的档案永远完整。
        fov_raw = camera.get("horizontal_fov_deg", DEFAULT_CAMERA_FOV_DEG)
        validate_camera_fov(fov_raw, where=f"{path}: camera.horizontal_fov_deg")
        tray_print = mapping(require(raw, path, "tray_print"), path, "tray_print", ("ring_line_width",))
        width = num(require(tray_print, path, "ring_line_width"), path, "tray_print.ring_line_width")
        # 可调范围 0.1~0.6mm 校验复用 config/mount.validate_tray_line_width 单一实现
        # （#1350；ST-4：越界值 save 即拒，不落到 RenderState 才补刀）
        validate_tray_line_width(width, where=f"{path}: tray_print.ring_line_width")
        materials = mapping(require(raw, path, "materials"), path, "materials", MATERIAL_SURFACES)
        for surface, name in materials.items():
            if not isinstance(name, str) or not name.strip():
                raise SimulatorError(f"{path}: `materials.{surface}` 必须是非空字符串（材质档案名），得到 {name!r}")
        blocks = raw.get("blocks", {})  # #1422 缺键兼容旧档案：缺 blocks 键按空映射（未覆盖）加载
        if not isinstance(blocks, dict):
            raise SimulatorError(f"{path}: `blocks` 必须是键值映射（每个值含 height 键，#1422）")
        for color, spec in blocks.items():
            _validate_block_spec(color, spec, path)

    # ---------- 保存 ----------

    def save(self, name: str, data: ProfileData) -> None:
        """保存档案（<root>/<名>.yaml 整写）：命名校验 → 结构校验（`_validate_data`，
        畸形 DTO 收敛为 SimulatorError）→ 同源校验（与 load 同一白名单/数值/范围
        规则，杜绝「能写进文件却读不回来」）→ 写盘。父目录缺失自动建。
        """
        self._check_name(name)
        path = self.root / f"{name}{PROFILE_FILE_SUFFIX}"
        self._validate_data(data, path)
        raw = self._to_yaml(data)
        self._validate(raw, path)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            path.write_text(
                yaml.safe_dump(raw, sort_keys=False, allow_unicode=True, default_flow_style=False),
                encoding="utf-8",
            )
        except OSError as exc:
            raise SimulatorError(f"{path}: 档案写入失败：{exc}") from exc

    # ---------- 读取与校验 ----------

    def load_data(self, name: str) -> ProfileData:
        """读取并严格校验一份档案 → ProfileData（纯数据）。

        命名校验（防路径穿越）→ 文件缺失/非法 YAML/顶层非映射/未知键/缺必填键/
        数值类型非法（bool 不是数）或非有限（`.nan`/`.inf`）→ 一律 SimulatorError
        带文件路径；OS 层读失败同属「档案不可恢复」族，收敛为 SimulatorError。
        """
        self._check_name(name)
        path = self.root / f"{name}{PROFILE_FILE_SUFFIX}"
        if not path.exists():
            raise SimulatorError(f"{path}: 档案不存在")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise SimulatorError(f"{path}: YAML 解析失败：{exc}") from exc
        except OSError as exc:
            raise SimulatorError(f"{path}: 档案读取失败：{exc}") from exc
        self._validate(raw, path)
        camera = raw["camera"]
        distortion = camera["distortion"]
        tray_print = raw["tray_print"]
        materials = raw["materials"]
        blocks = raw.get("blocks", {})  # #1422 缺键兼容旧档案（_validate 已按空映射通过）
        return ProfileData(
            camera=MappingProxyType(
                {
                    "focal": MappingProxyType(dict(camera["focal"])),
                    "distortion": MappingProxyType({key: float(distortion[key]) for key in DISTORTION_KEYS}),
                    # _validate 已按缺键/空映射默认 1.0 兼容旧档案：此处取值恒为浮点
                    "exposure": _effective_exposure(camera.get("exposure"), path),
                    # _validate 已按缺键默认 0.012 兼容旧档案：此处取值恒为浮点
                    "grain": _effective_grain(camera.get("grain"), path),
                    # _validate 已按缺键默认 60° 兼容旧档案：此处取值恒为浮点
                    "horizontal_fov_deg": float(camera.get("horizontal_fov_deg", DEFAULT_CAMERA_FOV_DEG)),
                }
            ),
            tray_print=MappingProxyType({"ring_line_width": float(tray_print["ring_line_width"])}),
            materials=MappingProxyType(dict(materials)),
            blocks=MappingProxyType({color: MappingProxyType(dict(spec)) for color, spec in blocks.items()}),
        )

    def list_profiles(self) -> list[str]:
        """列出 root 下的档案名（<名>.yaml 的 stem，排序）。非 yaml 文件不列出；
        root 不存在 → []；root 存在但 OS 层读失败（权限/ACL/独占）→ SimulatorError
        带路径（本模块 docstring 收敛承诺，ST-5）。"""
        if not self.root.exists():
            return []
        try:
            return sorted(
                child.stem for child in self.root.iterdir() if child.is_file() and child.suffix == PROFILE_FILE_SUFFIX
            )
        except OSError as exc:
            raise SimulatorError(f"{self.root}: 档案目录读取失败：{exc}") from exc

    def delete(self, name: str) -> None:
        """删除档案；若删除的是激活指针指向的档案则指针一并清除。"""
        self._check_name(name)
        target = self.root / f"{name}{PROFILE_FILE_SUFFIX}"
        if not target.exists():
            raise SimulatorError(f"档案不存在: {name}")
        try:
            target.unlink()
        except OSError as exc:
            raise SimulatorError(f"{target}: 档案删除失败：{exc}") from exc
        if self.read_active() == name:
            self.clear_active()

    # ---------- 激活指针 ----------

    def read_active(self) -> str | None:
        """读取激活指针（<root>/active.txt 单行）；缺失/空/目录不存在 → None。"""
        path = self.root / ACTIVE_FILE
        if not path.exists():
            return None
        try:
            return path.read_text(encoding="utf-8").strip() or None
        except OSError:
            # 指针文件存在但读不出（权限/占用）→ 视为失效指针（None → 补默认档案），
            # 不让 OSError 在启动恢复路径上击溃启动
            return None

    def write_active(self, name: str) -> None:
        """写激活指针（先做命名白名单校验，防 `..`/绝对路径写入指针文件）。"""
        self._check_name(name)
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            (self.root / ACTIVE_FILE).write_text(name, encoding="utf-8")
        except OSError as exc:
            raise SimulatorError(f"{self.root / ACTIVE_FILE}: 激活指针写入失败：{exc}") from exc

    def clear_active(self) -> None:
        """清除激活指针（存在则删）。"""
        path = self.root / ACTIVE_FILE
        if path.exists():
            try:
                path.unlink()
            except OSError as exc:
                raise SimulatorError(f"{path}: 激活指针清除失败：{exc}") from exc

    # ---------- 激活档案载入（缺失补默认、损坏抛错） ----------

    def load_active(self) -> ProfileData:
        """读激活档案（启动装配便捷入口）：active.txt 缺失 → `default` 档案缺失则
        补建（default_profile()）+ 警告；档案已存在则**只补写指针、不覆盖**（对齐
        runtime_config「缺失补默认、存在即跳过」：用户经 #1411 对 default 档案的
        定制不被指针丢失重置，补充写指针后返回磁盘上的既有档案）；指针指向的
        档案缺失/损坏 → SimulatorError 原样抛出，不静默回退（损坏抛错）。
        """
        name = self.read_active()
        if name is None:
            default_path = self.root / f"{DEFAULT_PROFILE_NAME}{PROFILE_FILE_SUFFIX}"
            if default_path.exists():
                _log.warning(
                    "sim_profiles 激活指针缺失（%s），已重建指向默认档案 %r（档案保留原有内容）",
                    self.root / ACTIVE_FILE,
                    DEFAULT_PROFILE_NAME,
                )
                self.write_active(DEFAULT_PROFILE_NAME)
                return self.load_data(DEFAULT_PROFILE_NAME)
            _log.warning(
                "sim_profiles 激活指针缺失（%s），已创建默认档案 %r", self.root / ACTIVE_FILE, DEFAULT_PROFILE_NAME
            )
            self.save(DEFAULT_PROFILE_NAME, default_profile())
            self.write_active(DEFAULT_PROFILE_NAME)
            return default_profile()
        return self.load_data(name)

    # ---------- 激活档案合并写回（单源读-改-写，issue #1412） ----------

    def merge_into_active(
        self,
        *,
        distortion: tuple[float, float, float, float, float] | None = None,
        ring_line_width: float | None = None,
        horizontal_fov_deg: float | None = None,
        exposure: float | None = None,
        grain: float | None = None,
        block_heights: Mapping[str, float] | None = None,
    ) -> None:
        """把给定渲染节的当前值合并写入激活档案（「读-改-写」全仓唯一实现，#1412）。

        三步：`load_active()` 读激活档案（指针缺失自动补 default + 写指针，与启动
        装配同口径）→ 只覆盖给定节（`distortion` 五系数按 `CAMERA_LENS_KEYS` 键序
        组装、`ring_line_width` 单键、`horizontal_fov_deg` 单键、`exposure` 单键
        （#1414）、`grain` 单键（#1419）、`block_heights` 逐色 {color: height}（#1422——只覆盖给定颜色，
        其余颜色与未覆盖节保留原值；颜色名/量程校验在下游 save 侧同源把关）；
        focal / materials 与未覆盖节保留原值）→ `save` 写回同名激活档案。
        「调参不自动落盘、保存显式写回」（#469 面板 save 端点）与「旧键值覆盖档案
        对应节」（#1412 迁移冲突优先）是同一落位语义的两个消费方。档案损坏/非法 →
        SimulatorError（保存端转 409 / 迁移原样抛出），不静默覆盖；fov/exposure
        越界在 save 侧校验（validate_camera_fov / validate_exposure 单一实现），
        不提前重复校验。
        """
        base = self.load_active()
        name = self.read_active()
        assert name is not None  # load_active 返回前已保证激活指针就位（缺失补 default + 写指针）
        camera = base.camera
        if distortion is not None or horizontal_fov_deg is not None or exposure is not None or grain is not None:
            camera = MappingProxyType(
                {
                    "focal": base.camera["focal"],
                    "distortion": MappingProxyType(
                        {key: value for key, value in zip(CAMERA_LENS_KEYS, distortion, strict=True)}
                    )
                    if distortion is not None
                    else base.camera["distortion"],
                    "exposure": base.camera["exposure"] if exposure is None else float(exposure),
                    "grain": base.camera["grain"] if grain is None else float(grain),
                    "horizontal_fov_deg": (
                        base.camera["horizontal_fov_deg"] if horizontal_fov_deg is None else float(horizontal_fov_deg)
                    ),
                }
            )
        tray_print = base.tray_print
        if ring_line_width is not None:
            tray_print = MappingProxyType({"ring_line_width": ring_line_width})
        blocks = base.blocks
        if block_heights is not None:
            blocks = MappingProxyType(
                {
                    **{color: MappingProxyType(dict(spec)) for color, spec in base.blocks.items()},
                    **{color: MappingProxyType({"height": float(height)}) for color, height in block_heights.items()},
                }
            )
        self.save(name, replace(base, camera=camera, tray_print=tray_print, blocks=blocks))


# ---------- 模块级便捷入口（root 显式传递时自动实例化，仅薄委托） ----------


def load_profile(name: str, root: Path = PROFILE_DIR_DEFAULT) -> ProfileData:
    """读取并严格校验一份档案（root 缺省取 PROFILE_DIR_DEFAULT）。"""
    return ProfileStore(root).load_data(name)


def save_profile(name: str, data: ProfileData, root: Path = PROFILE_DIR_DEFAULT) -> None:
    """保存一份档案（root 缺省取 PROFILE_DIR_DEFAULT）。"""
    ProfileStore(root).save(name, data)


def list_profiles(root: Path = PROFILE_DIR_DEFAULT) -> list[str]:
    """列出 root 下的档案名（排序；root 不存在 → []）。"""
    return ProfileStore(root).list_profiles()


def delete_profile(name: str, root: Path = PROFILE_DIR_DEFAULT) -> None:
    """删除档案（root 缺省取 PROFILE_DIR_DEFAULT）；删除激活指针指向的档案时指针一并清除。"""
    ProfileStore(root).delete(name)


def read_active(root: Path = PROFILE_DIR_DEFAULT) -> str | None:
    """读取激活指针（缺失/读失败 → None）。"""
    return ProfileStore(root).read_active()


def write_active(name: str, root: Path = PROFILE_DIR_DEFAULT) -> None:
    """写激活指针（root 缺省取 PROFILE_DIR_DEFAULT）。"""
    ProfileStore(root).write_active(name)


def clear_active(root: Path = PROFILE_DIR_DEFAULT) -> None:
    """清除激活指针（root 缺省取 PROFILE_DIR_DEFAULT）。"""
    ProfileStore(root).clear_active()


def load_active(root: Path = PROFILE_DIR_DEFAULT) -> ProfileData:
    """读激活档案（缺失指针自动补 default + 警告；损坏抛错不静默回退）。"""
    return ProfileStore(root).load_active()
