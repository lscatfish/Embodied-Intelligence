# SPDX-License-Identifier: Apache-2.0
"""真实大模型冒烟测试（LM Studio 在线才运行，否则自动跳过）。

验证 AIClient 三个方法的真实调用链路：意图识别 / 场景识别（图片）/ 装配解析（图片）。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from embodied_agent.ai.client import AIClient
from embodied_agent.ai.models import AssemblyResult
from embodied_agent.config import AppConfig

# 任务卡照片取自 pack4_task2 检测回归照片集（e2e 回放用途已退役、照片资产保留，#573）；
# 图片缺失时图片用例经 _IMAGE_SKIP 自动跳过，不连坐纯文本意图用例
_SAMPLE_IMAGE = (
    Path(__file__).resolve().parents[3]
    / "tests"
    / "embodied_agent"
    / "data"
    / "pack4_task2"
    / "photos"
    / "00_20260801113901127.jpg"
)


# LM Studio 探测在执行期（共享 fixture，ADR 0016），import 期不做真实 HTTP
pytestmark = [pytest.mark.usefixtures("lm_studio_online")]
# 图片缺失只跳过图片用例，不连坐纯文本意图用例（曾因此掩盖 intent_task1 失败）
_IMAGE_SKIP = pytest.mark.skipif(not _SAMPLE_IMAGE.exists(), reason="样例图片缺失")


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

    @_IMAGE_SKIP
    @pytest.mark.asyncio
    async def test_analyze_scene_multimodal(self, ai):
        """场景识别：多模态调用必须被接受，描述非空且不截断（issue #213）。"""
        result = await ai.analyze_scene(str(_SAMPLE_IMAGE))
        assert result.success
        assert 0 < len(result.description)
        assert result.raw  # 原始响应已记录（证据保存用）

    @_IMAGE_SKIP
    @pytest.mark.asyncio
    async def test_parse_assembly_error_path(self, ai):
        """真实任务卡图片：模型应给出合法指令集，或走"无法识别"的结构化错误路径，不抛异常。"""
        result = await ai.parse_assembly(str(_SAMPLE_IMAGE))
        assert isinstance(result, AssemblyResult)
        # 要么正确报"无法识别"，要么给出合法指令集
        if not result.success:
            assert result.error
        else:
            assert result.card_total == result.executable_total + result.unresolved_total
