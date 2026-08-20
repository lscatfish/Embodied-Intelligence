"""GUI 拍照区角色与 REST adapter。"""

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.server import GuiServer
from embodied_agent.robot.waypoint import SCENE_OBS, SOURCE_AREA_OBS, TARGET_AREA_OBS, TASK_CARD_OBS

ZONE_KEYS = [SCENE_OBS, TASK_CARD_OBS, SOURCE_AREA_OBS, TARGET_AREA_OBS]
CALIB_ZONE_KEYS = {SOURCE_AREA_OBS, TARGET_AREA_OBS}
STANDARD_TARGET_DESCS = {SOURCE_AREA_OBS: "物块上表面"}


class ZoneGotoRequest(BaseModel):
    key: str


def create_zone_router(gui: GuiServer) -> APIRouter:
    """创建拍照区查询、示教和移动路由。"""
    router = APIRouter()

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
        gui.push_waypoint_update(req.key, {"x": pose.x, "y": pose.y, "z": pose.z})
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}}

    @router.post("/zones/goto")
    async def goto_zone(req: ZoneGotoRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = gui.waypoints.get(req.key)
        if pose is None:
            raise HTTPException(status_code=404, detail=f"点位 {req.key} 不存在")
        await gui.robot_move_to(pose)
        return {"ok": True}

    return router
