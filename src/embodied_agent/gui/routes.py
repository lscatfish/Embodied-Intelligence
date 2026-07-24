"""REST API 路由。"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from embodied_agent.config import AppConfig
from embodied_agent.gui import log_reader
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

    # ─── 日志查看（历史读取 + 翻页） ───

    @router.get("/logs/files")
    async def list_logs(source: str | None = None):
        if source is not None and source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        return {"files": log_reader.list_log_files(config.log_dir, source)}

    @router.get("/logs/read")
    async def read_logs(source: str, file: str | None = None, tail: int = 500):
        if source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        return {"entries": log_reader.read_tail(config.log_dir, source, file, min(tail, 1000))}

    @router.get("/logs/read_before")
    async def read_logs_before(source: str, file: str, before_time: str, limit: int = 500):
        if source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        return {"entries": log_reader.read_before(config.log_dir, source, file, before_time, min(limit, 1000))}

    # ─── EAI_BOX SSH 部署（paramiko 密码认证） ───

    def _ssh_run(ip: str, user: str, password: str, command: str, timeout: float = 10.0) -> tuple[bool, str]:
        """通过 paramiko 执行 SSH 命令（密码认证，阻塞，需在线程中调用）。返回 (成功, 输出)。"""
        import paramiko

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                ip,
                username=user,
                password=password,
                timeout=timeout,
                allow_agent=False,
                look_for_keys=False,
            )
            _, stdout, stderr = client.exec_command(command, timeout=timeout)
            out = stdout.read().decode("utf-8", errors="replace")
            err = stderr.read().decode("utf-8", errors="replace")
            status = stdout.channel.recv_exit_status()
            return status == 0, (out + err).strip()
        finally:
            client.close()

    async def _ssh(ip: str, user: str, password: str, command: str, timeout: float = 10.0) -> tuple[bool, str]:
        """_ssh_run 的异步包装（在线程池中执行，避免阻塞事件循环）。"""
        import asyncio

        return await asyncio.to_thread(_ssh_run, ip, user, password, command, timeout)

    @router.post("/eai_box/test")
    async def eai_box_test(req: EaiBoxRequest):
        """测试 SSH 连接（密码认证）。"""
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, "echo ok", timeout=8)
            return {"ok": ok and "ok" in out, "msg": "连接成功" if ok else f"连接失败: {out}"}
        except Exception as exc:
            return {"ok": False, "msg": f"连接失败: {exc}"}

    @router.post("/eai_box/deploy")
    async def eai_box_deploy(req: EaiBoxRequest):
        """确认 EAI_BOX 上 bridge_dist 就绪（eai_bridge.py + venv 存在）。"""
        remote_dir = f"/home/{req.user}/MyProj/bridge_dist"
        cmd = f"test -f {remote_dir}/eai_bridge.py && test -d {remote_dir}/venv && echo ready"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=15)
            if ok and "ready" in out:
                return {"ok": True, "msg": f"桥接已就绪：{remote_dir}"}
            return {"ok": False, "msg": f"bridge_dist 不完整（缺 eai_bridge.py 或 venv），需先部署。{out}"}
        except Exception as exc:
            return {"ok": False, "msg": f"检查失败: {exc}"}

    @router.post("/eai_box/start")
    async def eai_box_start(req: EaiBoxRequest):
        """远程启动 EAI_BOX 音频桥接（eai_bridge.py，后台运行）。"""
        remote_dir = f"/home/{req.user}/MyProj/bridge_dist"
        remote_cmd = (
            f"cd {remote_dir} && source venv/bin/activate && "
            "nohup python eai_bridge.py > logs/eai_bridge.log 2>&1 & "
            "echo $! > eai_bridge.pid && echo started"
        )
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, remote_cmd, timeout=15)
            if ok and "started" in out:
                return {"ok": True, "msg": "音频桥接已启动，稍后点'检查状态'确认"}
            return {"ok": False, "msg": f"启动失败: {out}"}
        except Exception as exc:
            return {"ok": False, "msg": f"启动失败: {exc}"}

    @router.post("/eai_box/stop")
    async def eai_box_stop(req: EaiBoxRequest):
        """远程停止 EAI_BOX 音频桥接。"""
        remote_dir = f"/home/{req.user}/MyProj/bridge_dist"
        cmd = f"bash {remote_dir}/stop.sh 2>&1 || pkill -f 'python eai_bridge.py' 2>/dev/null; echo stopped"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=15)
            return {"ok": True, "msg": f"停止命令已发送。{out}"}
        except Exception as exc:
            return {"ok": False, "msg": f"停止失败: {exc}"}

    @router.post("/eai_box/status")
    async def eai_box_status(req: EaiBoxRequest):
        """检查 EAI_BOX 音频桥接进程是否在运行（通过 SSH pgrep）。"""
        cmd = "pgrep -f 'python eai_bridge.py' > /dev/null && echo running || echo stopped"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=10)
            running = "running" in out
            return {"ok": running, "msg": "桥接运行中" if running else "桥接未运行", "detail": out}
        except Exception as exc:
            return {"ok": False, "msg": f"检查失败: {exc}"}

    return router
