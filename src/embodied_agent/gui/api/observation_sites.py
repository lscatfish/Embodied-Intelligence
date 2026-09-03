# SPDX-License-Identifier: Apache-2.0
"""任务二观察点 REST adapter（issue #1333 grilling 1/7：sites 口径改接）。

观察点配置 = ``observation_sites.json``（schema v2 平铺 sites 列表）；子观察点挂
在主观察位下（``{area}_sub_{n}`` 自动命名）。点位行经 gui.waypoints 读写，观察点
归属经 gui.sites 配置读写，两处变更同步落盘。旧 ``/api/observation-stations``
（areas 两区口径）随本改接退役，前后端同步切换（area 概念字段改 site/role 口径）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.agent.observation import MAIN_SITE_IDS
from embodied_agent.robot.waypoint import pose_is_taught

if TYPE_CHECKING:
    from embodied_agent.gui.server import GuiServer


class AddSubSiteRequest(BaseModel):
    site_id: str


def create_observation_sites_router(gui: GuiServer) -> APIRouter:
    """创建任务二观察点查询与子观察点增删路由。"""
    router = APIRouter()

    @router.get("/observation-sites")
    async def get_observation_sites():
        all_waypoints = gui.waypoints.list_all()
        sites = []
        for site in gui.sites.sites():
            wp = all_waypoints.get(site.waypoint) or {}
            is_sub = site.site_id not in MAIN_SITE_IDS
            sites.append(
                {
                    "site_id": site.site_id,
                    "label": gui.sites.site_label(site.site_id),
                    "waypoint": site.waypoint,
                    "note": wp.get("note", ""),
                    "taught": pose_is_taught(gui.waypoints.get(site.waypoint)),
                    "pinned": bool(wp.get("pinned", False)),
                    "priority": site.priority,
                    "enabled": site.enabled,
                    "candidate_roles": list(site.candidate_roles),
                    # 子观察点归属的主 site_id；主位本身为 null（前端按此分组）
                    "base_site_id": gui.sites.base_site_id(site.site_id) if is_sub else None,
                }
            )
        return {"sites": sites}

    @router.post("/observation-sites/sub")
    async def add_sub_site(req: AddSubSiteRequest):
        # 自动命名并入 waypoints 存量名：防止撞上用户自建点位（撞名会静默复用其 note/坐标）
        try:
            name, note = gui.sites.add_sub_site(req.site_id, occupied_names=gui.waypoints.list_all())
        except KeyError:
            raise HTTPException(status_code=400, detail=f"未知主观察点: {req.site_id}") from None
        gui.waypoints.create(name, note)
        return {"ok": True, "name": name, "note": note}

    @router.delete("/observation-sites/sub/{name}")
    async def remove_sub_site(name: str):
        try:
            gui.sites.remove_sub_site(name)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"补充观察点 {name} 不存在") from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        try:
            gui.waypoints.delete(name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True}

    return router
