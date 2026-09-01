# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板布局存档路由（issue #868）：布局存档（4 端点）。

自 `web/app.py` 单工厂纯搬迁（#868）：`store` 闭包变量 → `ctx.layout_store`，
handler 内部逻辑一字不改（HTTP 面零变化）。handler 内磁盘 I/O（列表/读写/删）一律
`asyncio.to_thread` 下放线程池；引擎快照捕获（save）与 `world.apply_layout`（load）
留在事件循环（scene.py 纪律，与 scene_write_window 独占窗口一致，#1105）。
"""

from __future__ import annotations

import asyncio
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
        """布局存档列表：names（含 layout.yaml 的存档名，排序）+ last（last 指针）。

        列表扫描与 last 指针读取是纯文件 I/O，to_thread 下放线程池（事件循环禁阻塞 I/O）。
        """
        names = await asyncio.to_thread(ctx.layout_store.list_layouts)
        last = await asyncio.to_thread(ctx.layout_store.read_last)
        return {"names": names, "last": last}

    @router.post("/api/layouts/save")
    async def save_layout(body: _LayoutActionRequest) -> dict:
        """保存当前布局快照（同名覆盖，不弹确认）。持有中/非法名 → ok:false + 原因；
        运动中（executor.busy）→ 409。保存不改世界状态，不受场景锁约束。"""
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒保存：请等待当前运动结束后再保存布局")
        try:
            # 快照捕获（引擎读）留在事件循环保证读取原子；落盘（可能含数 MB 卡片图片）
            # to_thread 下放线程池（事件循环禁阻塞 I/O）
            data = ctx.layout_store.snapshot(ctx.world)
            await asyncio.to_thread(ctx.layout_store.write_snapshot, body.name, data)
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "name": body.name}

    @router.post("/api/layouts/load")
    async def load_layout(body: _LayoutActionRequest) -> dict:
        """载入布局（场景级重摆）：场景锁/运动中 → 409；未知名 → 404；持有中/存档损坏
        → ok:false + 原因。成功返回后刷新 last 指针（write_last）。"""
        if ctx.scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，载入布局被禁用")
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒载入：请等待当前运动结束后再载入布局")
        names = await asyncio.to_thread(ctx.layout_store.list_layouts)
        if body.name not in names:
            raise HTTPException(status_code=404, detail=f"布局存档不存在: {body.name}")
        # 载入是场景级重摆（改写全部位姿）：场景写入独占窗口（issue #1098：
        # 占运动通道——重摆不再落在在途插值脚下 + 在途旋转动画让位 issue #561）。
        # 读盘（load_data，可能含数 MB 卡片图片）to_thread 下放；`world.apply_layout`
        # 引擎重摆留在事件循环（scene.py 纪律）
        async with ctx.scene_write_window():
            try:
                data = await asyncio.to_thread(ctx.layout_store.load_data, body.name)
                ctx.world.apply_layout(data)
                await asyncio.to_thread(ctx.layout_store.write_last, body.name)
            except SimulatorError as exc:
                return {"ok": False, "reason": str(exc)}
        return {"ok": True, "name": body.name}

    @router.post("/api/layouts/delete")
    async def delete_layout(body: _LayoutActionRequest) -> dict:
        """删除布局存档；未知名 → 404。删除不改世界状态，不受场景锁约束。"""
        names = await asyncio.to_thread(ctx.layout_store.list_layouts)
        if body.name not in names:
            raise HTTPException(status_code=404, detail=f"布局存档不存在: {body.name}")
        await asyncio.to_thread(ctx.layout_store.delete, body.name)
        return {"ok": True}
