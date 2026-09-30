# SPDX-License-Identifier: Apache-2.0
"""真实大模型冒烟测试（LM Studio 在线才运行，否则自动跳过）。

验证 AIClient 意图识别的真实调用链路（纯文本；图片用例曾依赖 pack4_task2
照片集，随该数据集退役同批删除——测试与数据同生共死）。
"""

from __future__ import annotations

import pytest

from embodied_agent.ai.client import AIClient
from embodied_agent.config import AppConfig

# LM Studio 探测在执行期（共享 fixture，ADR 0016），import 期不做真实 HTTP
pytestmark = [pytest.mark.usefixtures("lm_studio_online")]


@pytest.fixture
def ai() -> AIClient:
    # 隔离后构造：autouse _isolate_dotenv_env 先于本 fixture 清掉 OS 环境变量，
    # live 冒烟有意消费 .env 的真实推理服务地址；勿改 _env_file=None（会落到
    # 内置默认 198.18.0.1:1234，破坏 live 语义）——与 _lm_studio_up 探测同源
    # card_mode/thinking_disabled 与生产组合根（cli.py）同构注入
    config = AppConfig()
    return AIClient(
        base_url=config.ai_base_url,
        model=config.ai_model,
        max_tokens=config.ai_max_tokens,
        timeout_s=config.ai_timeout_s,
        api_key=config.ai_api_key,
        card_mode=config.ai_card_mode,
        thinking_disabled=config.ai_thinking_disabled,
    )


class TestAIClientLive:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("text", ["启动装配任务", "开始任务二"])
    async def test_intent_task2(self, ai, text):
        """ASR 触发文本（含回放管线真实注入口径）→ 任务二。"""
        result = await ai.recognize_intent(text)
        assert result.intent == "task2"

    @pytest.mark.asyncio
    async def test_intent_task1(self, ai):
        """ASR 触发文本（回放管线真实注入口径）→ 任务一。"""
        result = await ai.recognize_intent("开始任务一")
        assert result.intent == "task1"
