# SPDX-License-Identifier: Apache-2.0
"""GUI 拍照区角色与 REST adapter。"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from embodied_agent.calibration.homography.grid_shapes import DEFAULT_SHAPE, resolve_shape
from embodied_agent.calibration.homography.reachability import (
    DEFAULT_GRID_STEP_MM,
    ESTIMATED_ANCHOR_DROP_M,
    describe_save_warning,
    find_unreachable,
    max_grid_step_mm,
    parse_tier_raises,
)
from embodied_agent.camera.store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.motion_control import require_motion_module
from embodied_agent.gui.server import GuiServer
from robot_protocol.waypoint_names import SCENE_OBS, SOURCE_AREA_OBS, TARGET_AREA_OBS, TASK_CARD_OBS

ZONE_KEYS = [SCENE_OBS, TASK_CARD_OBS, SOURCE_AREA_OBS, TARGET_AREA_OBS]
CALIB_ZONE_KEYS = {SOURCE_AREA_OBS, TARGET_AREA_OBS}
STANDARD_TARGET_DESCS = {SOURCE_AREA_OBS: "物块上表面"}


class ZoneGotoRequest(BaseModel):
    key: str


async def sweep_base_warning(config: AppConfig, store: CameraModelStore, pose, logger=None) -> str | None:
    """保存标定观察位时的扫点可达性软警告（issue #632，anchor 未知 → 估计值判定）。

    anchor 高度估计：有平面存档取 槽底接触高度 + 块边长（方块按立方体假设），
    无存档退观察位下方 ESTIMATED_ANCHOR_DROP_M；判定纯函数与 anchor 硬闸共用。
    档位配置损坏时预警层不拦截（标定 start 会硬报错），记日志返回 None。
    """
    try:
        raises = parse_tier_raises(config.camera_tier_raises_m)
    except ValueError as exc:
        if logger is not None:
            logger.log("calibration", "sweep_base_warning_skip", f"档位配置解析失败，跳过保存预警: {exc}")
        return None
    stored = await asyncio.to_thread(store.load)
    if stored is not None and stored.plane_archives is not None:
        block_m = float(getattr(config, "block_edge_mm", 30.0)) / 1000.0
        anchor_z = stored.plane_archives.slot_floor_touch_z + block_m
    else:
        anchor_z = pose.z - ESTIMATED_ANCHOR_DROP_M
    scale = float(getattr(config, "camera_tier_step_scale", 0.0))
    violations = find_unreachable(
        pose,
        anchor_z,
        grid_step_mm=DEFAULT_GRID_STEP_MM,
        raises_m=raises,
        shape=resolve_shape(DEFAULT_SHAPE),
        scale=scale,
    )
    if not violations:
        return None
    max_step = max_grid_step_mm(
        pose,
        anchor_z,
        grid_step_mm=DEFAULT_GRID_STEP_MM,
        raises_m=raises,
        shape=resolve_shape(DEFAULT_SHAPE),
        scale=scale,
    )
    return describe_save_warning(violations, anchor_z=anchor_z, grid_step_mm=DEFAULT_GRID_STEP_MM, max_step_mm=max_step)


def create_zone_router(gui: GuiServer, config: AppConfig, *, camera_model_store: CameraModelStore) -> APIRouter:
    """创建拍照区查询、示教和移动路由。"""
    router = APIRouter()
    # 拍照区前往是 debug 语义的快捷移动：挂统一运动控制闸（issue #1062），与
    # Agent 任务/标定会话互斥——未激活/被他人占用 409（detail={"active","message"}）
    _debug_gate = [Depends(require_motion_module(gui.motion_hub))]

    @router.get("/zones")
    async def list_zones():
        all_waypoints = gui.waypoints.list_all()
        return {
            "zones": [
                {
                    "key": key,
                    "label": (all_waypoints.get(key) or {}).get("note") or key,
                    "pose": all_waypoints.get(key),
                    "pinned": bool((all_waypoints.get(key) or {}).get("pinned", False)),
                    "needs_calibration": key in CALIB_ZONE_KEYS,
                }
                for key in ZONE_KEYS
            ]
        }

    @router.post("/zones/save")
    async def save_zone(req: ZoneGotoRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = await gui.robot_get_pose()
        gui.waypoints.set(req.key, pose)
        # 标定观察位：按默认参数估算扫点可达性，软警告（issue #632，anchor 后另有硬闸）
        warning = (
            await sweep_base_warning(config, camera_model_store, pose, logger=gui.logger)
            if req.key in CALIB_ZONE_KEYS
            else None
        )
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}, "warning": warning}

    @router.post("/zones/goto", dependencies=_debug_gate)
    async def goto_zone(req: ZoneGotoRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        # 与 /waypoints/goto 同一收敛路径（issue #1293）：KeyError→404、未示教→400
        try:
            await gui.robot_goto_waypoint(req.key)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc).strip("'")) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    return router
