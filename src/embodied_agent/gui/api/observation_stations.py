"""任务二观测站位 REST adapter（issue #550）：站位清单进前端。

站位配置 = 2 个主观察位各挂 0~N 个子观察点；子点位是 waypoints.json 里的点位，
标定属主/检测类别从所属区主观察位派生。点位行经 gui.waypoints 读写，站位归属经
gui.stations 配置读写，两处变更同步落盘。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.agent.tasks.observation_stations import AREA_MAIN_STATIONS
from embodied_agent.robot.waypoint import pose_is_taught

if TYPE_CHECKING:
    from embodied_agent.gui.server import GuiServer


class AddSubStationRequest(BaseModel):
    area: str


def create_observation_stations_router(gui: GuiServer) -> APIRouter:
    """创建任务二观测站位查询与子观察点增删路由。"""
    router = APIRouter()

    @router.get("/observation-stations")
    async def get_observation_stations():
        all_waypoints = gui.waypoints.list_all()
        areas = []
        for area, main in AREA_MAIN_STATIONS.items():
            main_wp = all_waypoints.get(main.waypoint)
            sub_stations = []
            for station in gui.stations.stations(area)[1:]:
                wp = all_waypoints.get(station.waypoint) or {}
                sub_stations.append(
                    {
                        "name": station.waypoint,
                        "note": wp.get("note", ""),
                        "taught": pose_is_taught(gui.waypoints.get(station.waypoint)),
                        "pinned": bool(wp.get("pinned", False)),
                    }
                )
            areas.append(
                {
                    "key": area,
                    "label": gui.stations.area_label(area),
                    "main": {
                        "waypoint": main.waypoint,
                        "note": (main_wp or {}).get("note", ""),
                        "taught": pose_is_taught(gui.waypoints.get(main.waypoint)),
                    },
                    "sub_stations": sub_stations,
                }
            )
        return {"areas": areas}

    @router.post("/observation-stations/sub")
    async def add_sub_station(req: AddSubStationRequest):
        if req.area not in AREA_MAIN_STATIONS:
            raise HTTPException(status_code=400, detail=f"未知区: {req.area}")
        # 自动命名并入 waypoints 存量名：防止撞上用户自建点位（撞名会静默复用其 note/坐标）
        name, note = gui.stations.add_sub_station(req.area, occupied_names=gui.waypoints.list_all())
        gui.waypoints.create(name, note)
        gui.push_waypoint_update(name, {"x": 0.0, "y": 0.0, "z": 0.0})
        return {"ok": True, "name": name, "note": note}

    @router.delete("/observation-stations/sub/{name}")
    async def remove_sub_station(name: str):
        try:
            gui.stations.remove_sub_station(name)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"补充观察点 {name} 不存在") from None
        try:
            gui.waypoints.delete(name)
        except KeyError as exc:
            # 配置校验已排除内设点位名进入 sub_stations；此分支仅为手改配置绕过的纵深防护
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True}

    return router
