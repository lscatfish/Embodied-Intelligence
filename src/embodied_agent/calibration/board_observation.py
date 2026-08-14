"""全板观测编排单点（issue #388，母 issue #368 收编）。

一次全板观测的 I/O 编排全仓库只有这一处实现：亮灯 → GETPOSE → detect_trays_multi
→ 已放块清单非空则 detect_blocks_multi(purpose=PURPOSE_TRAY_BLOCK_TOP) → 按先验选槽
（槽观测优先带框角、已放块中心顶替缺测槽且 frame_angle=None）→ 灭灯（try/finally）。

两个调用方（会话侧 compensation_session / 任务侧 board_follow）的业务差异全部以
参数注入保留，本模块不做任何业务选择：

| 注入参数 | 语义 |
| --- | --- |
| colors | 检测色清单（会话=在用槽/块英文色去重；任务=固定全六色中文） |
| waypoint | 观察位字符串（会话=TARGET_WAYPOINT；任务=站位标定属主）——本模块不认识 MappingStation |
| slot_prior | 槽键（"T_<EN>"）→ 先验 (x, y)；返回 None = 先验缺失，取首个候选 |
| placed | 已放块清单 (块检测色, 托盘色)；空则不发起块检测 |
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
from typing import Any

from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.calibration.board_pose import SlotObservation
from embodied_agent.calibration.homography_catalog import PURPOSE_TRAY_BLOCK_TOP
from embodied_agent.vision.models import TrayObject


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
    evidence_scope: AbstractContextManager[Any] | None = None,
) -> BoardObservation:
    """一帧多色全板观测：亮灯取位姿 → 槽/块同帧多检 → 按先验选槽 → 灭灯（try/finally）。

    robot 需提供 ``light(on)`` / ``get_pose()``；vision 需提供 ``detect_trays_multi`` /
    ``detect_blocks_multi``（颜色口径与 colors/placed 入参一致，透传不解释）。
    已放块以**仅中心**进观测（frame_angle=None）；槽观测优先（带框角）。
    """
    await robot.light(True)
    try:
        pose = await robot.get_pose()
        scope = evidence_scope if evidence_scope is not None else nullcontext()
        with scope:
            found = await vision.detect_trays_multi(list(colors), pose, waypoint=waypoint)
            blocks = (
                await vision.detect_blocks_multi(
                    [block_color for block_color, _tray_color in placed],
                    pose,
                    waypoint=waypoint,
                    purpose=PURPOSE_TRAY_BLOCK_TOP,
                )
                if placed
                else {}
            )
    finally:
        await robot.light(False)
    pool: dict[str, SlotObservation] = {}
    trays: dict[str, TrayObject] = {}
    for color in colors:
        objects = found.get(color) or []
        if not objects:
            continue
        key = WorkspaceObject.tray(color).constellation_key
        chosen = _nearest_to_prior(objects, slot_prior(key))
        pool[key] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=chosen.angle)
        trays[color] = chosen
    for block_color, tray_color in placed:
        key = WorkspaceObject.tray(tray_color).constellation_key
        if key in pool:
            continue  # 槽观测优先（带框角）
        objects = blocks.get(block_color) or []
        if not objects:
            continue
        chosen = _nearest_to_prior(objects, slot_prior(key))
        pool[key] = SlotObservation(x_m=chosen.x, y_m=chosen.y, frame_angle_deg=None)
    return BoardObservation(pool=pool, trays=trays)


def _nearest_to_prior(objects, prior: tuple[float, float] | None):
    """离先验最近的候选；先验缺失（None）取首个。"""
    if prior is None:
        return objects[0]
    return min(objects, key=lambda candidate: math.hypot(candidate.x - prior[0], candidate.y - prior[1]))


__all__ = ["BoardObservation", "observe_board"]
