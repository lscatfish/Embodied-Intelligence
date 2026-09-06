# SPDX-License-Identifier: Apache-2.0
"""仿真布局存档存取服务对象（issue #507：多份命名布局存档）。

分层（对齐 config/mount.py 之于 simulator.yaml）：本模块是**唯一的文件 I/O 层**——
LayoutStore 把 SimWorld 的静止世界快照序列化为 `data/sim_layouts/<布局名>/` 下的
layout.yaml + 卡片图片文件（save/load/list/delete + last 指针）；SimWorld.apply_layout
是**纯数据应用**（世界层，无 I/O），只消费 LayoutData DTO（world/entities.py）。世界层
保持无 I/O 纯度：文件读写一律住在本模块，SimWorld 不 import 本模块。

存档字段口径（坐标约定见 docs/design/coordinate-system.md）：workbench 的 x/y/yaw
在**基坐标系**；tray/cards 的 x/y/yaw 在**工作台局部系**；blocks 存**基坐标系完整
3D 位姿**（x/y/z + 四元数，引擎权威口径，翻倒姿态不丢）。不存会话态：法兰位姿、
持有状态、光源、场景锁、workbench.locked。载入后 IN_SLOT/ON_TABLE 由落点几何再
推导（tray.slot_at），不持久化 state 字段（单一事实源）。

**schema v2（issue #1424）**：布局 = 纯摆位/朝向子参数，与设备档案 profile 正交
组合——blocks 只存 color + pose3d（方块尺寸/高度归 profile：边长随 #1421 按色、
逐块高度归 #1422）；cards 的 x/y/yaw + image 内嵌字节仍为主通道（「任务卡选图归
profile 侧管理」是方向，本票不拆内嵌通道）。`version: 2`；`save` 恒写 v2。
**v1 自动迁移**：`load_data` 识别 `version` 缺省/1 → `_migrate_v1` 内存升级
（块尺寸字段剥除 + 卡位按 A5 钳制），不写盘；迁移代码声明删除时限（见
`_migrate_v1` docstring）。

last 指针：`<root>/last.txt` 记录最后一次保存或载入的布局名；run_sim 启动时读取并
恢复（指针缺失/失效/存档损坏 → 警告 + 回默认布局）。保存与载入刷新指针；删除所
指向的布局时指针一并清除。作为唯一 I/O 层，本模块把 OS 层读失败（文件被独占/
ACL 异常/磁盘错误）收敛为 SimulatorError（`read_last` 视为失效指针返回 None），
对外不泄漏 OSError——保证 run_sim 启动恢复对「存档不可恢复」一律不阻塞启动。

魔数嗅探 `sniff_image_ext` 是本仓库唯一实现（web/app.py 的图片媒体类型映射基于它，
禁止第二份魔数表）。命名安全过滤 `_NAME_RE`：布局名做文件系统安全白名单（中英文
字母/数字/`-`/`_`，长度 1-32），save/load/delete 统一在此校验。

**序列化取舍（为何不用 ruamel round-trip）**：layout.yaml 用 `yaml.safe_dump` 整写
整读——存档是机器整体重写（save 每次 rmtree 重建目录）、无用户注释/未知节需保留，
与 config/mount.py 的 `save_toolhead_mount`（ruamel round-trip 保留 simulator.yaml 人工注释
/未知节）是两种正当风格，此处取整写整读更简单直接。
"""

from __future__ import annotations

import math
import re
import shutil
from pathlib import Path

import yaml

from robot_protocol.pose import RobotPose
from simulator.world.entities import (
    CARD_HALF_X,
    CARD_HALF_Y,
    SLOT_COLORS,
    BlockColor,
    LayoutBlock,
    LayoutCard,
    LayoutData,
)
from simulator.world.errors import SimulatorError
from simulator.world.world import SimWorld, clamp_point_to_fence

