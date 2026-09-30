# SPDX-License-Identifier: Apache-2.0
"""全板观测编排单点（issue #388，母 issue #368 收编）。

一次全板观测的 I/O 编排全仓库只有这一处实现：亮灯 → GETPOSE → detect_trays_multi
→ 已放块清单非空则 detect_blocks_multi（逐检测估高，#590）→ 按先验选槽
（槽观测优先带框角、已放块中心顶替缺测槽且 frame_angle=None）→ 灭灯（try/finally）。

两个调用方（会话侧 compensation/session / 任务侧 board_follow）的业务差异全部以
参数注入保留，本模块不做任何业务选择：

| 注入参数 | 语义 |
| --- | --- |
| colors | 检测色清单（会话=在用槽/块英文色去重；任务=固定全六色中文） |
| waypoint | 观察位字符串（会话=TARGET_WAYPOINT；任务=站位标定属主）——本模块不认识 MappingStation |
| slot_prior | 槽键（"T_<EN>"）→ 先验 (x, y)；返回 None = 先验缺失，取首个候选 |
| placed | 已放块清单 (块检测色, 托盘色)；空则不发起块检测 |
| exclude_near | 已放块位置排除集（基系米）——槽候选先过排除再按先验就近选（#1943： 实体方块会触发同色槽检测，已放块必须被位置排除，与正路 find_tray 同一纪律） |
| evidence_scope | 可选证据 stage scope（任务侧 image_stage_scope；None 则不包） |

观测口径（ADR 0013，docs/任务二全流程与误差修正体系.md §8）：块随板平动粘连但可能
不随板转动，块观测只取中心、不取角度；槽被块遮挡缺测时块中心顶替该槽观测点；槽观测
优先（带框角），框角交叉验证只在空槽之间跑。
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from embodied_agent.calibration.board.pose import SlotObservation
from embodied_agent.vision.models import TrayObject
from embodied_agent.vision.service import select_candidates
from embodied_agent.vision.surface_geometry import (
    ObservationSurface,
    SurfaceEvidencePolicy,
    TaskGeometry,
    assess_block_surface,
)
from robot_protocol.workspace_keys import constellation_key

if TYPE_CHECKING:
    from robot_protocol.pose import RobotPose


@dataclass(frozen=True)
class BoardObservation:
    """一次全板观测的产物：constellation 观测池 + 各槽选中原生托盘对象（带 capture_pose）。

    pool 键 = 槽键（"T_<EN>"，含块中心顶替的槽）；trays 键 = 检测色（与 colors 入参
    同口径），仅含槽观测（块顶替的不在内）。
    """

    pool: dict[str, SlotObservation]
    trays: dict[str, TrayObject]


async def observe_board(
    *,
    robot,
    vision,
    colors: Sequence[str],
    waypoint: str,
    slot_prior: Callable[[str], tuple[float, float] | None],
    placed: Sequence[tuple[str, str]] = (),
    exclude_near: Sequence[tuple[float, float]] = (),
    evidence_scope: AbstractContextManager[Any] | None = None,
    geometry: TaskGeometry | None = None,
    surface_policy: SurfaceEvidencePolicy | None = None,
) -> BoardObservation:
    """一帧多色全板观测：取位姿 → 槽/块同帧多检 → 按先验选槽。

    robot 需提供 ``get_pose()``；vision 需提供 ``detect_trays_multi`` /
    ``detect_blocks_multi``（颜色口径与 colors/placed 入参一致，透传不解释）。
    已放块以**仅中心**进观测（frame_angle=None）；槽观测优先（带框角）。

    槽候选选择走 ``vision.service.select_candidates``（全系统唯一实现，issue
    #1114）：先过 ``exclude_near`` 已放块位置排除（#1943：恢复搜索的全板观测
    与正路 find_tray 同一纪律——已放实体块会触发同色槽检测，位置命中排除集
    即剔除，整色无候选 = 本帧缺测，缺测槽由块中心顶替），再按 slot_prior
    就近选择。

    geometry（issue #1813 工包 C）：任务几何在场且 placed 非空时，块观测改走
    SUPPORT_BLOCK 表面解算（锚点高度语义 = 底层块顶 S+H，替代旧逐检测估高），
    并按层判别过滤候选——叠放上层/错误层不混入槽锚点；已被上层遮挡的底层
    检不出、天然不进观测（placed 排除由工包 E 接线时传入）。缺省 None 保持
    旧逐检测估高路径（补偿会话等既有调用方行为不变）。
    """
    pose = await robot.get_pose()
    scope = evidence_scope if evidence_scope is not None else nullcontext()
    with scope:
        found = await vision.detect_trays_multi(list(colors), pose, waypoint=waypoint)
        placed_colors = [block_color for block_color, _tray_color in placed]
        if placed and geometry is not None:
            blocks = await _observe_placed_on_surface(vision, pose, waypoint, placed_colors, geometry, surface_policy)
        elif placed:
            blocks = await vision.detect_blocks_multi(placed_colors, pose, waypoint=waypoint)
        else:
            blocks = {}
    pool: dict[str, SlotObservation] = {}
    trays: dict[str, TrayObject] = {}
    # placed 块当帧位置回填排除集（#1949）：局中板动后调用方排除集（账本坐标）
    # 停在旧世界，placed 块冒充同色槽候选污染全板观测——块检测的当帧位置就是
    # 排除证据。顶替选择沿用槽先验就近（板未动/小动场景精确；大扭转下为近似）。
    substitution_points = [
        (chosen.x, chosen.y)
        for block_color, tray_color in placed
        if (objects := blocks.get(block_color) or [])
        and (chosen := _nearest_to_prior(objects, slot_prior(constellation_key("tray", tray_color)))) is not None
    ]
    exclusion_points = list(exclude_near) + substitution_points
    for color in colors:
        objects = found.get(color) or []
        if not objects:
            continue
        key = constellation_key("tray", color)
        chosen = select_candidates(objects, hint_xy=slot_prior(key), exclude_near=exclusion_points or None).selected
        if chosen is None:
            continue  # 全候选被已放块排除（同色冒充）——本帧缺测，交块中心顶替
        pool[key] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=chosen.angle)
        trays[color] = chosen
    for block_color, tray_color in placed:
        key = constellation_key("tray", tray_color)
        if key in pool:
            continue  # 槽观测优先（带框角）
        objects = blocks.get(block_color) or []
        if not objects:
            continue
        chosen = _nearest_to_prior(objects, slot_prior(key))
        pool[key] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=None)
    return BoardObservation(pool=pool, trays=trays)


async def _observe_placed_on_surface(
    vision,
    pose: RobotPose,
    waypoint: str,
    placed_colors: Sequence[str],
    geometry: TaskGeometry,
    surface_policy: SurfaceEvidencePolicy | None,
) -> dict[str, list]:
    """已放块的底层表面观测（issue #1813）：一次拍照多色 + SUPPORT_BLOCK 解算 + 层判别过滤。

    已确认底层块作为板锚点用 S+H 接触高度解算 XY（替代旧逐检测估高）；候选
    必须通过 SUPPORT_BLOCK 层判别（证据不足 = 叠放上层/错误层，不混入槽锚点，
    不伪造置信度）。检测失败（GeometryChangedError 等）原样上浮，不回退旧路径。
    """
    batches = await vision.detect_blocks_on_surface(
        list(placed_colors),
        pose,
        waypoint=waypoint,
        geometry=geometry,
        surface=ObservationSurface.SUPPORT_BLOCK,
    )
    blocks: dict[str, list] = {}
    for block_color in placed_colors:
        batch = batches.get(block_color)
        kept = []
        if batch is not None:
            for obj, detection in zip(batch.objects, batch.detections):
                corners = [(float(px[0]), float(px[1])) for px in detection["corners_px"]]
                assessment = assess_block_surface(
                    corners,
                    color=block_color,
                    capture_pose=pose,
                    geometry=geometry,
                    surface=ObservationSurface.SUPPORT_BLOCK,
                    policy=surface_policy,
                )
                if assessment.status != "confirmed":
                    continue
                kept.append(obj)
        blocks[block_color] = kept
    return blocks


def _nearest_to_prior(objects, prior: tuple[float, float] | None):
    """离先验最近的候选；先验缺失（None）取首个。"""
    if prior is None:
        return objects[0]
    return min(objects, key=lambda candidate: math.hypot(candidate.x - prior[0], candidate.y - prior[1]))


__all__ = ["BoardObservation", "observe_board"]
