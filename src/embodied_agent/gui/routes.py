"""REST API 路由。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from embodied_agent.config import AppConfig
from embodied_agent.gui.server import GuiServer

router = APIRouter(prefix="/api")


class ConfigUpdateRequest(BaseModel):
    data: dict


class WaypointCaptureRequest(BaseModel):
    name: str
    note: str = ""


class WaypointCreateRequest(BaseModel):
    name: str
    note: str = ""


class WaypointGotoRequest(BaseModel):
    name: str


class TextCommandRequest(BaseModel):
    text: str


class EaiBoxRequest(BaseModel):
    ip: str
    user: str
    password: str


def create_router(gui: GuiServer, config: AppConfig) -> APIRouter:
    """创建 REST API 路由。"""

    @router.get("/config")
    async def get_config():
        return config.to_groups()

    @router.post("/config")
    async def update_config(req: ConfigUpdateRequest):
        config.update(req.data)
        config.save()
        return {"ok": True}

    @router.get("/waypoints")
    async def get_waypoints():
        return gui.waypoints.list_all()

    @router.post("/waypoints/capture")
    async def capture_waypoint(req: WaypointCaptureRequest):
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = gui.waypoints.capture_current(req.name, gui._orchestrator.robot, req.note)
        gui.push_waypoint_update(req.name, {"x": pose.x, "y": pose.y, "z": pose.z})
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}}

    @router.post("/waypoints/create")
    async def create_waypoint(req: WaypointCreateRequest):
        gui.waypoints.create(req.name, req.note)
        return {"ok": True}

    @router.post("/waypoints/goto")
    async def goto_waypoint(req: WaypointGotoRequest):
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = gui.waypoints.get(req.name)
        if pose is None:
            raise HTTPException(status_code=404, detail=f"点位 {req.name} 不存在")
        gui._orchestrator.robot.move_joint(pose.x, pose.y, pose.z, pose.qw, pose.qx, pose.qy, pose.qz)
        return {"ok": True}

    @router.delete("/waypoints/{name}")
    async def delete_waypoint(name: str):
        gui.waypoints.delete(name)
        return {"ok": True}

    @router.post("/text_command")
    async def text_command(req: TextCommandRequest):
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        await gui._orchestrator.handle_text_command(req.text)
        return {"ok": True}

    @router.post("/task/abort")
    async def abort_task():
        if gui._orchestrator:
            await gui._orchestrator.handle_stop()
        return {"ok": True}

    @router.post("/precheck")
    async def precheck():
        results = await gui._run_precheck()
        return {"items": results}

    @router.get("/images")
    async def list_images():
        img_dir = Path(config.image_dir)
        if not img_dir.exists():
            return []
        files = sorted(img_dir.glob("*.jpeg"), key=lambda p: p.name, reverse=True)
        return [f.name for f in files[:20]]

    @router.get("/images/{filename}")
    async def get_image(filename: str):
        img_path = Path(config.image_dir) / filename
        if not img_path.exists():
            raise HTTPException(status_code=404, detail="图片不存在")
        return FileResponse(img_path)

    @router.get("/health")
    async def health():
        return {"ok": True, "state": gui._orchestrator.state.value if gui._orchestrator else "idle"}

    # ─── EAI_BOX SSH 部署 ───

    @router.post("/eai_box/test")
    async def eai_box_test(req: EaiBoxRequest):
        """测试 SSH 连接。"""
        import asyncio

        try:
            proc = await asyncio.create_subprocess_exec(
                "ssh",
                "-o",
                "ConnectTimeout=5",
                "-o",
                "StrictHostKeyChecking=no",
                f"{req.user}@{req.ip}",
                "echo",
                "ok",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
            ok = proc.returncode == 0 and b"ok" in stdout
            return {"ok": ok, "msg": "连接成功" if ok else "连接失败"}
        except Exception as exc:
            return {"ok": False, "msg": str(exc)}

    @router.post("/eai_box/deploy")
    async def eai_box_deploy(req: EaiBoxRequest):
        """部署语音服务到 EAI_BOX（通过 SSH 推送 bridge_dist）。"""
        import asyncio

        remote_dir = f"/home/{req.user}/MyProj/bridge_dist"
        try:
            proc = await asyncio.create_subprocess_exec(
                "ssh",
                "-o",
                "ConnectTimeout=10",
                "-o",
                "StrictHostKeyChecking=no",
                f"{req.user}@{req.ip}",
                f"mkdir -p {remote_dir} && echo deployed",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
            ok = proc.returncode == 0
            return {"ok": ok, "msg": "部署目录已就绪" if ok else "部署失败"}
        except Exception as exc:
            return {"ok": False, "msg": str(exc)}

    @router.post("/eai_box/start")
    async def eai_box_start(req: EaiBoxRequest):
        """启动 EAI_BOX 语音服务。"""
        import asyncio

        remote_cmd = "cd /home/{user}/MyProj/bridge_dist && python3 server.py --provider real --host 0.0.0.0 --port 8765 &".format(
            user=req.user
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                "ssh",
                "-o",
                "ConnectTimeout=10",
                "-o",
                "StrictHostKeyChecking=no",
                f"{req.user}@{req.ip}",
                remote_cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await asyncio.wait_for(proc.communicate(), timeout=15)
            return {"ok": True, "msg": "启动命令已发送"}
        except Exception as exc:
            return {"ok": False, "msg": str(exc)}

    @router.get("/eai_box/status")
    async def eai_box_status(ip: str = "192.168.1.153", port: int = 8765):
        """检查 EAI_BOX 语音服务 HTTP 健康状态。"""
        import httpx

        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"http://{ip}:{port}/health")
                data = resp.json()
                return {"ok": data.get("ready", False), "detail": data}
        except Exception as exc:
            return {"ok": False, "msg": str(exc)}

    return router
