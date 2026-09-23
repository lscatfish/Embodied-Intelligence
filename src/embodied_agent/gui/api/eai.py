# SPDX-License-Identifier: Apache-2.0
"""EAI_BOX 配置、部署与主机网络 REST adapter。

部署目标（package）：bridge（音频桥，PC 端推理时盒子跑它）或 speech（盒子端推理包，
完整语音服务 + 模型）。前端部署按钮按当前推理位置选择目标。

部署为后台任务：POST /eai_box/deploy 立即返回，前端轮询 GET /eai_box/deploy-status
获取逐步进度（步骤随部署推进实时追加，不是黑盒等待）。
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.gui.ops import env_file, host_info
from embodied_agent.gui.ops.eai_deploy import SERVICE_NAME as BRIDGE_SERVICE_NAME
from embodied_agent.gui.ops.eai_deploy import EaiBoxDeployer
from embodied_agent.gui.ops.speech import box_env
from embodied_agent.gui.ops.speech.box_deploy import SERVICE_NAME as SPEECH_SERVICE_NAME
from embodied_agent.gui.ops.speech.box_deploy import SpeechBoxDeployer
from embodied_agent.gui.ops.speech.location import (
    package_for_location,
    peer_service_name_for_package,
    service_name_for_package,
)
from embodied_agent.gui.ops.speech.port_check import first_free_port
from embodied_agent.gui.server import GuiServer
from embodied_agent.net.speech_endpoints import SPEECH_HTTP_PORT

Package = Literal["bridge", "speech"]


class EaiBoxRequest(BaseModel):
    ip: str
    user: str
    password: str
    package: Package = "bridge"
    force_models: bool = False


class EaiBoxEnvUpdateRequest(BaseModel):
    data: dict[str, str]


# package ↔ 服务名、location ↔ package 的唯一登记处：gui/ops/speech/location.py（issue #410）


def _systemctl(action: str, service: str) -> str:
    return f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user {action} {service}"


def _service_state_probe() -> str:
    probes = (
        ("__EAI_BRIDGE_ACTIVE__", "is-active", BRIDGE_SERVICE_NAME),
        ("__EAI_BRIDGE_ENABLED__", "is-enabled", BRIDGE_SERVICE_NAME),
        ("__EAI_SPEECH_ACTIVE__", "is-active", SPEECH_SERVICE_NAME),
        ("__EAI_SPEECH_ENABLED__", "is-enabled", SPEECH_SERVICE_NAME),
    )
    return "; ".join(
        f"echo {marker}; {_systemctl(action, service)} 2>/dev/null || true" for marker, action, service in probes
    )


def _parse_service_states(output: str) -> dict[str, dict[str, bool | None]]:
    """解析带标记的 systemd 快照；None 表示远端未返回该字段。"""
    markers = {
        "__EAI_BRIDGE_ACTIVE__": ("bridge", "active", "active"),
        "__EAI_BRIDGE_ENABLED__": ("bridge", "enabled", "enabled"),
        "__EAI_SPEECH_ACTIVE__": ("speech", "active", "active"),
        "__EAI_SPEECH_ENABLED__": ("speech", "enabled", "enabled"),
    }
    states: dict[str, dict[str, bool | None]] = {
        "bridge": {"active": None, "enabled": None},
        "speech": {"active": None, "enabled": None},
    }
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    for index, line in enumerate(lines[:-1]):
        marker = markers.get(line)
        if marker is None:
            continue
        package, field, expected = marker
        states[package][field] = lines[index + 1] == expected
    return states


def _runtime_service_payload(output: str) -> dict:
    states = _parse_service_states(output)
    active = [package for package, state in states.items() if state["active"] is True]
    if len(active) > 1:
        active_package = "conflict"
    elif active:
        active_package = active[0]
    else:
        active_package = None
    return {
        "services": states,
        "active_package": active_package,
        "service_conflict": len(active) > 1,
    }


# 盒子端口扫描命令（#1888）：-H 去表头，-l 仅 LISTEN，-t 仅 TCP（语音 HTTP 端口口径）
_PORT_SCAN_COMMAND = "ss -H -ltn"


def parse_listening_ports(ss_output: str) -> set[int]:
    """解析 `ss -H -ltn` 输出为本地监听端口集合（`host:port` 取端口段）。

    每行第 4 列是本地地址（IPv6 形如 `[::]:9765` / `:::9765`，取最后一个冒号
    之后）；表头与畸形行（列数不足、端口非数字）直接跳过。
    """
    ports: set[int] = set()
    for line in ss_output.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        port_text = fields[3].rpartition(":")[2]
        if port_text.isdigit():
            ports.add(int(port_text))
    return ports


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


async def ssh(ip: str, user: str, password: str, command: str, timeout: float = 10.0) -> tuple[bool, str]:
    """异步执行 SSH 命令，避免阻塞事件循环——生产默认执行器。

    底层实现 _ssh_run 走 paramiko（密码认证，阻塞，线程化调用）；本函数是生产
    组合根（cli.py）装配进 create_eai_router 的默认 callable，测试经构造注入替换
    （issue #789，取代模块级 patch seam）。
    """
    return await asyncio.to_thread(_ssh_run, ip, user, password, command, timeout)


def create_eai_router(gui: GuiServer, *, ssh: Callable[..., Awaitable[tuple[bool, str]]]) -> APIRouter:
    """创建 EAI_BOX 与主机网络路由。

    ssh（远端命令执行 callable，issue #789）：必填构造注入——生产由 cli.py 装配
    默认执行器（api/eai.py::ssh），测试注入 fake 隔离网络。
    """
    router = APIRouter()
    # 单次部署会话状态（同一时刻只允许一个部署任务）
    deploy_state: dict = {"running": False, "deployer": None, "result": None}

    @router.get("/eai_box/env")
    async def eai_box_env():
        return {"ok": True, "data": env_file.BRIDGE_ENV.read()}

    @router.post("/eai_box/env")
    async def eai_box_env_update(req: EaiBoxEnvUpdateRequest):
        try:
            env_file.BRIDGE_ENV.update(req.data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.get("/eai_box/speech_env")
    async def eai_box_speech_env():
        return {"ok": True, "data": box_env.SPEECH_BOX_ENV.read()}

    @router.post("/eai_box/speech_env")
    async def eai_box_speech_env_update(req: EaiBoxEnvUpdateRequest):
        try:
            box_env.SPEECH_BOX_ENV.update(req.data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.get("/host/ips")
    async def host_ips():
        return {"ok": True, "ips": host_info.get_host_ips()}

    @router.post("/eai_box/test")
    async def eai_box_test(req: EaiBoxRequest):
        """测连接；连接成功后扫盒子监听端口附空闲建议（#1888，仅提示不改配置）。

        建议随 msg 展示（前端 EaiBoxPanel 直接透传），suggested_port 结构化携带；
        扫描失败/输出无有效结果不改连接结论（ok 仍 true，msg 注明），显式报告
        不静默当空闲（同 status 端点缺标记的显式异常口径，issue #1067）。
        """
        try:
            ok, out = await ssh(req.ip, req.user, req.password, "echo ok", timeout=8)
        except Exception as exc:
            return {"ok": False, "msg": f"连接失败: {exc}", "suggested_port": None}
        if not (ok and "ok" in out):
            return {"ok": False, "msg": f"连接失败: {out}", "suggested_port": None}
        try:
            scan_ok, ss_out = await ssh(req.ip, req.user, req.password, _PORT_SCAN_COMMAND, timeout=8)
        except Exception as exc:
            return {"ok": True, "msg": f"连接成功；端口扫描失败: {exc}", "suggested_port": None}
        if not scan_ok:
            return {"ok": True, "msg": f"连接成功；端口扫描失败: {ss_out}", "suggested_port": None}
        listening = parse_listening_ports(ss_out)
        if not listening:
            return {"ok": True, "msg": f"连接成功；端口扫描无有效结果: {ss_out}", "suggested_port": None}
        if SPEECH_HTTP_PORT not in listening:
            return {
                "ok": True,
                "msg": f"连接成功；盒子端口 {SPEECH_HTTP_PORT} 空闲，当前配置可直接使用",
                "suggested_port": SPEECH_HTTP_PORT,
            }
        alternative = first_free_port(SPEECH_HTTP_PORT, lambda port: port not in listening)
        if alternative is None:
            return {
                "ok": True,
                "msg": f"连接成功；盒子端口 {SPEECH_HTTP_PORT} 已被监听，近邻端口无空闲",
                "suggested_port": None,
            }
        return {
            "ok": True,
            "msg": (
                f"连接成功；盒子端口 {SPEECH_HTTP_PORT} 已被监听，"
                f"空闲端口 {alternative} 可作备选（仅提示，不会自动修改配置）"
            ),
            "suggested_port": alternative,
        }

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
        # 停用对端并启用目标：运行态和开机态都只允许一个语音服务（issue #237）。
        command = (
            f"{_systemctl('disable --now', peer_service_name_for_package(req.package))} 2>/dev/null || true; "
            f"{_systemctl('enable --now', service_name_for_package(req.package))}; "
            f"{_service_state_probe()}"
        )
        try:
            _, out = await ssh(req.ip, req.user, req.password, command, timeout=20)
            runtime = _runtime_service_payload(out)
            selected_active = runtime["services"][req.package]["active"] is True
            peer_active = runtime["services"]["bridge" if req.package == "speech" else "speech"]["active"] is True
            ok = selected_active and not peer_active
            configured_package = package_for_location(gui.config.speech_inference_location)
            return {
                "ok": ok,
                "msg": "已启动" if ok else f"启动失败: {out}",
                **runtime,
                "inference_location": gui.config.speech_inference_location,
                "routing_matches": ok and configured_package == req.package,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"启动失败: {exc}"}

    @router.post("/eai_box/stop")
    async def eai_box_stop(req: EaiBoxRequest):
        command = f"{_systemctl('disable --now', service_name_for_package(req.package))}; {_service_state_probe()}"
        try:
            _, out = await ssh(req.ip, req.user, req.password, command, timeout=20)
            runtime = _runtime_service_payload(out)
            ok = runtime["services"][req.package]["active"] is False
            return {"ok": ok, "msg": "已停止" if ok else f"停止失败: {out}", **runtime}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"停止失败: {exc}"}

    @router.post("/eai_box/status")
    async def eai_box_status(req: EaiBoxRequest):
        command = _service_state_probe()
        try:
            _, out = await ssh(req.ip, req.user, req.password, command, timeout=10)
            runtime = _runtime_service_payload(out)
            selected_active = runtime["services"][req.package]["active"]
            # 真实探针始终回显标记；标记缺失 = 远端输出异常（被截断/替换），
            # 显式暴露而非静默兜底（issue #1067 已删旧裸 is-active 兼容分支）。
            if selected_active is None:
                return {
                    "ok": False,
                    "msg": "探测输出未返回状态标记，无法确认服务状态",
                    "detail": out,
                    **runtime,
                }
            if runtime["service_conflict"]:
                return {"ok": False, "msg": "bridge 与 speech 服务冲突：两者同时运行", "detail": out, **runtime}
            if selected_active:
                return {"ok": True, "msg": "运行中", "detail": out, **runtime}
            if req.package == "speech":
                return {"ok": False, "msg": "未运行", "detail": out, **runtime}
            speech_running = await asyncio.to_thread(gui.speech_service.is_running)
            if not speech_running:
                return {
                    "ok": False,
                    "waiting_pc_speech": True,
                    "msg": "桥接等待 PC 语音服务（未启动）",
                    "detail": out,
                    **runtime,
                }
            return {"ok": False, "msg": "未运行", "detail": out, **runtime}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"检查失败: {exc}"}

    return router
