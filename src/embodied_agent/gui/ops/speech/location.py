# SPDX-License-Identifier: Apache-2.0
"""推理位置切换事务服务对象（issue #410）。

把「PC 端推理 ↔ 盒子端推理」切换从 REST 路由闭包收编为可脱离 HTTP 单测的
服务对象：探测 → 拼 patch → commit_config → 启停本地服务 → 结构化结果；
`gui/api/speech.py::inference_location_update` 只做参数校验与错误码翻译。

本模块同时是语音域三张映射表的唯一登记处：
- location ↔ URL：`net/speech_endpoints.py::SpeechEndpoints.url_for_location`；
- location ↔ 部署包：`LOCATION_PACKAGES` / `package_for_location`；
- 部署包 ↔ 盒子 systemd 服务名：`PACKAGE_SERVICE_NAMES`
  （服务名叶子常量仍归两个部署器模块，此处收编映射关系）。

切换顺序语义（正确性设计，tests/embodied_agent/gui/test_inference_location.py 锁定）：
- 切盒子端：先 commit 后 stop 本地服务（停失败无害，本地服务闲置而已）；
- 切 PC 端：先 start 本地服务后 commit（起不来则配置不动，仍指向盒子）；
  commit 失败则回滚停止已起服务，不留「配置指向盒子 + 本地服务已起」的半事务残留（issue #1071）。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from embodied_agent.gui.ops.eai_deploy import SERVICE_NAME as BRIDGE_SERVICE_NAME
from embodied_agent.gui.ops.speech.box_deploy import SERVICE_NAME as SPEECH_SERVICE_NAME
from embodied_agent.net.speech_endpoints import DEFAULT_SPEECH_ENDPOINTS, SpeechEndpoints
from embodied_agent.speech.client.health_probe import SpeechHealth

if TYPE_CHECKING:
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.ops.speech.service import LocalSpeechServiceManager

_log = logging.getLogger(__name__)

Package = Literal["bridge", "speech"]
InferenceLocation = Literal["pc", "box"]

# location ↔ 部署包：PC 端推理时盒子跑音频桥，盒子端推理时盒子跑完整语音服务
LOCATION_PACKAGES: dict[str, Package] = {"pc": "bridge", "box": "speech"}
# 部署包 ↔ 盒子 systemd 服务名（唯一映射表；叶子常量归部署器模块）
PACKAGE_SERVICE_NAMES: dict[Package, str] = {"bridge": BRIDGE_SERVICE_NAME, "speech": SPEECH_SERVICE_NAME}
# 对端互斥包：两语音服务抢同一麦克风/喇叭，启动前先停对端（issue #237）
PEER_PACKAGES: dict[Package, Package] = {"bridge": "speech", "speech": "bridge"}


def package_for_location(location: str) -> Package:
    """推理位置 → 盒子应跑的部署包；未知位置按 PC 端推理（bridge）处理。"""
    return LOCATION_PACKAGES.get(location, "bridge")


def service_name_for_package(package: Package) -> str:
    return PACKAGE_SERVICE_NAMES[package]


def peer_service_name_for_package(package: Package) -> str:
    return PACKAGE_SERVICE_NAMES[PEER_PACKAGES[package]]


@dataclass(frozen=True)
class LocationSwitchResult:
    """一次切换的结构化结果；ok=False 时带稳定 code（当前仅 BOX_NOT_READY）。"""

    ok: bool
    msg: str
    location: str = ""
    box_ip: str = ""
    speech_url: str = ""
    code: str | None = None


class LocalSpeechStartError(RuntimeError):
    """切 PC 端推理时本地语音服务启动失败：配置未变更（仍指向盒子）。路由转 500。"""


# 探测 / 提交 / 本地服务生命周期均以 callable 注入：切换事务脱离 HTTP 可单测
BoxProbe = Callable[[str], Awaitable[SpeechHealth]]
ConfigCommit = Callable[[Mapping[str, Any]], Awaitable[object]]


class InferenceLocationSwitcher:
    """编排一次推理位置切换事务（顺序语义见模块 docstring）。

    配置事务异常（ConfigPatchError/ConfigApplyError/ConfigPersistError）原样上浮，
    由 REST adapter 翻译为 HTTP 错误码。
    """

    def __init__(
        self,
        config: AppConfig,
        *,
        commit: ConfigCommit,
        local_service: LocalSpeechServiceManager,
        probe: BoxProbe,
        endpoints: SpeechEndpoints = DEFAULT_SPEECH_ENDPOINTS,
    ) -> None:
        self._config = config
        self._commit = commit
        self._local_service = local_service
        self._probe = probe
        self._endpoints = endpoints

    async def switch(self, location: InferenceLocation, box_ip: str) -> LocationSwitchResult:
        """执行切换。box_ip 由调用方（路由）完成去空白与非空校验。"""
        if location == "box":
            return await self._switch_to_box(box_ip)
        return await self._switch_to_pc()

    async def _switch_to_box(self, box_ip: str) -> LocationSwitchResult:
        target_url = self._endpoints.url_for_location("box", box_ip)
        health = await self._probe(target_url)
        if not health.ready:
            return LocationSwitchResult(
                ok=False,
                code="BOX_NOT_READY",
                msg=f"盒子语音服务未就绪（{health.msg}），请先在前端部署盒子端推理包",
            )
        # 先 commit 后 stop：配置先指向盒子；停失败无害，本地服务闲置而已
        await self._commit(self._patch("box", box_ip, target_url))
        stopped = await asyncio.to_thread(self._local_service.stop)
        suffix = "" if stopped.get("ok") else f"；本地服务停止失败（{stopped.get('msg')}），可手动停止"
        return LocationSwitchResult(
            ok=True,
            location="box",
            box_ip=box_ip,
            speech_url=target_url,
            msg=f"已切换为盒子端推理{suffix}",
        )

    async def _switch_to_pc(self) -> LocationSwitchResult:
        # 先 start 后 commit：起不来则配置不动（仍指向盒子）
        started = await asyncio.to_thread(self._local_service.start)
        if not started.get("ok"):
            raise LocalSpeechStartError(started.get("msg"))
        box_ip = self._config.speech_box_ip
        target_url = self._endpoints.url_for_location("pc")
        try:
            await self._commit(self._patch("pc", box_ip, target_url))
        except Exception:
            # commit 失败 → 切换未成立，配置仍指向盒子：回滚停止已 start 的本地服务，
            # 回到切换前状态（issue #1071）。stop 失败不吞原始异常，仅记日志提示手动停止。
            stopped = await asyncio.to_thread(self._local_service.stop)
            if not stopped.get("ok"):
                _log.warning("commit 失败后回滚停止本地语音服务失败（%s），请手动停止", stopped.get("msg"))
            raise
        return LocationSwitchResult(
            ok=True,
            location="pc",
            box_ip=box_ip,
            speech_url=target_url,
            msg="已切换为PC 端推理",
        )

    @staticmethod
    def _patch(location: str, box_ip: str, speech_url: str) -> dict:
        return {
            "speech_inference_location": location,
            "speech_box_ip": box_ip,
            "speech_url": speech_url,
        }
