# SPDX-License-Identifier: Apache-2.0
"""双端点延迟对冲客户端：主端点先发，无应答过 hedge 时限（或快败）补发备端点，先成功者胜。

组成式包装两个 AIClient，对外公开面与 AIClient 一致（业务层经 AIProtocol 无感替换）：

- 常态（主端点 hedge 时限内返回）只有主端点在跑，行为与单端点完全一致；
- 主端点超时未应答或快败 → 补发备端点，双路并跑，任一先成功即胜出，落选在途
  请求取消（httpx 未读完即弃连，不复用半截连接；重发必然是全新请求，无"串
  上一次结果"效应）；
- ``model_name`` 跟随实际获胜端点（证据留痕真实来源）；
- ``apply_config`` 热更新只改主端点连接参数；备端点身份（地址/模型/key）部署级
  冻结，标量（token 数/温度/超时）随主端点同步。

实测背书（2026-09-27，data/diag_aliyun_qwen*.py，不入库）：qwen3.8-flash 四图
装配 10/10、场景 4/4；7s 对冲常态不触发（DeepSeek 2~3s）；被取消方立即重发
返回全新完整答案；千问接受 DeepSeek 风格 thinking.disabled 参数，两端共用同一
AIClient 参数形态即可。
"""

from __future__ import annotations

import asyncio

from embodied_agent.ai.client import AIClient


class HedgedAIClient:
    """双端点延迟对冲客户端（组成两个 AIClient，公开面与 AIClient 一致）。"""

    def __init__(self, primary: AIClient, secondary: AIClient, *, hedge_delay_s: float = 7.0, logger=None):
        self._primary = primary
        self._secondary = secondary
        self._hedge_delay_s = hedge_delay_s
        self._logger = logger  # AgentLogger | None
        self._winner_model = primary.model_name

    def _log(self, action: str, data: str, level: str = "info") -> None:
        if self._logger is not None:
            self._logger.log("ai", action, data, level)

    # ─── 对冲核心 ───

    async def _race(self, method_name: str, *args):
        """对冲调用一次业务方法：主端点先发；hedge 时限无应答或主快败则补发备端点。"""
        primary_task = asyncio.create_task(getattr(self._primary, method_name)(*args))
        try:
            result = await asyncio.wait_for(asyncio.shield(primary_task), self._hedge_delay_s)
            self._winner_model = self._primary.model_name
            return result
        except TimeoutError:
            self._log(
                "hedge_fire",
                f"{method_name} 主端点 {self._hedge_delay_s}s 无应答，补发备端点 {self._secondary.model_name}",
            )
        except Exception as exc:  # noqa: BLE001 - 主端点快败：备端点立即接管，不等待 hedge 时限
            self._log("hedge_fire", f"{method_name} 主端点快败（{type(exc).__name__}），备端点立即接管")
        secondary_task = asyncio.create_task(getattr(self._secondary, method_name)(*args))
        client, result = await self._first_success(
            {"primary": (self._primary, primary_task), "secondary": (self._secondary, secondary_task)}
        )
        self._winner_model = client.model_name
        self._log("hedge_win", f"{method_name} 由 {client.model_name} 胜出")
        return result

    @staticmethod
    async def _first_success(calls: dict[str, tuple[AIClient, asyncio.Task]]):
        """等待任一任务成功：胜出即取消其余在途并返回 (客户端, 结果)；全部失败抛主端点异常。

        一方失败不终止等待（另一方可能仍在途并反超）；主端点异常优先上抛
        （主路径语义不变，备端点异常只在主端点未失败时可见）。
        """
        failures: dict[str, BaseException] = {}
        while True:
            for name, (client, task) in calls.items():
                if not task.done() or task.cancelled():
                    continue
                exc = task.exception()
                if exc is not None:
                    failures[name] = exc
                    continue
                for other_name, (_, other) in calls.items():
                    if not other.done():
                        other.cancel()
                await asyncio.gather(*(pair[1] for pair in calls.values()), return_exceptions=True)
                return client, task.result()
            pending = [pair[1] for pair in calls.values() if not pair[1].done()]
            if not pending:
                raise failures.get("primary") or failures["secondary"]
            await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)

    # ─── 业务公开面（与 AIClient 一致；日志由两端 AIClient 的 @logged 各自记录）───

    async def recognize_intent(self, text: str):
        """语音文本 → 结构化意图（对冲调用）。"""
        return await self._race("recognize_intent", text)

    async def analyze_scene(self, image_path: str):
        """任务卡1：图片 → 场景描述（对冲调用）。"""
        return await self._race("analyze_scene", image_path)

    async def parse_assembly(self, image_path: str):
        """任务卡2：图片 → 结构化装配指令（对冲调用）。"""
        return await self._race("parse_assembly", image_path)

    async def parse_assembly_text(self, text: str):
        """任务卡2 备选：语音/文本 → 结构化装配指令（对冲调用）。"""
        return await self._race("parse_assembly_text", text)

    async def detect_card_orientation(self, image_path: str) -> bool:
        """任务卡倒置检测（对冲调用）。"""
        return await self._race("detect_card_orientation", image_path)

    # ─── 标量/生命周期透传 ───

    @property
    def model_name(self) -> str:
        """最近一次胜出端点的模型名（证据留痕真实来源；未发生对冲 = 主端点）。"""
        return self._winner_model

    @property
    def base_url(self) -> str:
        """主端点服务地址（探活/证据等场景用）。"""
        return self._primary.base_url

    @property
    def max_tokens(self) -> int:
        return self._primary.max_tokens

    @property
    def temperature(self) -> float:
        return self._primary.temperature

    @property
    def client_generation(self) -> int:
        """主端点底层 client 重建代数（热更新观测）。"""
        return self._primary.client_generation

    async def probe(self) -> bool:
        """任一端点活即在线（状态条口径：双路全死才红）。"""
        return await self._primary.probe() or await self._secondary.probe()

    def apply_config(
        self, *, base_url: str, model: str, max_tokens: int, temperature: float, timeout_s: float, api_key: str
    ) -> None:
        """热更新：主端点全量应用；备端点只同步标量，身份（地址/模型/key）保持部署值。"""
        self._primary.apply_config(
            base_url=base_url,
            model=model,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout_s=timeout_s,
            api_key=api_key,
        )
        self._secondary.apply_config(
            base_url=self._secondary.base_url,
            model=self._secondary.model_name,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout_s=timeout_s,
            api_key=self._secondary.api_key,
        )

    async def close(self) -> None:
        """关闭两端客户端。"""
        await asyncio.gather(self._primary.close(), self._secondary.close())
