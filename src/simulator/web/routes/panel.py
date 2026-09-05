# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板吸盘/姿态人工干预路由（issue #868）+ 裁判模式采图失败注入
（issue #1403）：吸盘按钮/扶正/yaw 步进（5 端点）+ 一次一采图失败注入（2 端点）。

自 `web/app.py` 单工厂纯搬迁（#868）：`world`/`scene_lock`/`yaw_animator` 闭包变量
→ `ctx.` 前缀机械改写，handler 内部逻辑一字不改（HTTP 面零变化）。

错误语义：被拒绝（持有中/场景锁定/未知目标/非法档位）返回 ok:false + 原因字符串
（HTTP 200，前端按 ok 字段分流），不抛 500——与既有拖拽端点 409 风格区分：这些
端点的唯一消费者是本 Web 前端，结构化 ok 载荷让前端统一处理反馈。
grip/release 是泵开关（issue #508）：GRIP=开泵、RELEASE=关泵，全幂等恒 ok，
返回 {ok, holding, pump_on}，不做 ok:false 分支。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter
from pydantic import BaseModel

from simulator.world.entities import BlockColor
from simulator.world.errors import SimulatorError

if TYPE_CHECKING:
    from simulator.web.app import PanelContext


class _RightBlockRequest(BaseModel):
    """扶正单块：body 带颜色标识（BlockColor.value）。"""

    color: str


class _RotateYawRequest(BaseModel):
    """对象 yaw 步进：target 标识点选对象 + delta_deg 角度增量（度，±5/±45 档位）。

    target 格式："block:<color>"（方块）/ "tray"（托盘整板）/ "card:<slot>"（任务卡）。
    """

    target: str
    delta_deg: float


def register_panel_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册吸盘/姿态人工干预域 5 端点（issue #503/#508）。"""

    @router.post("/api/panel/grip")
    async def panel_grip() -> dict:
        """开泵（GRIP）：直接调 SimWorld.grip()（与 TCP GRIP 同一底层实现，禁止复制抓放语义）。

        GRIP = 开泵，泵开期间持续判定自动吸附（引擎接触 + 投影圆包含）。返回
        {ok, holding, pump_on}——ok 恒 True（开关动作不会失败）；holding 为当前持有色
        （可为 null，吸没吸到由视觉复测/快照暴露）。**锁场景不锁臂**：吸盘按钮是机械臂
        操作，不受场景锁约束（与 arm/jog 同语义）。
        """
        block = ctx.world.grip()
        return {
            "ok": True,
            "holding": block.color.value if block else None,
            "pump_on": True,
        }

    @router.post("/api/panel/release")
    async def panel_release() -> dict:
        """关泵（RELEASE）：直接调 SimWorld.release()（与 TCP RELEASE 同一底层实现）。

        持有则解焊沉降落定、未持有只关泵。返回 {ok, holding, pump_on}——ok 恒 True，
        holding 恒 None（放下的语义）、pump_on 恒 False（泵已关）。
        """
        ctx.world.release()
        return {"ok": True, "holding": None, "pump_on": False}

    @router.post("/api/panel/right_block")
    async def right_block(body: _RightBlockRequest) -> dict:
        """扶正单块：保持方块 XY，姿态写回直立（彩色面朝上）。场景锁与持有中拒绝。"""
        if ctx.scene_lock.locked:
            return {"ok": False, "reason": "场景已锁定，扶正操作被禁用"}
        # 注定失败的请求在打断在途动画之前拒绝（issue #1109）：先解析颜色
        try:
            color = BlockColor(body.color)
        except ValueError as exc:
            return {"ok": False, "reason": str(exc)}
        # 扶正写方块位姿，在途旋转动画先让位（issue #561）
        await ctx.yaw_animator.stop_and_wait()
        try:
            ctx.world.right_block(color)
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True}

    @router.post("/api/panel/right_all_blocks")
    async def right_all_blocks() -> dict:
        """全部扶正：所有方块原地直立。场景锁与持有中拒绝。"""
        if ctx.scene_lock.locked:
            return {"ok": False, "reason": "场景已锁定，扶正操作被禁用"}
        # 持有中必拒（world.right_all_blocks 持锁复核兜底）：注定失败的请求在打断
        # 在途动画之前拒绝（issue #1109），复用 toolhead.holding 只读判定
        if ctx.world.toolhead.holding is not None:
            return {"ok": False, "reason": "吸盘持有方块中，不能全部扶正"}
        await ctx.yaw_animator.stop_and_wait()
        try:
            ctx.world.right_all_blocks()
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True}

    @router.post("/api/panel/rotate_yaw")
    async def rotate_yaw(body: _RotateYawRequest) -> dict:
        """对象 yaw 步进（绕世界 Z 轴，±5°/±45°）：方块/托盘整板/任务卡——分步过程动画
        （issue #553/#561）：YawAnimator 按恒角速度逐小步真实推进（中间帧即真实状态，
        10Hz 轮询逐帧呈现），返回即到位；动画中再点打断续转，被打断的请求回
        interrupted:true。场景锁拒绝；档位/目标错误 ok:false。"""
        if ctx.scene_lock.locked:
            return {"ok": False, "reason": "场景已锁定，yaw 步进操作被禁用"}
        try:
            completed = await ctx.yaw_animator.rotate(body.target, body.delta_deg)
        except (ValueError, SimulatorError) as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "interrupted": not completed}

    @router.post("/api/panel/fail_next_capture")
    async def panel_fail_next_capture() -> dict:
        """裁判模式一次一采图失败注入（issue #1403）：置位后下一次视觉 TCP CAPTURE
        不写图、回 ``FAILED;0;CAPTURE;`` 并自动解除（消费一次即失效）。

        与 grip/release 同属面板人工干预域（frontend 消费形态一致）：不改变世界
        状态，故**不受场景锁约束**（锁的是布局冻结，不是裁判注入）；未接线
        （非 `run_sim` 装配，无视觉 TCP 服务）返回 ok:false + 原因——失败如实
        报告，不伪装注入成功。
        """
        controller = ctx.fail_next_capture() if ctx.fail_next_capture else None
        if controller is None:
            return {"ok": False, "reason": "仿真视觉服务未接线，无法注入采图失败"}
        controller.arm_fail_next_capture()
        return {"ok": True, "armed": True}

    @router.get("/api/panel/fail_next_capture")
    async def panel_fail_next_capture_status() -> dict:
        """查询一次一采图失败注入是否已置位（arm 后等待下一次 CAPTURE 消费）。"""
        controller = ctx.fail_next_capture() if ctx.fail_next_capture else None
        return {"armed": controller is not None and controller.fail_next_capture_armed}
