# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板布局存档路由（issue #868）：布局存档（4 端点）。

自 `web/app.py` 单工厂纯搬迁（#868）：`store` 闭包变量 → `ctx.layout_store`，
handler 内部逻辑一字不改（HTTP 面零变化）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from simulator.world.errors import SimulatorError

if TYPE_CHECKING:
    from simulator.web.app import PanelContext


class _LayoutActionRequest(BaseModel):
    """布局存档操作请求（issue #507）：name = 布局名（save/load/delete 共用）。"""

    name: str


def register_layouts_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册布局存档域 4 端点（issue #507：多份命名布局存档）。

    错误语义：保存/载入被拒（持有中/损坏/非法名）返回 ok:false + 原因（HTTP 200，
    结构化载荷让前端统一处理反馈）；未知名 404（客户端错误）；运动中/场景锁 409。
    保存与删除不改世界状态，不受场景锁约束；载入是场景级重摆，与拖拽同受锁约束。
    """

    @router.get("/api/layouts")
    async def get_layouts() -> dict:
        """布局存档列表：names（含 layout.yaml 的存档名，排序）+ last（last 指针）。"""
        return {"names": ctx.layout_store.list_layouts(), "last": ctx.layout_store.read_last()}

    @router.post("/api/layouts/save")
    async def save_layout(body: _LayoutActionRequest) -> dict:
        """保存当前布局快照（同名覆盖，不弹确认）。持有中/非法名 → ok:false + 原因；
        运动中（executor.busy）→ 409。保存不改世界状态，不受场景锁约束。"""
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒保存：请等待当前运动结束后再保存布局")
        try:
            ctx.layout_store.save(ctx.world, body.name)
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "name": body.name}

    @router.post("/api/layouts/load")
    async def load_layout(body: _LayoutActionRequest) -> dict:
        """载入布局（场景级重摆）：场景锁/运动中 → 409；未知名 → 404；持有中/存档损坏
        → ok:false + 原因。成功返回后刷新 last 指针（store.apply 内部）。"""
        if ctx.scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，载入布局被禁用")
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒载入：请等待当前运动结束后再载入布局")
        if body.name not in ctx.layout_store.list_layouts():
            raise HTTPException(status_code=404, detail=f"布局存档不存在: {body.name}")
        # 载入是场景级重摆（改写全部位姿）：场景写入独占窗口（issue #1098：
        # 占运动通道——重摆不再落在在途插值脚下 + 在途旋转动画让位 issue #561）
        async with ctx.scene_write_window():
            try:
                ctx.layout_store.apply(ctx.world, body.name)
            except SimulatorError as exc:
                return {"ok": False, "reason": str(exc)}
        return {"ok": True, "name": body.name}

    @router.post("/api/layouts/delete")
    async def delete_layout(body: _LayoutActionRequest) -> dict:
        """删除布局存档；未知名 → 404。删除不改世界状态，不受场景锁约束。"""
        if body.name not in ctx.layout_store.list_layouts():
            raise HTTPException(status_code=404, detail=f"布局存档不存在: {body.name}")
        ctx.layout_store.delete(body.name)
        return {"ok": True}