# 布局存档根目录：锚定仓库根（本文件位于 <root>/src/simulator/store/layout_store.py），
# 不随启动工作目录漂移（同 MOUNT_CONFIG_PATH 手法）。data/ 已整体 gitignore，
# 存档不进 git 版本管理。
LAYOUT_DIR_DEFAULT = Path(__file__).resolve().parents[3] / "data" / "sim_layouts"
# 每份存档 = <布局名>/ 下的布局文件 + last 指针文件名
LAYOUT_FILE = "layout.yaml"
LAST_FILE = "last.txt"
# 布局名白名单：中英文字母/数字/下划线/连字符，长度 1-32（文件系统安全过滤）
_NAME_RE = re.compile(r"^[0-9A-Za-z_\-\u4e00-\u9fff]{1,32}$")

# 图片魔数 → 扩展名（全仓库唯一魔数表）：PNG / JPEG，其余归 bin
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"


def sniff_image_ext(data: bytes) -> str:
    """按魔数嗅探图片字节的扩展名（全仓库唯一实现）：PNG → "png"、JPEG → "jpeg"、其余 → "bin"。

    web/routes/scene.py 的 `_sniff_image_media_type` 基于本函数做扩展名 → MIME 映射，
    魔数嗅探不在别处再实现一份。
    """
    if data.startswith(_PNG_MAGIC):
        return "png"
    if data.startswith(_JPEG_MAGIC):
        return "jpeg"
    return "bin"


def is_number(value: object) -> bool:
    """数值类型判定：bool 是 int 子类但语义非法（YAML `x: true` 不是数值），显式拒绝。

    store 子包共享校验辅助（LayoutStore/ProfileStore 共用，单一实现）。
    """
    return isinstance(value, int | float) and not isinstance(value, bool)


