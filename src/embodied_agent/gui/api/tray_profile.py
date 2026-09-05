# SPDX-License-Identifier: Apache-2.0
"""静态托盘构型档案 REST adapter（issue #1401，sub #1383）。

端点（前缀 ``/tray-profile``）：

- ``GET /api/tray-profile`` → ``TrayProfileView``：最新档案（无档案
  ``profile=null`` 空态）+ 会话视图（同一时刻全量状态）；
- ``POST /api/tray-profile/session/start`` → 开始建档会话（无任务运行中 +
  机械臂在线，重复开启 409 ``session_active``）；
- ``POST /api/tray-profile/session/capture``（body ``{waypoint}``）→ 移动到
  托盘观察位采帧并累计槽观测，返回已集齐槽位清单 + 图像证据；
- ``POST /api/tray-profile/session/commit``（body ``{model_id}``）→ 恰六槽 →
  ``TrayProfileBuilder.build_from_observations`` 保存新 revision 档案；缺任一槽
  409 ``incomplete_slots``（部分槽拒绝），构建失败 400 ``invalid_observations``
  且旧档案不受影响；成功清会话；
- ``POST /api/tray-profile/session/cancel`` → 丢弃会话（无会话 409
  ``session_not_active``）。

模式限制：仅调试阶段使用——任务运行中（正式评审任务执行期）建档操作
（start/capture/commit）409 ``task_busy``，cancel 允许（任务运行中急停丢弃会话）。
Pydantic 请求/响应模型为字段名单一事实来源，前端 api.js 照抄。
"""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from embodied_agent.agent.tray_profile.build_session import (
    TrayProfileBuildError,
    TrayProfileBuildService,
)
from embodied_agent.runtime_config import RuntimeConfigError


class TrayProfileCaptureRequest(BaseModel):
    """采帧载荷：观察位名必填（未示教/未知由服务判 409 waypoint_missing）。"""

    waypoint: str = Field(min_length=1)


class TrayProfileCommitRequest(BaseModel):
    """提交载荷：托盘型号必填（档案 model_id 字段）。"""

    model_id: str = Field(min_length=1)


class TraySlotView(BaseModel):
    """槽视图：局部坐标（档案 slots）或世界系观测（会话 collected_slots），
    字段同名，语义由所在容器区分。"""

    slot_id: str
    x_m: float
    y_m: float
    direction_deg: float | None


class TrayProfileSummaryView(BaseModel):
    """最新档案摘要：revision/slots/evidence_ids（无档案时整字段 null = 空态）。"""

    revision: int
    profile_id: str
    model_id: str
    created_at: str
    geometry_digest: str
    evidence_ids: list[str]
    slots: list[TraySlotView]


class TrayProfileSessionView(BaseModel):
    """建档会话视图：stage idle/collecting + 已集齐槽/缺失槽/图像证据。"""

    stage: Literal["idle", "collecting"]
    collected_slots: list[TraySlotView]
    missing_slots: list[str]
    evidence_ids: list[str]
    captured_waypoints: list[str]
    last_capture_waypoint: str | None


class TrayProfileView(BaseModel):
    """全量状态视图（GET 与全部会话端点的统一响应）。"""

    profile: TrayProfileSummaryView | None
    session: TrayProfileSessionView


def create_tray_profile_router(service: TrayProfileBuildService) -> APIRouter:
    """托盘建档路由；service 为组合根唯一实例（builder+store 注入，禁自建）。"""
    router = APIRouter(prefix="/tray-profile")

    def _raise(exc: TrayProfileBuildError) -> None:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"reason": exc.reason, "message": exc.detail},
        ) from exc

    @router.get("", response_model=TrayProfileView)
    async def tray_profile_status():
        try:
            # status_view 同步扫盘校验（store.load），经线程池出事件循环（先例 verticality）
            return await asyncio.to_thread(service.status_view)
        except (RuntimeConfigError, OSError) as exc:
            # 档案损坏由组合根启动校验拦截；运行期再损属服务器异常，显式 500 不兜底
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.post("/session/start", response_model=TrayProfileView)
    async def tray_profile_start():
        try:
            return await service.start()
        except TrayProfileBuildError as exc:
            _raise(exc)

    @router.post("/session/capture", response_model=TrayProfileView)
    async def tray_profile_capture(req: TrayProfileCaptureRequest):
        try:
            return await service.capture(req.waypoint)
        except TrayProfileBuildError as exc:
            _raise(exc)

    @router.post("/session/commit", response_model=TrayProfileView)
    async def tray_profile_commit(req: TrayProfileCommitRequest):
        try:
            return await service.commit(req.model_id)
        except TrayProfileBuildError as exc:
            _raise(exc)

    @router.post("/session/cancel", response_model=TrayProfileView)
    async def tray_profile_cancel():
        try:
            return await service.cancel()
        except TrayProfileBuildError as exc:
            _raise(exc)

    return router


__all__ = [
    "TrayProfileCaptureRequest",
    "TrayProfileCommitRequest",
    "TrayProfileSessionView",
    "TrayProfileSummaryView",
    "TrayProfileView",
    "create_tray_profile_router",
]
