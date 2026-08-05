"""EAI_BOX 配置、部署与主机网络 REST adapter。

部署目标（package）：bridge（音频桥，PC 端推理时盒子跑它）或 speech（盒子端推理包，
完整语音服务 + 模型）。前端部署按钮按当前推理位置选择目标。

部署为后台任务：POST /eai_box/deploy 立即返回，前端轮询 GET /eai_box/deploy-status
获取逐步进度（步骤随部署推进实时追加，不是黑盒等待）。
"""

from __future__ import annotations

import asyncio
import threading
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.ops import env_file, host_info, speech_box_env
from embodied_agent.gui.ops.eai_deploy import SERVICE_NAME as BRIDGE_SERVICE_NAME
from embodied_agent.gui.ops.eai_deploy import EaiBoxDeployer
from embodied_agent.gui.ops.speech_box_deploy import SERVICE_NAME as SPEECH_SERVICE_NAME
from embodied_agent.gui.ops.speech_box_deploy import SpeechBoxDeployer
from embodied_agent.gui.server import GuiServer

Package = Literal["bridge", "speech"]


class EaiBoxRequest(BaseModel):
    ip: str
    user: str
    password: str
    package: Package = "bridge"
    force_models: bool = False


class EaiBoxEnvUpdateRequest(BaseModel):
    data: dict[str, str]


def _service_name(package: Package) -> str:
    return SPEECH_SERVICE_NAME if package == "speech" else BRIDGE_SERVICE_NAME


def _peer_service_name(package: Package) -> str:
    """对端互斥语音服务：两服务抢同一麦克风/喇叭，启动前先停对端（issue #237）。"""
    return BRIDGE_SERVICE_NAME if package == "speech" else SPEECH_SERVICE_NAME


def _ssh_run(ip: str, user: str, password: str, command: str, timeout: float = 10.0) -> tuple[bool, str]:
    """通过 paramiko 执行 SSH 命令（密码认证，阻塞，需在线程中调用）。"""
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
    """异步执行 SSH 命令，避免阻塞事件循环。"""
    return await asyncio.to_thread(_ssh_run, ip, user, password, command, timeout)


def create_eai_router(gui: GuiServer) -> APIRouter:
    """创建 EAI_BOX 与主机网络路由。"""
    router = APIRouter()
    # 单次部署会话状态（同一时刻只允许一个部署任务）
    deploy_state: dict = {"running": False, "deployer": None, "result": None}

    @router.get("/eai_box/env")
    async def eai_box_env():
        return {"ok": True, "data": env_file.read_bridge_env()}

    @router.post("/eai_box/env")
    async def eai_box_env_update(req: EaiBoxEnvUpdateRequest):
        try:
            env_file.update_bridge_env(req.data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.get("/eai_box/speech_env")
    async def eai_box_speech_env():
        return {"ok": True, "data": speech_box_env.read_speech_box_env()}

    @router.post("/eai_box/speech_env")
    async def eai_box_speech_env_update(req: EaiBoxEnvUpdateRequest):
        try:
            speech_box_env.update_speech_box_env(req.data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.get("/host/ips")
    async def host_ips():
        return {"ok": True, "ips": host_info.get_host_ips()}

    @router.post("/eai_box/test")
    async def eai_box_test(req: EaiBoxRequest):
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, "echo ok", timeout=8)
            return {"ok": ok and "ok" in out, "msg": "连接成功" if ok else f"连接失败: {out}"}
        except Exception as exc:
            return {"ok": False, "msg": f"连接失败: {exc}"}

    @router.post("/eai_box/deploy")
    async def eai_box_deploy(req: EaiBoxRequest):
        """启动后台部署并立即返回；进度经 GET /eai_box/deploy-status 轮询。

        同时只允许一个部署任务：进行中的任务未结束时返回 409。
        """
        if deploy_state["running"]:
            raise HTTPException(status_code=409, detail="已有部署任务进行中，请等待完成")
        if req.package == "speech":
            deployer = SpeechBoxDeployer(req.ip, req.user, req.password, force_models=req.force_models)
        else:
            deployer = EaiBoxDeployer(req.ip, req.user, req.password)
        deploy_state["running"] = True
        deploy_state["deployer"] = deployer
        deploy_state["result"] = None

        def _run() -> None:
            # deploy 全程阻塞（paramiko/轮询健康检查），放 daemon 线程跑，
            # 与事件循环解耦；并发由 deploy_state 的 409 守卫挡在入口
            try:
                deploy_state["result"] = deployer.deploy()
            except Exception as exc:  # noqa: BLE001
                deploy_state["result"] = {"ok": False, "msg": f"部署失败: {exc}", "steps": deployer.steps}
            finally:
                deploy_state["running"] = False

        threading.Thread(target=_run, daemon=True).start()
        return {"ok": True, "started": True, "msg": "部署已开始，轮询 /eai_box/deploy-status 获取进度"}

    @router.get("/eai_box/deploy-status")
    async def eai_box_deploy_status():
        """部署进度：steps 随部署推进实时追加；running=False 时 result 为最终结果。"""
        deployer = deploy_state["deployer"]
        return {
            "ok": True,
            "running": deploy_state["running"],
            "steps": deployer.steps if deployer is not None else [],
            "result": deploy_state["result"],
        }

    @router.post("/eai_box/start")
    async def eai_box_start(req: EaiBoxRequest):
        # 先停对端语音服务（互斥，issue #237）；对端未安装/未运行不阻塞启动
        command = (
            f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user stop {_peer_service_name(req.package)} 2>/dev/null; "
            f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user start {_service_name(req.package)} && echo started"
        )
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, command, timeout=20)
            return {"ok": ok, "msg": "已启动" if ok else f"启动失败: {out}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"启动失败: {exc}"}

    @router.post("/eai_box/stop")
    async def eai_box_stop(req: EaiBoxRequest):
        command = (
            f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user stop {_service_name(req.package)} && echo stopped"
        )
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, command, timeout=20)
            return {"ok": ok, "msg": "已停止" if ok else f"停止失败: {out}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"停止失败: {exc}"}

    @router.post("/eai_box/status")
    async def eai_box_status(req: EaiBoxRequest):
        command = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user is-active {_service_name(req.package)}"
        try:
            _, out = await _ssh(req.ip, req.user, req.password, command, timeout=10)
            if out.strip() == "active":
                return {"ok": True, "msg": "运行中", "detail": out}
            if req.package == "speech":
                return {"ok": False, "msg": f"未运行({out.strip()})", "detail": out}
            speech_running = await asyncio.to_thread(gui.speech_service.is_running)
            if not speech_running:
                return {
                    "ok": False,
                    "waiting_pc_speech": True,
                    "msg": f"桥接等待 PC 语音服务（未启动），systemd: {out.strip()}",
                    "detail": out,
                }
            return {"ok": False, "msg": f"未运行({out.strip()})", "detail": out}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"检查失败: {exc}"}

    return router
