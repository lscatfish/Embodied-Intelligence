"""REST API 路由。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from embodied_agent.config import AppConfig
from embodied_agent.gui import env_file, host_info, log_reader
from embodied_agent.gui.eai_deploy import SERVICE_NAME, EaiBoxDeployer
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


class EaiBoxEnvUpdateRequest(BaseModel):
    data: dict[str, str]


def _spawn_background(coro) -> None:
    """后台任务 + 异常回收（避免 "exception was never retrieved"）。"""
    task = asyncio.create_task(coro)
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)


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
        pose = await gui._orchestrator.ctx.robot.get_pose()
        gui.waypoints.set(req.name, pose, req.note)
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
        await gui._orchestrator.ctx.robot.move_to(pose)
        return {"ok": True}

    @router.delete("/waypoints/{name}")
    async def delete_waypoint(name: str):
        gui.waypoints.delete(name)
        return {"ok": True}

    @router.post("/text_command")
    async def text_command(req: TextCommandRequest):
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        # 后台执行：意图判断 + 任务启动可能耗时较长，HTTP 立即返回
        _spawn_background(gui._orchestrator.handle_text_command(req.text))
        return {"ok": True}

    @router.post("/task/abort")
    async def abort_task():
        if gui._orchestrator:
            # 后台执行：停止流程含机器人复位与播报
            _spawn_background(gui._orchestrator.handle_stop())
        return {"ok": True}

    @router.post("/precheck")
    async def precheck():
        results = await gui._run_precheck()
        return {"items": results}

    @router.get("/speech/status")
    async def speech_status():
        return gui.speech_service.status()

    @router.post("/speech/start")
    async def speech_start():
        return gui.speech_service.start()

    @router.post("/speech/stop")
    async def speech_stop():
        return gui.speech_service.stop()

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

    # ─── EAI_BOX 配置（PC 侧 .env 编辑器） ───

    @router.get("/eai_box/env")
    async def eai_box_env():
        """读取 bridge_dist/.env 当前内容。"""
        return {"ok": True, "data": env_file.read_bridge_env()}

    @router.post("/eai_box/env")
    async def eai_box_env_update(req: EaiBoxEnvUpdateRequest):
        """保存 bridge_dist/.env。"""
        try:
            env_file.update_bridge_env(req.data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.get("/host/ips")
    async def host_ips():
        """返回本机候选 IP 列表，已按「优先有线/交换机」规则排序。"""
        return {"ok": True, "ips": host_info.get_host_ips()}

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
        """一键部署：传输 bridge_dist + setup.sh + systemd 服务 + 启动（systemd 常驻）。"""
        deployer = EaiBoxDeployer(req.ip, req.user, req.password)
        try:
            return await asyncio.to_thread(deployer.deploy)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"部署失败: {exc}", "steps": []}

    @router.post("/eai_box/start")
    async def eai_box_start(req: EaiBoxRequest):
        """启动 systemd 服务。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user start {SERVICE_NAME} && echo started"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=20)
            return {"ok": ok, "msg": "已启动" if ok else f"启动失败: {out}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"启动失败: {exc}"}

    @router.post("/eai_box/stop")
    async def eai_box_stop(req: EaiBoxRequest):
        """停止 systemd 服务。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user stop {SERVICE_NAME} && echo stopped"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=20)
            return {"ok": ok, "msg": "已停止" if ok else f"停止失败: {out}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"停止失败: {exc}"}

    @router.post("/eai_box/status")
    async def eai_box_status(req: EaiBoxRequest):
        """检查 systemd 服务状态。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user is-active {SERVICE_NAME}"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=10)
            running = out.strip() == "active"
            return {"ok": running, "msg": "运行中" if running else f"未运行({out.strip()})", "detail": out}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"检查失败: {exc}"}

    return router
