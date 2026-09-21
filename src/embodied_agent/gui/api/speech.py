# SPDX-License-Identifier: Apache-2.0
"""PC 语音服务与推理位置 REST adapter。

除既有的本地语音服务生命周期外，新增「推理位置」（PC 端推理 / 盒子端推理）：
- GET/POST /speech/inference-location：读写并执行切换；
- /speech/status：盒子端推理时返回盒子语音服务健康状态（GUI 后端代查）。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.config_committer import ConfigApplyError, ConfigPatchError, ConfigPersistError
from embodied_agent.gui.ops.speech import box_env, env
from embodied_agent.gui.ops.speech.location import InferenceLocationSwitcher, LocalSpeechStartError
from embodied_agent.gui.ops.speech.port_check import SpeechPortChecker
from embodied_agent.gui.server import GuiServer
from embodied_agent.net.speech_endpoints import DEFAULT_SPEECH_ENDPOINTS
from embodied_agent.speech.client.health_probe import WORDING_BOX_SERVICE, SpeechHealth, probe_speech_health


class SpeechEnvUpdateRequest(BaseModel):
    wakeup_engine: str


class InferenceLocationRequest(BaseModel):
    location: Literal["pc", "box"]
    box_ip: str = ""


async def box_health(url: str) -> SpeechHealth:
    """探测盒子语音服务 /health（3s 超时；async，不阻塞事件循环）——生产默认探针。

    判定逻辑唯一实现在 speech/health_probe.py（issue #410）；本函数是生产组合根
    （cli.py）装配进 create_speech_router 的默认 callable，测试经构造注入替换
    （issue #789，取代模块级 patch seam）。
    """
    return await probe_speech_health(url, timeout=3.0, wording=WORDING_BOX_SERVICE)


def create_speech_router(gui: GuiServer, *, box_health: Callable[[str], Awaitable[SpeechHealth]]) -> APIRouter:
    """创建语音服务生命周期、环境配置与推理位置路由。

    box_health（盒子 /health 探测 callable，issue #789）：必填构造注入——生产由
    cli.py 装配默认探针（api/speech.py::box_health），测试注入 fake 隔离网络。
    """
    router = APIRouter()

    @router.get("/speech/status")
    async def speech_status():
        config = gui.config
        if config.speech_inference_location == "box":
            if not config.speech_box_ip:
                return {
                    "ok": True,
                    "running": False,
                    "reachable": False,
                    "ready": False,
                    "url": "",
                    "location": "box",
                    "msg": "盒子 IP 未配置，请先切换盒子端推理时填写",
                }
            url = DEFAULT_SPEECH_ENDPOINTS.box_url(config.speech_box_ip)
            health = await box_health(url)
            return {
                "ok": True,
                "running": health.ready,
                # 契约字段 reachable 沿用旧码 ok 口径（仅 200 为 True），与
                # SpeechHealth.reachable（拿到任意状态码响应即 True）刻意不同
                "reachable": health.status_code == 200,
                "ready": health.ready,
                "url": url,
                "location": "box",
                "msg": health.msg,
            }
        status = await asyncio.to_thread(gui.speech_service.status)
        status["location"] = "pc"
        return status

    @router.post("/speech/start")
    async def speech_start():
        return await asyncio.to_thread(gui.speech_service.start)

    @router.post("/speech/stop")
    async def speech_stop():
        return await asyncio.to_thread(gui.speech_service.stop)

    @router.get("/speech/port-check")
    async def speech_port_check():
        """本地语音 HTTP 端口占用诊断：是否被占、占用者 PID 与进程名。"""
        checker = SpeechPortChecker(gui.speech_service)
        # check 内部跑 netstat/tasklist 子进程，阻塞 I/O 必须移出事件循环
        return await asyncio.to_thread(checker.check)

    @router.get("/speech/inference-location")
    async def inference_location_get():
        config = gui.config
        return {
            "ok": True,
            "location": config.speech_inference_location,
            "box_ip": config.speech_box_ip,
            "speech_url": config.speech_url,
        }

    @router.post("/speech/inference-location")
    async def inference_location_update(req: InferenceLocationRequest):
        """切换推理位置（issue #309/#410）：事务编排在 InferenceLocationSwitcher，此处只做参数校验与错误码翻译。

        - 切 PC 端：先启动本地语音服务，起不来则配置不动（仍指向盒子）；
        - 切盒子端：先探测盒子 /health，未就绪拒绝；提交后再停本地服务
          （停失败无害，本地服务闲置而已）。
        """
        box_ip = req.box_ip.strip()
        if req.location == "box" and not box_ip:
            raise HTTPException(status_code=400, detail="盒子端推理需要盒子 IP")
        # probe 传构造注入的 box_health callable（issue #789，取代模块级 patch seam）
        switcher = InferenceLocationSwitcher(
            gui.config,
            commit=gui.commit_config,
            local_service=gui.speech_service,
            probe=box_health,
        )
        try:
            result = await switcher.switch(req.location, box_ip)
        except LocalSpeechStartError as exc:
            raise HTTPException(status_code=500, detail=f"本地语音服务启动失败，配置未变更: {exc}") from exc
        except ConfigPatchError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ConfigApplyError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ConfigPersistError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        if not result.ok:
            return {"ok": False, "code": result.code, "msg": result.msg}
        return {
            "ok": True,
            "location": result.location,
            "box_ip": result.box_ip,
            "speech_url": result.speech_url,
            "msg": result.msg,
        }

    @router.get("/speech/env")
    async def speech_env_get():
        return {
            "ok": True,
            "wakeup_engine": env.read_wakeup_engine(),
            "readiness": env.engine_readiness(),
        }

    @router.post("/speech/env")
    async def speech_env_update(req: SpeechEnvUpdateRequest):
        """切换唤醒引擎：同时写 PC 根 .env 与 speech_dist/.env（盒子端推理包配置）。

        两端配置同源，切引擎后无需手工改盒子配置；PC 端推理重启本地语音服务生效，
        盒子端推理重新部署（模型增量同步会跳过未变化文件）或重启盒子语音服务后生效。
        """
        try:
            env.update_wakeup_engine(req.wakeup_engine)
            box_env.SPEECH_BOX_ENV.update({env.WAKEUP_ENGINE_KEY: req.wakeup_engine})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "ok": True,
            "box_env_synced": True,
            "msg": "已同步 PC 与盒子端推理包配置；盒子端推理需重新部署或重启盒子语音服务后生效",
        }

    return router