def num(value: object, path: Path, key: str) -> float:
    """数值字段校验转换：非数值或非有限（YAML `.nan`/`.inf`）→ SimulatorError 带路径。
    NaN/Inf 过类型判定后原样放行会直达引擎刚体位姿且无任何报错（#1103），在文件层拦截。

    store 子包共享校验辅助（LayoutStore/ProfileStore 共用，单一实现）。
    """
    if not is_number(value):
        raise SimulatorError(f"{path}: `{key}` 必须是数值，得到 {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise SimulatorError(f"{path}: `{key}` 必须是有限数值，得到 {value!r}")
    return result


def mapping(value: object, path: Path, where: str, allowed: tuple[str, ...]) -> dict:
    """键值映射校验：非映射或存在未知键（不在 allowed 白名单）→ SimulatorError 带路径。

    store 子包共享校验辅助（LayoutStore/ProfileStore 共用，单一实现）。
    """
    if not isinstance(value, dict):
        raise SimulatorError(f"{path}: `{where}` 必须是键值映射")
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise SimulatorError(f"{path}: `{where}` 存在未知键 {unknown}（合法键：{list(allowed)}）")
    return value


def require(raw: dict, path: Path, key: str) -> object:
    """必填键取值；缺失（None）→ SimulatorError（缺键即损坏，带路径定位）。

    store 子包共享校验辅助（LayoutStore/ProfileStore 共用，单一实现）；
    raw 为 dict/Mapping，key 缺省或值为 None（YAML `key:`）即抛错。
    """
    value = raw.get(key)
    if value is None:
        raise SimulatorError(f"{path}: 缺少 `{key}` 键")
    return value


class LayoutStore:
    """布局存档存取服务对象（唯一文件 I/O 层，issue #507）。

    root 为存档根目录（默认 `data/sim_layouts/`，测试可注入 tmp_path）。每份存档 =
    `<root>/<布局名>/` 下的 layout.yaml（+ 可选卡片图片文件）；last 指针在
    `<root>/last.txt`。save/load/delete 均做命名白名单校验（`_check_name`），
    非法名抛 SimulatorError。
    """

    def __init__(self, root: Path = LAYOUT_DIR_DEFAULT) -> None:
        self.root = Path(root)

    # ---------- 命名安全过滤（文件系统白名单） ----------

    def _check_name(self, name: str) -> None:
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
            raise SimulatorError(f"非法布局名 {name!r}：布局名仅允许中英文字母/数字/下划线/连字符，长度 1-32")

    # ---------- 快照与保存 ----------

    def snapshot(self, world: SimWorld) -> LayoutData:
        """从世界读静止世界快照（引擎真值）：workbench/tray/卡片字段直读；方块经
        `world.block_pose`（基坐标系完整 3D 位姿，翻倒姿态不丢）；卡片图片仅当字节
        非空时收集（空串/路径引用视为无图）。

        持有中方块时抛 SimulatorError（存档 = 静止世界快照，先放下再保存）。
        """
        if world.toolhead.holding is not None:
            raise SimulatorError("吸盘持有方块中，先放下再保存布局")
        cards = [
            LayoutCard(
                slot_index=card.slot_index,
                x=card.x,
                y=card.y,
                yaw=card.yaw,
                image=card.image if isinstance(card.image, bytes) and card.image else None,
            )
            for card in world.task_cards
        ]
        return LayoutData(
            workbench=(world.workbench.x, world.workbench.y, world.workbench.yaw),
            tray=(world.tray.x, world.tray.y, world.tray.yaw),
            blocks=tuple(LayoutBlock(color=block.color, pose3d=world.block_pose(block)) for block in world.blocks),
            cards=tuple(cards),
        )

    def save(self, world: SimWorld, name: str) -> None:
        """保存布局存档：同名覆盖（文件夹已存在先整体删除重建）。

        流程：命名校验 → 快照（持有中拒绝，快照失败不触发任何写盘）→ 写 layout.yaml
        + 卡片图片文件 → 刷新 last 指针。web 路由把快照捕获（引擎读）留在事件循环、
        仅落盘经 `write_snapshot` to_thread 下放（见 web/routes/layouts.py）。
        """
        self._check_name(name)
        data = self.snapshot(world)
        self.write_snapshot(name, data)

    def write_snapshot(self, name: str, data: LayoutData) -> None:
        """已捕获快照落盘（save 的 I/O 段）：命名校验 → 删旧建新 → 写 layout.yaml +
        卡片图片文件 → 刷新 last 指针。

        web 路由将本方法经 `asyncio.to_thread` 下放线程池（磁盘 I/O 不进事件循环，
        #1105）；快照捕获（`snapshot`，引擎读）留在事件循环保证读取原子。
        """
        self._check_name(name)
        target = self.root / name
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True, exist_ok=True)
        (target / LAYOUT_FILE).write_text(
            yaml.safe_dump(self._to_yaml(data), sort_keys=False, allow_unicode=True, default_flow_style=False),
            encoding="utf-8",
        )
        for card in data.cards:
            if card.image is None:
                continue
            ext = sniff_image_ext(card.image)
            (target / f"card{card.slot_index}.{ext}").write_bytes(card.image)
        self.write_last(name)

    @staticmethod
    def _to_yaml(data: LayoutData) -> dict:
        """LayoutData → 纯 dict（yaml.safe_dump 可直接序列化）；**恒写 schema v2**
        （issue #1424：blocks 纯摆位 color + pose3d，尺寸/高度归 profile 正交组合）。

        cards 的 image 键：有图 → 图片文件名（card<slot>.<ext>，由 save 侧已算好），
        无图 → None（不写图片文件）。
        """
        return {
            "version": 2,
            "workbench": {"x": data.workbench[0], "y": data.workbench[1], "yaw": data.workbench[2]},
            "tray": {"x": data.tray[0], "y": data.tray[1], "yaw": data.tray[2]},
            "blocks": [
                {
                    "color": block.color.value,
                    "pose3d": {
                        "x": block.pose3d.x,
                        "y": block.pose3d.y,
                        "z": block.pose3d.z,
                        "qw": block.pose3d.qw,
                        "qx": block.pose3d.qx,
                        "qy": block.pose3d.qy,
                        "qz": block.pose3d.qz,
                    },
                }
                for block in data.blocks
            ],
            "cards": [
                {
                    "slot": card.slot_index,
                    "x": card.x,
                    "y": card.y,
                    "yaw": card.yaw,
                    "image": (
                        f"card{card.slot_index}.{sniff_image_ext(card.image)}" if card.image is not None else None
                    ),
                }
                for card in data.cards
            ],
        }

    # ---------- 读取与校验 ----------

    def load_data(self, name: str) -> LayoutData:
        """读取并严格校验一份布局存档 → LayoutData（纯数据，不碰世界）。

        命名校验（防路径穿越）→ 文件缺失/非法 YAML/顶层非映射/未知键/数值类型非法
        （bool 不是数）或非有限（`.nan`/`.inf`，#1103）/颜色名非法或重复/方块缺六色
        之一/卡片缺 slot 或重复/slot 越界或缺卡/图片引用非纯文件名 → 一律 SimulatorError
        带文件路径。#1421 起方块校验放宽为「六色必备各一 + 青/粉/棕可选各至多一」。

        **schema v2（issue #1424）**：`version` 缺省/1 → 先经 `_migrate_v1` 内存升级
        （块尺寸字段剥除、卡位按 A5 钳制），再走 v2 校验；`version: 2` 直接校验；
        其余版本拒绝。迁移只发生在载入路径（内存），保存恒写 v2——`_migrate_v1` 声明
        删除时限（见其 docstring）。
        """
        self._check_name(name)
        path = self.root / name / LAYOUT_FILE
        if not path.exists():
            raise SimulatorError(f"{path}: 布局存档不存在")
        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            raise SimulatorError(f"{path}: YAML 解析失败：{exc}") from exc
        except OSError as exc:
            # 文件存在但 OS 层读失败（权限/占用/磁盘）→ 同属「存档不可恢复」族，收敛
            # 为 SimulatorError（本模块 = 唯一 I/O 层，对外只抛 SimulatorError，runner
            # 启动恢复据此外化「存档不可恢复 → 警告 + 回默认布局」，不阻塞启动）
            raise SimulatorError(f"{path}: 布局存档读取失败：{exc}") from exc
        if not isinstance(raw, dict):
            raise SimulatorError(f"{path}: 顶层必须是键值映射（version/workbench/tray/blocks/cards）")
        mapping(raw, path, "顶层", ("version", "workbench", "tray", "blocks", "cards"))
        version = raw.get("version")
        if version not in (None, 1, 2):
            raise SimulatorError(
                f"{path}: 不支持的布局存档版本: {version!r}"
                "（支持 version 1/2；version 1 载入自动迁移到 v2，保存恒写 v2）"
            )
        if version != 2:
            raw = self._migrate_v1(raw)
        workbench = mapping(require(raw, path, "workbench"), path, "workbench", ("x", "y", "yaw"))
        tray = mapping(require(raw, path, "tray"), path, "tray", ("x", "y", "yaw"))
        blocks = self._parse_blocks(require(raw, path, "blocks"), path)
        cards = self._parse_cards(require(raw, path, "cards"), path)
        # schema 完整性（评审 F2 前移到校验层）：六色（托盘槽色 SLOT_COLORS）必备各一、
        # 青/粉/棕三色可选各至多一（#1421，重复已在 _parse_blocks 拒绝）、任务卡恰为
        # slot 1/2 各一——缺一/多一/越界 slot 在载入时拒绝（带路径），杜绝 apply_layout
        # 中途抛错留下半应用世界（workbench/tray/blocks 已写、cards 才抛）
        required = set(SLOT_COLORS)
        block_color_set = {b.color for b in blocks}
        missing = sorted(required - block_color_set, key=lambda c: c.value)
        if missing:
            raise SimulatorError(
                f"{path}: 方块颜色集合不完整（六色必备各一、青/粉/棕三色可选各至多一；"
                f"缺少 {[c.value for c in missing]}，得到 {sorted(c.value for c in block_color_set)}）"
            )
        card_slots = sorted(c.slot_index for c in cards)
        if card_slots != [1, 2]:
            raise SimulatorError(f"{path}: 任务卡卡位不完整（应恰为 slot 1/2 各一，得到 {card_slots}）")
        return LayoutData(
            workbench=(
                num(workbench.get("x"), path, "workbench.x"),
                num(workbench.get("y"), path, "workbench.y"),
                num(workbench.get("yaw"), path, "workbench.yaw"),
            ),
            tray=(
                num(tray.get("x"), path, "tray.x"),
                num(tray.get("y"), path, "tray.y"),
                num(tray.get("yaw"), path, "tray.yaw"),
            ),
            blocks=blocks,
            cards=cards,
        )

    @staticmethod
    def _migrate_v1(data: dict) -> dict:
        """v1 存档 → v2 内存升级（issue #1424；只发生在载入路径，不写盘）。

        **删除时限**：布局 v2 合入后第二个版本删除本方法与迁移测试，届时派子代理
        全仓扫描残留（少兼容纪律：兼容/迁移必须声明删除时限，到期兼容代码与其测试
        一起删除）。

        v2 = 纯摆位/朝向，blocks 只存 color + pose3d（尺寸/高度归 profile 正交组合，
        #1422）——v1 规范本无尺寸/高度键，此处防御性剥除旧版手工并入的
        size/edge/height（如有），v2 解析层只认 color + pose3d 两种键；
        cards 的 x/y 按 A5 钳制到合法中心范围（复用 `clamp_point_to_fence` 单一实现：
        #1423 联动遗留——旧档卡位以 A4 时代的钳制边界（y ±0.555）拖拽落盘，A5 后
        合法中心界收敛为 x ±0.526 / y ±0.495，出界旧档载入即钳制，与面板拖拽同一
        语义）；version 升 2。非映射/缺失键原样透传，由 v2 校验层报带路径错误。
        """
        blocks = data.get("blocks")
        if isinstance(blocks, list):
            blocks = [
                {key: value for key, value in entry.items() if key not in ("size", "edge", "height")}
                if isinstance(entry, dict)
                else entry
                for entry in blocks
            ]
        cards = data.get("cards")
        if isinstance(cards, list):
            clamped: list[object] = []
            for entry in cards:
                if isinstance(entry, dict) and is_number(entry.get("x")) and is_number(entry.get("y")):
                    x, y = clamp_point_to_fence(float(entry["x"]), float(entry["y"]), CARD_HALF_X, CARD_HALF_Y)
                    entry = {**entry, "x": x, "y": y}
                clamped.append(entry)
            cards = clamped
        return {**data, "version": 2, "blocks": blocks, "cards": cards}

    @staticmethod
    def _parse_blocks(value: object, path: Path) -> tuple[LayoutBlock, ...]:
        if not isinstance(value, list):
            raise SimulatorError(f"{path}: `blocks` 必须是列表")
        blocks: list[LayoutBlock] = []
        seen: set[str] = set()
        for entry in value:
            block_map = mapping(entry, path, "blocks 条目", ("color", "pose3d"))
            color_name = block_map.get("color")
            try:
                color = BlockColor(color_name)
            except ValueError:
                raise SimulatorError(f"{path}: 未知方块颜色 {color_name!r}") from None
            if color.value in seen:
                raise SimulatorError(f"{path}: 方块颜色重复: {color.value}")
            seen.add(color.value)
            pose = mapping(block_map.get("pose3d"), path, "pose3d", ("x", "y", "z", "qw", "qx", "qy", "qz"))
            blocks.append(
                LayoutBlock(
                    color=color,
                    pose3d=RobotPose(
                        x=num(pose.get("x"), path, "pose3d.x"),
                        y=num(pose.get("y"), path, "pose3d.y"),
                        z=num(pose.get("z"), path, "pose3d.z"),
                        qw=num(pose.get("qw"), path, "pose3d.qw"),
                        qx=num(pose.get("qx"), path, "pose3d.qx"),
                        qy=num(pose.get("qy"), path, "pose3d.qy"),
                        qz=num(pose.get("qz"), path, "pose3d.qz"),
                    ),
                )
            )
        return tuple(blocks)

    def _parse_cards(self, value: object, path: Path) -> tuple[LayoutCard, ...]:
        if not isinstance(value, list):
            raise SimulatorError(f"{path}: `cards` 必须是列表")
        cards: list[LayoutCard] = []
        seen: set[int] = set()
        for entry in value:
            card_map = mapping(entry, path, "cards 条目", ("slot", "x", "y", "yaw", "image"))
            slot_raw = card_map.get("slot")
            if not is_number(slot_raw) or not float(slot_raw).is_integer():
                raise SimulatorError(f"{path}: `cards 条目` 缺少整数 slot 字段，得到 {slot_raw!r}")
            slot = int(slot_raw)
            if slot in seen:
                raise SimulatorError(f"{path}: 任务卡 slot 重复: {slot}")
            seen.add(slot)
            image_raw = card_map.get("image")
            image: bytes | None
            if image_raw is None:
                image = None
            elif isinstance(image_raw, str):
                # 图片引用必须是同目录纯文件名（防 `..`/绝对路径逃逸出存档目录，评审 S1）
                if Path(image_raw).name != image_raw:
                    raise SimulatorError(f"{path}: 卡片图片引用必须是同目录文件名，得到 {image_raw!r}")
                image_path = path.parent / image_raw
                if not image_path.is_file():
                    raise SimulatorError(f"{path}: 卡片图片文件缺失: {image_path}")
                try:
                    image = image_path.read_bytes()
                except OSError as exc:
                    # 文件存在但读不出（Windows 独占/ACL/磁盘错误）→ 收敛为 SimulatorError，
                    # 与「文件缺失」同属「存档不可恢复」族，避免 OSError 穿透击溃 run_sim 启动
                    raise SimulatorError(f"{path}: 卡片图片文件读取失败: {image_path}（{exc}）") from exc
            else:
                raise SimulatorError(f"{path}: `cards 条目` 的 image 必须是文件名或 null，得到 {image_raw!r}")
            cards.append(
                LayoutCard(
                    slot_index=slot,
                    x=num(card_map.get("x"), path, "cards.x"),
                    y=num(card_map.get("y"), path, "cards.y"),
                    yaw=num(card_map.get("yaw"), path, "cards.yaw"),
                    image=image,
                )
            )
        return tuple(cards)

    # ---------- 应用与指针 ----------

    def apply(self, world: SimWorld, name: str) -> None:
        """载入布局：`world.apply_layout` 纯数据应用（持有中拒绝在 world 方法内）→ 刷新 last 指针。

        成功返回后才 write_last（损坏存档的 load_data 异常原样透出，不污染指针）。
        """
        world.apply_layout(self.load_data(name))
        self.write_last(name)

    def list_layouts(self) -> list[str]:
        """列出 root 下含 layout.yaml 的存档名（排序）。无 layout.yaml 的残档不列出（列表容错）。"""
        if not self.root.exists():
            return []
        return sorted(child.name for child in self.root.iterdir() if child.is_dir() and (child / LAYOUT_FILE).is_file())

    def delete(self, name: str) -> None:
        """删除布局存档（含图片文件）；若删除的是 last 指向的布局则一并清除指针。"""
        self._check_name(name)
        target = self.root / name
        if not target.exists():
            raise SimulatorError(f"布局存档不存在: {name}")
        shutil.rmtree(target)
        if self.read_last() == name:
            self.clear_last()

    def read_last(self) -> str | None:
        """读取 last 指针（<root>/last.txt 单行）；缺失/空/目录不存在 → None。"""
        path = self.root / LAST_FILE
        if not path.exists():
            return None
        try:
            return path.read_text(encoding="utf-8").strip() or None
        except OSError:
            # 指针文件存在但读不出（权限/占用）→ 视为失效指针（None → 回默认布局），
            # 不让 OSError 在 run_sim 启动恢复路径上击溃启动
            return None

    def write_last(self, name: str) -> None:
        """写 last 指针（调用方已做命名校验）。"""
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / LAST_FILE).write_text(name, encoding="utf-8")

    def clear_last(self) -> None:
        """清除 last 指针（存在则删）。"""
        path = self.root / LAST_FILE
        if path.exists():
            path.unlink()
