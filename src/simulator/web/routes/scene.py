# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板场景路由（issue #868）：视图/画面/裁判拖拽/随机重置/任务卡/场景锁（14 端点）。

自 `web/app.py` 单工厂纯搬迁（#868）：`_view()` 闭包 → `PanelContext.view()`，
`world`/`scene_lock`/`yaw_animator` 等闭包变量 → `ctx.` 前缀机械改写，handler 内部
逻辑一字不改（HTTP 面零变化）。
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from simulator.store.layout_store import sniff_image_ext
from simulator.world.entities import CARD_HALF_X, CARD_HALF_Y, BlockColor, BlockState, TaskCard
from simulator.world.errors import SimulatorError
from simulator.world.world import clamp_point_to_fence

if TYPE_CHECKING:
    from simulator.web.app import PanelContext
    from simulator.world.world import SimWorld

# 任务卡图片媒体类型映射：扩展名（sniff_image_ext 唯一魔数源）→ MIME；未识别 → octet-stream
_IMAGE_MEDIA_TYPES = {"png": "image/png", "jpeg": "image/jpeg"}


class _MoveRequest(BaseModel):
    """平面移动请求：x/y 米 + yaw 弧度（工作台局部系或基系，随端点语义）。"""

    x: float
    y: float
    yaw: float = 0.0


class _LockRequest(BaseModel):
    locked: bool


class _RandomizeRequest(BaseModel):
    """一键随机：可带种子复现，不传为真随机。"""

    seed: int | None = Field(default=None)


def _sniff_image_media_type(data: bytes) -> str:
    """按魔数嗅探图片字节的媒体类型：魔数嗅探唯一实现在 store/layout_store.sniff_image_ext，
    本函数只做扩展名 → MIME 映射（禁止第二份魔数表）。"""
    return _IMAGE_MEDIA_TYPES.get(sniff_image_ext(data), "application/octet-stream")


def _find_card(world: SimWorld, slot: int) -> TaskCard:
    for card in world.task_cards:
        if card.slot_index == slot:
            return card
    raise HTTPException(status_code=404, detail=f"任务卡卡位不存在: {slot}")


