# SPDX-License-Identifier: Apache-2.0
"""AI 客户端 mock 测试：验证意图解析、装配指令解析、场景识别的返回值结构。

通过 mock AsyncOpenAI 的 chat.completions.create 方法，
无需真实大模型即可覆盖 AIClient 核心解析逻辑。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import pytest

from embodied_agent.ai.client import AIClient, AIIncompleteError
from embodied_agent.ai.models import AssemblyResult, AssemblyTask, IntentResult, SceneResult

# ─── 辅助：构造 OpenAI 响应 mock ───


@dataclass
class _MockMessage:
    content: str | None


@dataclass
class _MockChoice:
    message: _MockMessage


@dataclass
class _MockResponse:
    choices: list[_MockChoice]


def _make_response(content: str | None) -> _MockResponse:
    """构造模拟的 OpenAI ChatCompletion 响应。"""
    return _MockResponse(choices=[_MockChoice(message=_MockMessage(content=content))])


def _make_client() -> tuple[AIClient, AsyncMock]:
    """创建 AIClient 并注入 mock 推理客户端，返回 (ai_client, mock_create)。"""
    mock_create = AsyncMock()
    inference_client = MagicMock()
    inference_client.chat.completions.create = mock_create
    client = AIClient(base_url="http://localhost:1234/v1", model="test-model", inference_client=inference_client)
    return client, mock_create


# ─── 意图识别 ───


class TestRecognizeIntent:
    """recognize_intent：AI 输出数字 → 结构化意图映射。"""

    @pytest.mark.asyncio
    async def test_intent_request_does_not_append_no_think(self):
        """意图请求不追加关闭思考模式的软开关。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("0")

        await client.recognize_intent("停下来")

        messages = mock_create.call_args.kwargs["messages"]
        assert messages[1]["content"] == "用户输入: 停下来"

    @pytest.mark.asyncio
    async def test_intent_0_maps_to_stop(self):
        """AI 回复含 '0' → stop。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("用户意图是停止 0")
        result = await client.recognize_intent("停下来")
        assert isinstance(result, IntentResult)
        assert result.intent == "stop"
        assert result.confidence == 0.9
        assert result.raw_text == "停下来"

    @pytest.mark.asyncio
    async def test_intent_1_maps_to_task1(self):
        """AI 回复含 '1' → task1（场景识别）。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("1")
        result = await client.recognize_intent("帮我看看桌面")
        assert result.intent == "task1"
        assert result.confidence == 0.9

    @pytest.mark.asyncio
    async def test_intent_2_maps_to_task2(self):
        """AI 回复含 '2' → task2（装配任务）。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("分类结果: 2")
        result = await client.recognize_intent("开始装配")
        assert result.intent == "task2"
        assert result.confidence == 0.9

    @pytest.mark.asyncio
    async def test_intent_3_maps_to_unknown(self):
        """AI 回复含 '3' → unknown，置信度为 0。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("无法判断 3")
        result = await client.recognize_intent("今天天气怎么样")
        assert result.intent == "unknown"
        assert result.confidence == 0.0

    @pytest.mark.asyncio
    async def test_intent_4_maps_to_reset(self):
        """AI 回复含 '4' → reset（复位）。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("4")
        result = await client.recognize_intent("复位")
        assert result.intent == "reset"
        assert result.confidence == 0.9

    @pytest.mark.asyncio
    async def test_intent_takes_last_digit(self):
        """多个数字时取最后一个有效数字。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("先排除1和3，最终答案是2")
        result = await client.recognize_intent("开始装配")
        assert result.intent == "task2"

    @pytest.mark.asyncio
    async def test_intent_no_digit_returns_unknown(self):
        """AI 回复无有效数字 → unknown。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("我无法理解你的意思")
        result = await client.recognize_intent("随便说说")
        assert result.intent == "unknown"
        assert result.confidence == 0.0

    @pytest.mark.asyncio
    async def test_intent_empty_content_raises(self):
        """AI 返回空 content → 抛 AIIncompleteError。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(None)
        with pytest.raises(AIIncompleteError):
            await client.recognize_intent("测试")


# ─── 装配指令解析 ───


