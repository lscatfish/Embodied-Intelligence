# SPDX-License-Identifier: Apache-2.0
"""任务二 E2E 安全裁判移动（#1852）：测试侧注入「现场有人动了台面」扰动。

``JudgeAction`` 描述一次裁判移动（工作台局部系坐标——与 ``SimWorld.set_block_pose``
/``set_tray_pose`` 同口径），``apply_judge_action`` 执行并留痕：

1. trace 记录移动前 truth（``judge_move`` 事件，payload 带 action 与 truth_before）；
2. 安全校验（拒绝 = 业务结论，trace 写明确拒绝事件后正常返回，不动世界）：

   - block：目标色块存在且 ``state`` 非 GRIPPED/IN_SLOT（持有中/已入槽不搬运）；
   - tray：``world.toolhead.holding is None``（持块期间移动托盘拒绝）——持块期间
     移动**工作台**不提供任何 action 构造路径（``kind`` 只有 block/tray，
     #1469 竞态不伪装解决）；

3. 调用 ``world.set_block_pose``/``set_tray_pose`` 公开接口（不触私有引擎写）；
4. trace 记录移动后 truth（payload.truth_after）。

移动执行中的异常：trace 记 ``judge_move``（payload.error）后**原样上抛**，
不伪造成功。

truth 只引用公开字段必要项（块色/xy/z/yaw/state、托盘 xy/yaw、持有色），
不复制 ``SimWorld.snapshot`` 全 schema。只在测试侧消费，无生产调用方
（不新增 AGENT/GUI/CLI 入口）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from e2e_trace import E2ETraceWriter

from simulator.world.entities import BlockState

if TYPE_CHECKING:
    from simulator.world.world import SimWorld


@dataclass(frozen=True)
class JudgeAction:
    """一次裁判移动描述（值对象）。

    trigger：语义注入边界（before_source_observation / before_target_observation
    ——直驱 harness 在 ``execute_one`` 前统一消费，两值在边界层同点触发，
    枚举保留供未来细粒度注入）。
    kind：block（搬运方块，color 必填）/ tray（移动托盘，color 恒 None）。
    x_m/y_m/yaw_rad：**工作台局部系**（与 SimWorld.set_block_pose/set_tray_pose
    同口径；yaw 弧度逆时针为正）。
    """

    trigger: Literal["before_source_observation", "before_target_observation"]
    kind: Literal["block", "tray"]
    color: str | None
    x_m: float
    y_m: float
    yaw_rad: float


def world_truth(world: "SimWorld") -> dict[str, object]:
    """世界紧凑真值（公开字段必要项，judge_move 前后快照与测试断言共用）。"""
    return {
        "blocks": [
            {
                "color": block.color.value,
                "x": block.x,
                "y": block.y,
                "z": block.z,
                "yaw": block.yaw,
                "state": block.state.value,
            }
            for block in world.blocks
        ],
        "tray": {"x": world.tray.x, "y": world.tray.y, "yaw": world.tray.yaw},
        "holding": world.toolhead.holding.color.value if world.toolhead.holding is not None else None,
    }


def _action_payload(action: JudgeAction) -> dict[str, object]:
    """action 的 JSON 序列化形态（trigger/kind/颜色/目标位姿）。"""
    return {
        "trigger": action.trigger,
        "kind": action.kind,
        "color": action.color,
        "x_m": action.x_m,
        "y_m": action.y_m,
        "yaw_rad": action.yaw_rad,
    }


async def apply_judge_action(action: JudgeAction, *, world: "SimWorld", trace: E2ETraceWriter) -> bool:
    """执行一次裁判移动：留痕 → 安全校验 → 公开接口写入 → 留痕。

    返回是否实际移动（校验拒绝返回 False，trace 有明确拒绝事件；世界不动）。
    写入异常记 payload.error 后原样上抛。
    """
    base_payload = _action_payload(action)
    await trace.emit(
        "judge_move",
        source="judge",
        payload={**base_payload, "truth_before": world_truth(world)},
    )
    rejected = _reject_reason(action, world)
    if rejected is not None:
        await trace.emit(
            "judge_move",
            source="judge",
            payload={**base_payload, "rejected": rejected, "truth_before": world_truth(world)},
        )
        return False
    try:
        if action.kind == "block":
            block = _block_of(action, world)
            world.set_block_pose(block, action.x_m, action.y_m, action.yaw_rad)
        else:
            world.set_tray_pose(action.x_m, action.y_m, action.yaw_rad)
    except Exception as exc:  # noqa: BLE001 - 留痕后原样上抛，不伪造成功
        await trace.emit(
            "judge_move",
            source="judge",
            payload={**base_payload, "error": repr(exc), "truth_before": world_truth(world)},
        )
        raise
    await trace.emit(
        "judge_move",
        source="judge",
        payload={**base_payload, "truth_after": world_truth(world)},
    )
    return True


def _block_of(action: JudgeAction, world: "SimWorld"):
    """按颜色解析目标块（找不到返回 None——校验层统一拒绝）。"""
    if action.color is None:
        return None
    return next((block for block in world.blocks if block.color.value == action.color), None)


def _reject_reason(action: JudgeAction, world: "SimWorld") -> str | None:
    """安全校验：返回拒绝原因（None = 通过）。"""
    if action.kind == "block":
        block = _block_of(action, world)
        if block is None:
            return f"目标色块不存在: {action.color}"
        if block.state is BlockState.GRIPPED:
            return f"块 {action.color} 持有中（gripped），拒绝搬运"
        if block.state is BlockState.IN_SLOT:
            return f"块 {action.color} 已入槽（in_slot），拒绝搬运"
        return None
    if world.toolhead.holding is not None:
        return f"持有 {world.toolhead.holding.color.value} 中，拒绝移动托盘"
    return None
