"""PC 语音服务与推理位置 REST adapter。

除既有的本地语音服务生命周期外，新增「推理位置」（PC 端推理 / 盒子端推理）：
- GET/POST /speech/inference-location：读写并执行切换；
- /speech/status：盒子端推理时返回盒子语音服务健康状态（GUI 后端代查）。
"""

from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from embodied_agent.config_committer import ConfigApplyError, ConfigPatchError, ConfigPersistError
from embodied_agent.gui.ops import speech_box_env, speech_env
from embodied_agent.gui.server import GuiServer
from embodied_agent.net.http import new_async_client

PC_SPEECH_URL = "http://127.0.0.1:8765"
BOX_SPEECH_PORT = 8765


class SpeechEnvUpdateRequest(BaseModel):
    wakeup_engine: str


class InferenceLocationRequest(BaseModel):
    location: Literal["pc", "box"]
    box_ip: str = ""


def _box_service_url(box_ip: str) -> str:
    return f"http://{box_ip}:{BOX_SPEECH_PORT}"


async def _box_health(url: str) -> dict:
    """探测盒子语音服务 /health（async，不阻塞事件循环）。"""
    try:
        # 共享 SSLContext 工厂：每次新建 client 不再重复初始化证书（issue #355）
        async with new_async_client(timeout=3.0) as client:
            resp = await client.get(f"{url}/health")
        if resp.status_code != 200:
            return {"ok": False, "ready": False, "msg": f"HTTP {resp.status_code}"}
        data = resp.json()
        ready = bool(data.get("ready"))
        return {"ok": True, "ready": ready, "msg": "已就绪" if ready else "服务未就绪（模型检查失败）"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "ready": False, "msg": f"盒子语音服务不可达: {exc}"}


def create_speech_router(gui: GuiServer) -> APIRouter:
    """创建语音服务生命周期、环境配置与推理位置路由。"""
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
            url = _box_service_url(config.speech_box_ip)
            health = await _box_health(url)
            return {
                "ok": True,
                "running": health["ready"],
                "reachable": health["ok"],
                "ready": health["ready"],
                "url": url,
                "location": "box",
                "msg": health["msg"],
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
        """切换推理位置：先确保目标服务可用，再提交配置事务（issue #309）。

        - 切 PC 端：先启动本地语音服务，起不来则配置不动（仍指向盒子）；
        - 切盒子端：先探测盒子 /health，未就绪拒绝；提交后再停本地服务
          （停失败无害，本地服务闲置而已）。
        """
        config = gui.config
        if req.location == "box":
            box_ip = req.box_ip.strip()
            if not box_ip:
                raise HTTPException(status_code=400, detail="盒子端推理需要盒子 IP")
            health = await _box_health(_box_service_url(box_ip))
            if not health["ready"]:
                return {
                    "ok": False,
                    "code": "BOX_NOT_READY",
                    "msg": f"盒子语音服务未就绪（{health['msg']}），请先在前端部署盒子端推理包",
                }
            new_url = _box_service_url(box_ip)
        else:
            new_url = PC_SPEECH_URL
            box_ip = config.speech_box_ip

        patch = {
            "speech_inference_location": req.location,
            "speech_box_ip": box_ip,
            "speech_url": new_url,
        }
        try:
            if req.location == "box":
                await gui.commit_config(patch)
                stopped = await asyncio.to_thread(gui.speech_service.stop)
                if not stopped.get("ok"):
                    result_msg = f"；本地服务停止失败（{stopped.get('msg')}），可手动停止"
                else:
                    result_msg = ""
            else:
                started = await asyncio.to_thread(gui.speech_service.start)
                if not started.get("ok"):
                    raise HTTPException(
                        status_code=500, detail=f"本地语音服务启动失败，配置未变更: {started.get('msg')}"
                    )
                await gui.commit_config(patch)
                result_msg = ""
        except ConfigPatchError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ConfigApplyError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except ConfigPersistError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

        label = "盒子端推理" if req.location == "box" else "PC 端推理"
        return {
            "ok": True,
            "location": req.location,
            "box_ip": box_ip,
            "speech_url": new_url,
            "msg": f"已切换为{label}{result_msg}",
        }

    @router.get("/speech/env")
    async def speech_env_get():
        return {
            "ok": True,
            "wakeup_engine": speech_env.read_wakeup_engine(),
            "readiness": speech_env.engine_readiness(),
        }

    @router.post("/speech/env")
    async def speech_env_update(req: SpeechEnvUpdateRequest):
        """切换唤醒引擎：同时写 PC 根 .env 与 speech_dist/.env（盒子端推理包配置）。

        两端配置同源，切引擎后无需手工改盒子配置；PC 端推理重启本地语音服务生效，
        盒子端推理重新部署（模型增量同步会跳过未变化文件）或重启盒子语音服务后生效。
        """
        try:
            speech_env.update_wakeup_engine(req.wakeup_engine)
            speech_box_env.update_speech_box_env({speech_env.WAKEUP_ENGINE_KEY: req.wakeup_engine})
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "ok": True,
            "box_env_synced": True,
            "msg": "已同步 PC 与盒子端推理包配置；盒子端推理需重新部署或重启盒子语音服务后生效",
        }

    return router
