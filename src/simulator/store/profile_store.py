# SPDX-License-Identifier: Apache-2.0
"""渲染档案存取服务对象（issue #1410：设备档案 profile 系统的存储层）。

本模块是 **profile 的唯一文件 I/O 层**（与 `store/layout_store.py` 平行）：
`ProfileStore` 把一份命名渲染档案序列化为 `data/sim_profiles/<名>.yaml`
（save/load/list/delete + `active.txt` 激活指针），消费方（runner 启动装配、
后续 #1411 面板路由）只吃 `ProfileData` DTO，不做 I/O。

档案字段口径与分工：

- `camera` 节：`focal` / `distortion` / `exposure` 三键。`distortion` 实测值
  （k1/k2/p1/p2/k3，OpenCV 惯例次序，键序固定），喂 `RenderState` 畸变初值；
  `focal` / `exposure` 为 #1413/#1414 预留节，当前占位为空映射；
- `tray_print` 节：`ring_line_width`（托盘框线线宽，米，默认 0.2mm，#1350）；
- `materials` 节：{surface: 材质档案名}，surface 白名单与 config/mount.py
  同源（`MATERIAL_SURFACES`）；
- `blocks` 节：{color: {height}}，#1422 预留消费，当前可为空映射。

**与 simulator.yaml 的关系**：profile 只覆盖畸变/线宽/材质三个渲染面，lighting/
render/camera 安装外参等仍从 simulator.yaml 加载（`config/mount.py` 零改动）；
归档旧键的搬迁是 #1412，本票不做。

激活指针：`<root>/active.txt` 记录当前激活档案名（同 layout_store last.txt 模式）；
`load_active` 指针缺失 → 自动创建 `default` 档案 + 警告（对齐 runtime_config
「缺失补默认、损坏抛错」口径：active.txt 缺失视为无指针 → 补默认；指针指向的
档案缺失/损坏 → SimulatorError 原样抛出，不静默回退）。作为唯一 I/O 层，本模块
把 OS 层读失败（文件被独占/ACL 异常/磁盘错误）收敛为 SimulatorError
（`read_active` 视为失效指针返回 None），对外不泄漏 OSError。

**序列化取舍**：用 `yaml.safe_dump` 整写整读（同 layout.yaml 口径）——档案是机器
整体重写、无用户注释/未知节需保留；与 config/mount.py 的 ruamel round-trip
（保留 simulator.yaml 人工注释）是两种正当风格，此处取整写整读更简单直接。
数值/映射校验辅助与 layout_store 共享（`_num`/`_mapping`/`_require` 单一实现）。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

import yaml

from simulator.config.mount import DEFAULT_MATERIALS, DEFAULT_TRAY_LINE_WIDTH_M, MATERIAL_SURFACES
from simulator.store.layout_store import _mapping, _num, _require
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
# camera 节子键白名单（focal/exposure 为 #1413/#1414 预留节，当前仅空映射合法）
_CAMERA_KEYS = ("focal", "distortion", "exposure")
# 畸变五系数键序（键序固定 = OpenCV 惯例次序；与 config/mount.py `_CAMERA_LENS_KEYS`
# 镜像——该常量在 mount.py 为私有，档案 schema 的键序契约在此公开）
DISTORTION_KEYS = ("k1", "k2", "p1", "p2", "k3")
# 顶层节白名单
_PROFILE_SECTIONS = ("version", "camera", "tray_print", "materials", "blocks")

_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProfileData:
    """一份已校验的渲染档案纯数据（不碰 I/O 的 DTO）。

    - `camera`：{focal: {}, distortion: {k1..k3: float}, exposure: {}}；
    - `tray_print`：{ring_line_width: float}；
    - `materials`：{surface: 材质档案名}；
    - `blocks`：{color: {height: float}}，#1422 预留。

    值全部经 `load_data`/`save` 校验（MappingProxyType 冻结）；默认档案由
    `default_profile()` 构造（现行各默认值汇聚）。
    """

    camera: Mapping[str, Mapping[str, object]]
    tray_print: Mapping[str, object]
    materials: Mapping[str, str]
    blocks: Mapping[str, Mapping[str, object]]


def default_profile() -> ProfileData:
    """内置默认档案：畸变全零、线宽默认 0.2mm、材质默认两节（与 simulator.yaml
    各节现行默认一致，config/mount.py 单一来源——改默认只动 mount.py）。"""
    return ProfileData(
        camera=MappingProxyType(
            {
                "focal": MappingProxyType({}),  # #1413 预留
                "distortion": MappingProxyType({key: 0.0 for key in DISTORTION_KEYS}),
                "exposure": MappingProxyType({}),  # #1414 预留
            }
        ),
        tray_print=MappingProxyType({"ring_line_width": DEFAULT_TRAY_LINE_WIDTH_M}),
        materials=MappingProxyType(dict(DEFAULT_MATERIALS)),
        blocks=MappingProxyType({}),  # #1422 预留
    )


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
    def _to_yaml(data: ProfileData) -> dict:
        """ProfileData → 纯 dict（yaml.safe_dump 可直接序列化；结构契约同 load 白名单）。"""
        return {
            "version": 1,
            "camera": {key: dict(data.camera[key]) for key in _CAMERA_KEYS},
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
        _mapping(raw, path, "顶层", _PROFILE_SECTIONS)
        if raw.get("version") != 1:
            raise SimulatorError(f"{path}: 不支持的档案版本: {raw.get('version')!r}（当前仅支持 version 1）")
        camera = _mapping(_require(raw, path, "camera"), path, "camera", _CAMERA_KEYS)
        # focal/exposure 为 #1413/#1414 预留节：允许键集为空（未知键拒绝），
        # 后续票扩展白名单时同步本处
        _mapping(_require(camera, path, "focal"), path, "camera.focal", ())
        distortion = _mapping(_require(camera, path, "distortion"), path, "camera.distortion", DISTORTION_KEYS)
        for key in DISTORTION_KEYS:
            _num(_require(distortion, path, key), path, f"camera.distortion.{key}")
        _mapping(_require(camera, path, "exposure"), path, "camera.exposure", ())
        tray_print = _mapping(_require(raw, path, "tray_print"), path, "tray_print", ("ring_line_width",))
        _num(_require(tray_print, path, "ring_line_width"), path, "tray_print.ring_line_width")
        materials = _mapping(_require(raw, path, "materials"), path, "materials", MATERIAL_SURFACES)
        for surface, name in materials.items():
            if not isinstance(name, str) or not name.strip():
                raise SimulatorError(f"{path}: `materials.{surface}` 必须是非空字符串（材质档案名），得到 {name!r}")
        blocks = _require(raw, path, "blocks")
        if not isinstance(blocks, dict):
            raise SimulatorError(f"{path}: `blocks` 必须是键值映射（每个值含 height 键，#1422 预留）")
        for color, spec in blocks.items():
            if not isinstance(color, str) or not color.strip():
                raise SimulatorError(f"{path}: `blocks` 键必须是颜色名（非空字符串），得到 {color!r}")
            height_map = _mapping(spec, path, f"blocks.{color}", ("height",))
            _num(_require(height_map, path, "height"), path, f"blocks.{color}.height")

    # ---------- 保存 ----------

    def save(self, name: str, data: ProfileData) -> None:
        """保存档案（<root>/<名>.yaml 整写）：命名校验 → 同源校验（与 load 同一
        白名单/数值规则，杜绝「能写进文件却读不回来」）→ 写盘。父目录缺失自动建。
        """
        self._check_name(name)
        path = self.root / f"{name}{PROFILE_FILE_SUFFIX}"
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
        blocks = raw["blocks"]
        return ProfileData(
            camera=MappingProxyType(
                {
                    "focal": MappingProxyType(dict(camera["focal"])),
                    "distortion": MappingProxyType({key: float(distortion[key]) for key in DISTORTION_KEYS}),
                    "exposure": MappingProxyType(dict(camera["exposure"])),
                }
            ),
            tray_print=MappingProxyType({"ring_line_width": float(tray_print["ring_line_width"])}),
            materials=MappingProxyType(dict(materials)),
            blocks=MappingProxyType({color: MappingProxyType(dict(spec)) for color, spec in blocks.items()}),
        )

    def list_profiles(self) -> list[str]:
        """列出 root 下的档案名（<名>.yaml 的 stem，排序）。非 yaml 文件不列出；root 不存在 → []。"""
        if not self.root.exists():
            return []
        return sorted(
            child.stem for child in self.root.iterdir() if child.is_file() and child.suffix == PROFILE_FILE_SUFFIX
        )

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
        """读激活档案（启动装配便捷入口）：active.txt 缺失 → 用 default_profile()
        建 `default` 档案写盘 + 警告（对齐 runtime_config「缺失补默认、损坏抛错」
        口径）；指针指向的档案缺失/损坏 → SimulatorError 原样抛出，不静默回退。
        """
        name = self.read_active()
        if name is None:
            _log.warning(
                "sim_profiles 激活指针缺失（%s），已自动创建默认档案 %r", self.root / ACTIVE_FILE, DEFAULT_PROFILE_NAME
            )
            self.save(DEFAULT_PROFILE_NAME, default_profile())
            self.write_active(DEFAULT_PROFILE_NAME)
            return default_profile()
        return self.load_data(name)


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
