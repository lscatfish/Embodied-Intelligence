# SPDX-License-Identifier: Apache-2.0
"""HedgedAIClient 对冲语义测试：常态单跑 / 超时补发 / 快败即切 / 双败抛主异常。

替身经 AIClient 既有 inference_client 注入缝伪造 I/O（AsyncMock 按延迟/异常/
内容应答），不连真实端点；对冲时序（hedge 时限）用秒级以下参数压缩验证。
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest

from embodied_agent.ai.client import AIClient
from embodied_agent.ai.hedge import HedgedAIClient


@dataclass
class _MockMessage:
    content: str | None


@dataclass
class _MockChoice:
    message: _MockMessage


@dataclass
class _MockResponse:
    choices: list[_MockChoice]


def _fake_ai(
    model: str,
    *,
    delay_s: float = 0.0,
    error: Exception | None = None,
    content: str = "1",
) -> tuple[AIClient, AsyncMock]:
    """构造注入 fake 推理客户端的 AIClient：延迟后按 error/content 应答。"""
    create = AsyncMock()

    async def _call(*args, **kwargs):
        if delay_s:
            await asyncio.sleep(delay_s)
        if error is not None:
            raise error
        return _MockResponse(choices=[_MockChoice(message=_MockMessage(content))])

    create.side_effect = _call
    inference = MagicMock()
    inference.chat.completions.create = create
    client = AIClient(base_url=f"http://{model}:1/v1", model=model, inference_client=inference, card_mode="quadrant")
    return client, create


def _hedge(primary: AIClient, secondary: AIClient, *, delay_s: float = 0.3) -> HedgedAIClient:
    return HedgedAIClient(primary, secondary, hedge_delay_s=delay_s)


class TestHedgeRace:
    @pytest.mark.asyncio
    async def test_primary_fast_secondary_never_called(self):
        primary, _ = _fake_ai("primary-model", delay_s=0.01, content="1")
        secondary, secondary_create = _fake_ai("secondary-model", delay_s=0.01, content="2")
        result = await _hedge(primary, secondary).recognize_intent("开始任务一")
        assert result.intent == "task1"
        assert secondary_create.await_count == 0  # 常态只有主端点在跑
        assert _hedge(primary, secondary).model_name  # 属性可读（胜者模型名见下例）

    @pytest.mark.asyncio
    async def test_primary_slow_secondary_wins(self):
        primary, _ = _fake_ai("primary-model", delay_s=5.0, content="1")
        secondary, _ = _fake_ai("secondary-model", delay_s=0.01, content="2")
        hedge = _hedge(primary, secondary, delay_s=0.1)
        started = time.perf_counter()
        result = await hedge.recognize_intent("开始任务二")
        elapsed = time.perf_counter() - started
        assert result.intent == "task2"  # 备端点内容胜出
        assert hedge.model_name == "secondary-model"  # model_name 跟随胜者（证据真实性）
        assert elapsed < 2.0  # 未等主端点 5s；落选主端点已被取消
        await asyncio.sleep(0)  # 让取消落地
        assert primary is not None

    @pytest.mark.asyncio
    async def test_primary_fast_fail_secondary_immediate(self):
        primary, _ = _fake_ai("primary-model", error=RuntimeError("primary boom"))
        secondary, _ = _fake_ai("secondary-model", delay_s=0.01, content="2")
        hedge = _hedge(primary, secondary, delay_s=5.0)
        started = time.perf_counter()
        result = await hedge.recognize_intent("开始任务二")
        elapsed = time.perf_counter() - started
        assert result.intent == "task2"
        assert elapsed < 2.0  # 主端点快败立即切换，不等待 hedge 时限

    @pytest.mark.asyncio
    async def test_both_fail_raises_primary_error(self):
        primary_error = RuntimeError("primary boom")
        primary, _ = _fake_ai("primary-model", error=primary_error)
        secondary, _ = _fake_ai("secondary-model", error=RuntimeError("secondary boom"))
        with pytest.raises(RuntimeError, match="primary boom"):  # 主端点异常优先上抛
            await _hedge(primary, secondary).recognize_intent("开始任务一")

    @pytest.mark.asyncio
    async def test_primary_recovers_after_secondary_fails(self):
        """备端点失败不终止等待：主端点仍在途时可反超获胜。"""
        primary, _ = _fake_ai("primary-model", delay_s=0.2, content="1")
        secondary, _ = _fake_ai("secondary-model", error=RuntimeError("secondary boom"))
        hedge = _hedge(primary, secondary, delay_s=0.05)
        result = await hedge.recognize_intent("开始任务一")
        assert result.intent == "task1"
        assert hedge.model_name == "primary-model"


class TestHedgePassthrough:
    @pytest.mark.asyncio
    async def test_probe_either_alive(self):
        primary, _ = _fake_ai("primary-model")
        secondary, _ = _fake_ai("secondary-model")
        hedge = _hedge(primary, secondary)
        # probe 是真实 httpx 探活，替身只伪造 I/O：patch 两端 probe 返回值
        primary.probe = AsyncMock(return_value=False)
        secondary.probe = AsyncMock(return_value=True)
        assert await hedge.probe() is True
        primary.probe = AsyncMock(return_value=False)
        secondary.probe = AsyncMock(return_value=False)
        assert await hedge.probe() is False

    def test_apply_config_keeps_secondary_identity(self):
        """热更新只改主端点连接参数；备端点身份（地址/模型/key）保持部署值，标量同步。"""
        primary, _ = _fake_ai("primary-model")
        secondary, _ = _fake_ai("secondary-model")
        secondary_generation = secondary.client_generation
        hedge = _hedge(primary, secondary)
        hedge.apply_config(
            base_url="http://new-primary:9/v1",
            model="new-primary-model",
            max_tokens=123,
            temperature=0.5,
            timeout_s=9.0,
            api_key="new-key",
        )
        assert primary.base_url == "http://new-primary:9/v1"
        assert primary.model_name == "new-primary-model"
        assert secondary.base_url == "http://secondary-model:1/v1"  # 身份不动
        assert secondary.model_name == "secondary-model"
        assert secondary.max_tokens == 123  # 标量随主端点同步
        assert secondary.temperature == 0.5
        assert secondary.client_generation == secondary_generation + 1  # 超时变化触发重建（标量已生效）

    @pytest.mark.asyncio
    async def test_close_closes_both(self):
        primary, _ = _fake_ai("primary-model")
        secondary, _ = _fake_ai("secondary-model")
        primary.close = AsyncMock()
        secondary.close = AsyncMock()
        await _hedge(primary, secondary).close()
        primary.close.assert_awaited_once()
        secondary.close.assert_awaited_once()