def register_scene_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册场景域 14 端点（视图/画面/裁判拖拽/随机重置/任务卡/场景锁）。"""

    # ---------- 状态与画面 ----------

    @router.get("/api/snapshot")
    async def get_snapshot() -> dict:
        """世界快照（SimWorld.snapshot() 原样透出，对外协议，字段一字不改）。"""
        return ctx.world.snapshot()

    @router.get("/api/panel/view")
    async def get_panel_view() -> dict:
        """面板内部视图（SimWorld.panel_view() + app 层附加场景锁）：引擎真值直喂前端。

        sim 自有面板内部通道（ADR 0019 预留），与对外 GET /api/snapshot 并行——
        方块/托盘板基系 3D 位姿（含 z 与四元数姿态）、几何尺寸表供前端纯渲染；
        对外 snapshot 字段一字不改。`scene_locked` 由 app 层附加（会话态场景锁，
        issue #457），不放 world。裁判 POST 返回体统一切为视图载荷。
        """
        return ctx.view()

    @router.get("/api/frame.jpeg")
    async def get_frame() -> Response:
        """腕部相机实时画面（面板预览出图服务按当前法兰位姿出 JPEG，#923）。

        渲染放线程池（issue #642）：软渲染一帧耗时随分辨率走数百毫秒，
        同步调用会把视图轮询/点动/TCP 全堵在同一事件循环上。
        """
        jpeg = await asyncio.to_thread(ctx.preview_capture.render_jpeg)
        return Response(content=jpeg, media_type="image/jpeg")

    # ---------- 裁判模式 ----------

    @router.post("/api/blocks/{color}/move")
    async def move_block(color: str, body: _MoveRequest) -> dict:
        if ctx.scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，拖拽操作被禁用")
        try:
            block_color = BlockColor(color)
        except ValueError:
            raise HTTPException(status_code=404, detail=f"未知方块颜色: {color}") from None
        block = next(b for b in ctx.world.blocks if b.color is block_color)
        if block.state is BlockState.GRIPPED:
            raise HTTPException(status_code=409, detail=f"方块 {color} 被吸盘持有中，拒动")
        # 裁判拖拽：工作台局部系位姿写入引擎（实体 = 引擎刚体视图，ADR 0019）；
        # 落点钳制在隐形围栏内（对象整体留在围栏内，issue #503；方块半边长 = edge/2）；
        # 在途旋转动画先让位（issue #561，同对象写入打断续转）
        half = block.edge / 2.0
        x, y = clamp_point_to_fence(body.x, body.y, half, half)
        await ctx.yaw_animator.stop_and_wait()
        ctx.world.set_block_pose(block, x, y, body.yaw)
        return ctx.view()

    @router.post("/api/tray/move")
    async def move_tray(body: _MoveRequest) -> dict:
        if ctx.scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，拖拽操作被禁用")
        # 托盘板落点钳制（半宽读 Plate 实体，单一数据源；尺寸常量不复制数字）
        x, y = clamp_point_to_fence(body.x, body.y, ctx.world.tray.plate.half_x, ctx.world.tray.plate.half_y)
        # 托盘位姿写入：板上接触方块钢体随动（摩擦力简化等效，issue #549，
        # 骑板方块判定/变换/状态重判都在 set_tray_pose 内部）；在途旋转动画先让位
        # （issue #561：拖拽提交与动画同写托盘位姿，打断续转防交错）
        await ctx.yaw_animator.stop_and_wait()
        ctx.world.set_tray_pose(x, y, body.yaw)
        return ctx.view()

    @router.post("/api/cards/{slot}/move")
    async def move_card(slot: int, body: _MoveRequest) -> dict:
        if ctx.scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，拖拽操作被禁用")
        card = _find_card(ctx.world, slot)
        # 任务卡落点钳制（卡几何单一数据源在 entities 常量）；在途旋转动画先让位（issue #561）
        x, y = clamp_point_to_fence(body.x, body.y, CARD_HALF_X, CARD_HALF_Y)
        await ctx.yaw_animator.stop_and_wait()
        card.x, card.y, card.yaw = x, y, body.yaw
        return ctx.view()

    @router.post("/api/workbench/move")
    async def move_workbench(body: _MoveRequest) -> dict:
        # 两级叠加：场景锁 = 总闸（先查）；workbench.locked 语义不变（默认 True 只锁工作台）
        if ctx.scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，拖拽操作被禁用")
        if ctx.world.workbench.locked:
            raise HTTPException(status_code=409, detail="工作台已锁定，先 POST /api/workbench/lock 解锁")
        # 工作台变换变化 → 全实体（方块/托盘板）基系位姿须重镜像到引擎；
        # 重镜像改写全部引擎位姿，在途旋转动画先让位（issue #561）
        await ctx.yaw_animator.stop_and_wait()
        ctx.world.workbench.x, ctx.world.workbench.y, ctx.world.workbench.yaw = body.x, body.y, body.yaw
        ctx.world.sync_entities_to_engine()
        return ctx.view()

    @router.post("/api/workbench/lock")
    async def lock_workbench(body: _LockRequest) -> dict:
        ctx.world.workbench.locked = body.locked
        return ctx.view()

    @router.post("/api/cards/{slot}/image")
    async def upload_card_image(slot: int, request: Request) -> dict:
        """上传任务卡图片（#960 像素契约的上传闸）。

        固定顺序：读体（空体 400）→ 经共享 CardTextureService 解码校验（线程池
        下放，坏图显式转 422——app 层 SimulatorError 全局 handler 会转 409，本
        端点必须拦截改写；此时尚未写 world，旧图保持不变）→ `world.set_card_image`
        原子替换原始字节 → 返回视图载荷。原始字节是 GET/布局存档的无损真值，
        派生像素不落库。
        """
        _find_card(ctx.world, slot)
        data = await request.body()
        if not data:
            raise HTTPException(status_code=400, detail="请求体为空：需要图片字节")
        try:
            await asyncio.to_thread(ctx.card_textures.validate_upload, slot, data)
        except SimulatorError as exc:
            raise HTTPException(status_code=422, detail=f"任务卡 {slot} 图片不可解码: {exc}") from exc
        ctx.world.set_card_image(slot, data)
        return ctx.view()

    @router.get("/api/cards/{slot}/image")
    async def get_card_image(slot: int) -> Response:
        """任务卡原始上传字节（逐字节无损，供上传回显与面板 3D 观察窗贴图）。

        CAPTURE 渲染已不走本端点（任务卡内容经渲染快照 card_textures 下发，#960）。
        无图 404；MIME 沿用魔数嗅探；不得把规范化 RGB 像素暴露为 GET 结果。
        """
        _find_card(ctx.world, slot)
        image = ctx.world.card_image(slot)
        if image is None:
            raise HTTPException(status_code=404, detail=f"任务卡 {slot} 尚无上传图片")
        return Response(content=image, media_type=_sniff_image_media_type(image))

    @router.post("/api/randomize")
    async def randomize(body: _RandomizeRequest) -> dict:
        # 整体重摆 = 场景级重摆（与载入布局同语义）：场景锁拒绝（issue #1108——锁场景
        # 冻结布局供演练，随机重摆不得绕过冻结）；场景写入独占窗口（issue #1098：
        # 占运动通道——在途运动排队走完后再重摆，重摆不再落在插值脚下 + 在途旋转
        # 动画让位 issue #561）
        if ctx.scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，一键随机被禁用")
        async with ctx.scene_write_window():
            ctx.world.randomize_layout(seed=body.seed)
        return ctx.view()

    @router.post("/api/reset")
    async def reset() -> dict:
        # 场景级重摆（重物化回默认布局）：场景锁拒绝（issue #1108，同 randomize/载入
        # 布局语义）；reset 走 rematerialize（#485 吞并 D），同受场景写入独占窗口
        # 保护（issue #1098）
        if ctx.scene_lock.locked:
            raise HTTPException(status_code=409, detail="场景已锁定，场景重置被禁用")
        async with ctx.scene_write_window():
            ctx.world.reset_to_default()
        return ctx.view()

    # ---------- 场景锁定键（issue #457，会话态内存，重启回默认不锁） ----------

    @router.get("/api/scene/lock")
    async def get_scene_lock() -> dict:
        """场景锁状态（面板会话态，独立端点供 curl/测试读取）。"""
        return {"locked": ctx.scene_lock.locked}

    @router.post("/api/scene/lock")
    async def set_scene_lock(body: _LockRequest) -> dict:
        ctx.scene_lock.locked = body.locked
        return ctx.view()
