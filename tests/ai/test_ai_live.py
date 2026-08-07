"""真实大模型冒烟测试（LM Studio 在线才运行，否则自动跳过）。

验证 AIClient 三个方法的真实调用链路：意图识别 / 场景识别（图片）/ 装配解析（图片）。
"""

from __future__ import annotations

from pathlib import Path

import pytest
from openai import OpenAI

from embodied_agent.ai.client import AIClient
from embodied_agent.ai.models import AssemblyResult
from embodied_agent.config import AppConfig

_CONFIG = AppConfig()
# 任务一场景识别照片（pack2_task1 管线测试集，LFS 入库长期不变）
_SAMPLE_IMAGE = (
    Path(__file__).resolve().parents[2] / "tests" / "data" / "pack2_task1" / "photos" / "00_20260801111117859.jpg"
)


def _lm_studio_up() -> bool:
    try:
        client = OpenAI(base_url=_CONFIG.ai_base_url, api_key="not-needed", timeout=3.0)
        return len(client.models.list().data) > 0
    except Exception:
        return False


pytestmark = [
    pytest.mark.skipif(not _lm_studio_up(), reason="LM Studio 不在线"),
]
# 图片缺失只跳过图片用例，不连坐纯文本意图用例（曾因此掩盖 intent_task1 失败）
_IMAGE_SKIP = pytest.mark.skipif(not _SAMPLE_IMAGE.exists(), reason="样例图片缺失")


@pytest.fixture
def ai() -> AIClient:
    return AIClient(
        base_url=_CONFIG.ai_base_url,
        model=_CONFIG.ai_model,
        max_tokens=_CONFIG.ai_max_tokens,
        timeout_s=_CONFIG.ai_timeout_s,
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
        """非任务卡图片：模型应走"无法识别"的结构化错误路径，不抛异常。"""
        result = await ai.parse_assembly(str(_SAMPLE_IMAGE))
        assert isinstance(result, AssemblyResult)
        # 黑图不是任务卡：要么正确报"无法识别"，要么给出合法指令集
        if not result.success:
            assert result.error
        else:
            assert result.total == len(result.tasks)