class TestParseAssembly:
    """parse_assembly：AI 输出 JSON → AssemblyResult。"""

    def test_assembly_accepts_chinese_color_suffixes(self):
        """模型输出“橙色/绿色”等自然表达时仍保留有效任务。"""
        content = json.dumps(
            {
                "tasks": [
                    {"seq": 1, "block_color": "橙色", "target_color": "绿色"},
                    {"seq": 2, "block_color": "红色", "target_color": "紫色"},
                ]
            }
        )

        result = AIClient.parse_assembly_json(content)

        assert result.success is True
        assert result.total == 2
        assert result.tasks == [
            AssemblyTask(seq=1, block_color="橙色", target_color="绿色"),
            AssemblyTask(seq=2, block_color="红色", target_color="紫色"),
        ]

    @pytest.mark.asyncio
    async def test_valid_assembly_response(self, tmp_path):
        """正常 JSON 响应 → 返回带 tasks 的 AssemblyResult。"""
        # 准备伪图片文件（_encode_image 需要读取）
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        ai_json = json.dumps(
            {
                "tasks": [
                    {"seq": 1, "block_color": "红", "target_color": "黄"},
                    {"seq": 2, "block_color": "绿", "target_color": "红"},
                    {"seq": 3, "block_color": "蓝", "target_color": "绿"},
                ]
            }
        )
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(f"解析结果如下：\n{ai_json}")

        result = await client.parse_assembly(str(img))
        assert isinstance(result, AssemblyResult)
        assert result.success is True
        assert result.total == 3
        assert len(result.tasks) == 3
        assert result.tasks[0] == AssemblyTask(seq=1, block_color="红", target_color="黄")
        assert result.tasks[1] == AssemblyTask(seq=2, block_color="绿", target_color="红")
        assert result.tasks[2] == AssemblyTask(seq=3, block_color="蓝", target_color="绿")

    @pytest.mark.asyncio
    async def test_assembly_filters_invalid_colors_and_keeps_same_color(self, tmp_path):
        """无效颜色被过滤，同色合法指令原样保留。"""
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        ai_json = json.dumps(
            {
                "tasks": [
                    {"seq": 1, "block_color": "红", "target_color": "黄"},  # 有效
                    {"seq": 2, "block_color": "白", "target_color": "红"},  # 白色无效
                    {"seq": 3, "block_color": "蓝", "target_color": "蓝"},  # 同色有效
                ]
            }
        )
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(ai_json)

        result = await client.parse_assembly(str(img))
        assert result.success is True
        assert result.total == 2
        assert result.tasks == [
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            AssemblyTask(seq=3, block_color="蓝", target_color="蓝"),
        ]

    @pytest.mark.asyncio
    async def test_assembly_malformed_json(self, tmp_path):
        """AI 返回非法 JSON → 结构化错误，不崩溃。"""
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response("这是一段没有JSON的废话 {invalid json!!!")

        result = await client.parse_assembly(str(img))
        assert isinstance(result, AssemblyResult)
        assert result.success is False
        assert result.error != ""
        assert result.tasks == []

    @pytest.mark.asyncio
    async def test_assembly_no_json_braces(self, tmp_path):
        """AI 回复完全不含花括号 → 无有效 JSON 错误。"""
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response("抱歉，我无法识别图片内容。")

        result = await client.parse_assembly(str(img))
        assert result.success is False
        assert "无有效 JSON" in result.error

    @pytest.mark.asyncio
    async def test_assembly_error_field_in_json(self, tmp_path):
        """AI 返回的 JSON 含 error 字段 → 透传错误。"""
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        ai_json = json.dumps({"error": "图片模糊无法识别"})
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(ai_json)

        result = await client.parse_assembly(str(img))
        assert result.success is False
        assert "图片模糊无法识别" in result.error

    @pytest.mark.asyncio
    async def test_assembly_empty_tasks_list(self, tmp_path):
        """AI 返回空 tasks 列表 → success=False。"""
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        ai_json = json.dumps({"tasks": []})
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(ai_json)

        result = await client.parse_assembly(str(img))
        assert result.success is False
        assert result.total == 0

    @pytest.mark.asyncio
    async def test_assembly_empty_content_raises(self, tmp_path):
        """AI 返回空 content → 抛 AIIncompleteError（底层 _extract_content 逻辑）。"""
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response("")

        with pytest.raises(AIIncompleteError):
            await client.parse_assembly(str(img))


# ─── 场景识别 ───


class TestAnalyzeScene:
    """analyze_scene：AI 多模态输出 → SceneResult。"""

    @pytest.mark.asyncio
    async def test_valid_scene_response(self, tmp_path):
        """正常场景描述 → SceneResult(success=True)。"""
        img = tmp_path / "scene.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response("桌面上有红色方块、绿色方块和黄色托盘，背景整洁。")

        result = await client.analyze_scene(str(img))
        assert isinstance(result, SceneResult)
        assert result.success is True
        assert result.description == "桌面上有红色方块、绿色方块和黄色托盘，背景整洁。"
        assert result.raw == "桌面上有红色方块、绿色方块和黄色托盘，背景整洁。"

    @pytest.mark.asyncio
    async def test_scene_long_description_kept_full(self, tmp_path):
        """超 40 字的长描述不截断，完整保留（issue #213）。"""
        img = tmp_path / "scene.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        long_text = "桌面上有一个红色的苹果，一个绿色的杯子，一本蓝色封面的书，一支黑色的钢笔，以及一个黄色的橡皮擦，整体摆放整齐。"
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(long_text)

        result = await client.analyze_scene(str(img))
        assert result.success is True
        assert len(result.description) > 40
        assert result.description == long_text
        assert result.raw == long_text

    @pytest.mark.asyncio
    async def test_scene_short_description_not_truncated(self, tmp_path):
        """短描述不被截断。"""
        img = tmp_path / "scene.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response("桌面有红方块")

        result = await client.analyze_scene(str(img))
        assert result.success is True
        assert result.description == "桌面有红方块"

    @pytest.mark.asyncio
    async def test_scene_strips_quotes(self, tmp_path):
        """AI 回复带引号 → 自动去除。"""
        img = tmp_path / "scene.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response('"桌面上有一个红色苹果"')

        result = await client.analyze_scene(str(img))
        assert result.success is True
        assert result.description == "桌面上有一个红色苹果"

    @pytest.mark.asyncio
    async def test_scene_empty_content_raises(self, tmp_path):
        """AI 返回空 content → 抛 AIIncompleteError。"""
        img = tmp_path / "scene.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response(None)

        with pytest.raises(AIIncompleteError):
            await client.analyze_scene(str(img))

    @pytest.mark.asyncio
    async def test_scene_calls_model_with_correct_params(self, tmp_path):
        """验证底层调用传入了正确的 model 和 max_tokens。"""
        img = tmp_path / "scene.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response("测试场景")

        await client.analyze_scene(str(img))
        mock_create.assert_called_once()
        call_kwargs = mock_create.call_args.kwargs
        assert call_kwargs["model"] == "test-model"
        assert call_kwargs["max_tokens"] == 5000
        assert call_kwargs["temperature"] == 0.0
