# SPDX-License-Identifier: Apache-2.0
"""AI 客户端 mock 测试：验证意图解析、装配指令解析、场景识别的返回值结构。

通过 mock AsyncOpenAI 的 chat.completions.create 方法，
无需真实大模型即可覆盖 AIClient 核心解析逻辑。
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from unittest.mock import AsyncMock, MagicMock

import cv2
import numpy as np
import pytest

from embodied_agent.ai.client import AIClient, AIIncompleteError
from embodied_agent.ai.models import AssemblyResult, AssemblyTask, IntentResult, SceneResult
from embodied_agent.ai.prompts import (
    ASSEMBLY_QUADRANT_SYSTEM,
    CARD_ORIENTATION_SYSTEM,
    SCENE_QUADRANT_SYSTEM,
)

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


def _make_client(
    *,
    orientation: str = "0",
    orientation_error: Exception | None = None,
    **client_kwargs,
) -> tuple[AIClient, AsyncMock]:
    """创建 AIClient 并注入 mock 推理客户端，返回 (ai_client, mock_create)。

    任务卡识别入口先发方向判断调用：system 为 CARD_ORIENTATION_SYSTEM 的调用
    固定回 ``orientation``（默认 "0" 正立；``orientation_error`` 非空则抛该异常），
    其余调用返回测试设置的 ``mock_create.return_value``——现有单响应用例无需
    逐个适配两段调用序列。``client_kwargs`` 透传 AIClient 构造（card_mode 等）。
    """
    mock_create = AsyncMock()
    inference_client = MagicMock()
    inference_client.chat.completions.create = mock_create

    async def _route(*args, **kwargs):
        messages = kwargs.get("messages") or (args[0] if args else None)
        if messages and messages[0]["content"] == CARD_ORIENTATION_SYSTEM:
            if orientation_error is not None:
                raise orientation_error
            return _make_response(orientation)
        return mock_create.return_value

    mock_create.side_effect = _route
    client = AIClient(
        base_url="http://localhost:1234/v1", model="test-model", inference_client=inference_client, **client_kwargs
    )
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
    """parse_assembly：AI 输出 JSON → AssemblyResult（issue #1809 四字段契约）。"""

    def _task(self, seq=1, block_color="红", target_kind="tray", target_color="黄", **extra):
        payload = {
            "seq": seq,
            "block_color": block_color,
            "target_kind": target_kind,
            "target_color": target_color,
        }
        payload.update(extra)
        return payload

    def test_assembly_n0_mixed_tray_and_block(self):
        """N+0 全可执行：tray 与 block 目标混排，颜色分域归一化。"""
        content = json.dumps(
            {
                "tasks": [
                    self._task(1, "红", "tray", "黄"),
                    self._task(2, "蓝", "block", "红"),
                    self._task(3, "青", "block", "红"),  # source 支持九色（青）
                ]
            }
        )
        result = AIClient.parse_assembly_json(content)

        assert result.success is True
        assert result.card_total == 3
        assert result.executable_total == 3
        assert result.unresolved_total == 0
        assert result.tasks == [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="蓝", target_kind="block", target_color="红"),
            AssemblyTask(seq=3, block_color="青", target_kind="block", target_color="红"),
        ]
        assert result.raw == content  # raw 保留未经剥离的原输出

    def test_assembly_same_color_allowed(self):
        """同色块压同色托盘合法（归一化后中文色）：不自作主张拒收。"""
        result = AIClient.parse_assembly_json(json.dumps({"tasks": [self._task(1, "红", "tray", "红")]}))

        assert result.success is True
        assert result.tasks == [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="红")]

    def test_assembly_english_same_color_allowed(self):
        """英文色输入同样归一化到中文色后放行。"""
        result = AIClient.parse_assembly_json(json.dumps({"tasks": [self._task(1, "RED", "tray", "red")]}))

        assert result.success is True
        assert result.tasks == [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="红")]

    def test_assembly_accepts_chinese_color_suffixes_and_kind_words(self):
        """模型输出"橙色/绿色"等自然表达、target_kind 中文等价词时归一化保留。"""
        content = json.dumps(
            {
                "tasks": [
                    {"seq": 1, "block_color": "橙色", "target_kind": "托盘", "target_color": "绿色"},
                    {"seq": 2, "block_color": "红色", "target_kind": "叠放", "target_color": "紫色"},
                ]
            }
        )
        result = AIClient.parse_assembly_json(content)

        assert result.success is True
        assert result.card_total == 2
        assert result.tasks == [
            AssemblyTask(seq=1, block_color="橙", target_kind="tray", target_color="绿"),
            AssemblyTask(seq=2, block_color="红", target_kind="block", target_color="紫"),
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
                    self._task(1, "红", "tray", "黄"),
                    self._task(2, "绿", "tray", "红"),
                    self._task(3, "蓝", "tray", "绿"),
                ]
            }
        )
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(f"解析结果如下：\n{ai_json}")

        result = await client.parse_assembly(str(img))
        assert isinstance(result, AssemblyResult)
        assert result.success is True
        assert result.card_total == 3
        assert len(result.tasks) == 3
        assert result.tasks[0] == AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")
        assert result.tasks[1] == AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红")
        assert result.tasks[2] == AssemblyTask(seq=3, block_color="蓝", target_kind="tray", target_color="绿")

    @pytest.mark.asyncio
    async def test_assembly_unknown_color_goes_unresolved(self, tmp_path):
        """未知颜色单步进 unresolved，不静默过滤、不连坐整卡（raw 不丢）。"""
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        ai_json = json.dumps(
            {
                "tasks": [
                    self._task(1, "白", "tray", "黄"),  # 白色无效
                    self._task(2, "蓝", "tray", "蓝"),  # 同色有效
                ]
            }
        )
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(ai_json)

        result = await client.parse_assembly(str(img))
        assert result.success is True
        assert result.card_total == 2
        assert result.executable_total == 1
        assert result.unresolved_total == 1
        assert result.tasks == [AssemblyTask(seq=2, block_color="蓝", target_kind="tray", target_color="蓝")]
        assert "颜色无效" in result.unresolved_steps[0].reason
        assert result.raw == ai_json

    def test_assembly_unsupported_slot_color_goes_unresolved(self):
        """青/粉/棕放槽（tray 或 block 目标）属不支持语义 → unresolved。"""
        content = json.dumps(
            {
                "tasks": [
                    self._task(1, "青", "tray", "青"),
                    self._task(2, "红", "tray", "粉"),
                    self._task(3, "蓝", "block", "棕"),
                ]
            }
        )
        result = AIClient.parse_assembly_json(content)

        assert result.success is False  # 全部放槽不支持 → 零可执行
        assert result.card_total == 3
        assert result.unresolved_total == 3
        assert all("目标颜色无效" in step.reason for step in result.unresolved_steps)

    def test_assembly_missing_target_kind_rejected_wholesale(self):
        """旧 3 键输出（无 target_kind）整体拒绝并留证据，不建兼容转换。"""
        content = json.dumps(
            {
                "tasks": [
                    {"seq": 1, "block_color": "红", "target_color": "黄"},
                    {"seq": 2, "block_color": "绿", "target_color": "红"},
                ]
            }
        )
        result = AIClient.parse_assembly_json(content)

        assert result.success is False
        assert result.executable_total == 0
        assert result.unresolved_total == 2
        assert result.card_total == 2
        assert all(step.reason == "缺字段 target_kind" for step in result.unresolved_steps)
        assert result.raw == content  # 原文留证据

    def test_assembly_seq_abnormal_fixed_to_array_order(self):
        """seq 缺失/重复/跳号修为数组顺序，原值进 raw_seq 与 issues。"""
        content = json.dumps(
            {
                "tasks": [
                    self._task(5, "红", "tray", "黄"),  # 跳号
                    self._task(None, "绿", "tray", "红"),  # 缺失
                    self._task("3", "蓝", "tray", "绿"),  # 数字字符串与数组序一致
                ]
            }
        )
        result = AIClient.parse_assembly_json(content)

        assert result.success is True
        assert [task.seq for task in result.tasks] == [1, 2, 3]
        # 仅修复项记录 raw_seq：跳号记 5，缺失无原值、一致项不记录
        assert [task.raw_seq for task in result.tasks] == [5, None, None]
        assert len(result.issues) == 2
        assert result.raw == content

    def test_assembly_malformed_json(self):
        """AI 返回非法 JSON → 结构化错误，不崩溃，原文保留。"""
        content = "这是一段没有JSON的废话 {invalid json!!!"
        result = AIClient.parse_assembly_json(content)

        assert result.success is False
        assert result.error != ""
        assert result.tasks == []
        assert result.raw == content

    def test_assembly_no_json_braces(self):
        """AI 回复完全不含花括号 → 无有效 JSON 错误，原文保留。"""
        content = "抱歉，我无法识别图片内容。"
        result = AIClient.parse_assembly_json(content)

        assert result.success is False
        assert "无有效 JSON" in result.error
        assert result.raw == content

    def test_assembly_top_level_not_object(self):
        """顶层不是 JSON 对象 → 整体失败（不丢原文）。"""
        result = AIClient.parse_assembly_json("[1, 2, 3]")
        assert result.success is False
        assert result.error == "顶层不是 JSON 对象"

    def test_assembly_error_field_in_json(self):
        """AI 返回的 JSON 含 error 字段 → 透传错误。"""
        ai_json = json.dumps({"error": "图片模糊无法识别"})
        result = AIClient.parse_assembly_json(ai_json)

        assert result.success is False
        assert "图片模糊无法识别" in result.error
        assert result.raw == ai_json

    def test_assembly_empty_tasks_list(self):
        """AI 返回空 tasks 列表 → success=False，card_total=0。"""
        ai_json = json.dumps({"tasks": []})
        result = AIClient.parse_assembly_json(ai_json)

        assert result.success is False
        assert result.card_total == 0

    def test_assembly_markdown_fence_stripped(self):
        """完整 Markdown 围栏被剥离后整体解析。"""
        ai_json = json.dumps({"tasks": [self._task()]})
        content = f"```json\n{ai_json}\n```"
        result = AIClient.parse_assembly_json(content)

        assert result.success is True
        assert result.card_total == 1

    @pytest.mark.parametrize(
        "content",
        [
            # 前言 + 围栏 + 尾注（真实模型高频输出形态，评审修复 S-01/SP-01）
            lambda ai_json: f"好的，以下是解析结果：\n```json\n{ai_json}\n```\n请查收。",
            # 裸 JSON + 尾注
            lambda ai_json: f"{ai_json}\n请确认。",
            # 前言 + 裸 JSON + 尾注
            lambda ai_json: f"解析结果如下：\n{ai_json}\n已列出全部指令。",
        ],
    )
    def test_assembly_interpretable_wrapping_text_accepted(self, content):
        """现有可解释外包文字允许任意尾随（标准解码器定位，不手写切割器）。"""
        ai_json = json.dumps({"tasks": [self._task()]})
        result = AIClient.parse_assembly_json(content(ai_json))

        assert result.success is True
        assert result.card_total == 1
        assert result.executable_total == 1

    def test_assembly_single_step_illegal_keeps_others(self):
        """单步非法（如 target_kind 非法）不连坐整卡：非法步 unresolved，其余可执行。"""
        content = json.dumps(
            {
                "tasks": [
                    self._task(1, "红", "tray", "黄"),
                    {"seq": 2, "block_color": "绿", "target_kind": "xyz", "target_color": "红"},
                    self._task(3, "蓝", "block", "红"),
                ]
            }
        )
        result = AIClient.parse_assembly_json(content)

        assert result.success is True
        assert result.card_total == 3
        assert result.executable_total == 2
        assert result.unresolved_total == 1
        assert result.unresolved_steps[0].seq == 2
        assert "target_kind 非法" in result.unresolved_steps[0].reason

    def test_assembly_over_nine_steps_not_truncated(self):
        """超过九步/重复资源不删除：全部保留（运行前资源校验另拦截）。"""
        content = json.dumps({"tasks": [self._task(i) for i in range(1, 11)]})
        result = AIClient.parse_assembly_json(content)

        assert result.success is True
        assert result.card_total == 10
        assert result.executable_total == 10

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
        """验证底层调用传入了正确的 model 和 max_tokens（先方向判断后识别，共 2 次）。"""
        img = tmp_path / "scene.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        client, mock_create = _make_client()
        mock_create.return_value = _make_response("测试场景")

        await client.analyze_scene(str(img))
        assert mock_create.call_count == 2
        call_kwargs = mock_create.call_args.kwargs  # 最后一次 = 场景识别调用
        assert call_kwargs["model"] == "test-model"
        assert call_kwargs["max_tokens"] == 5000
        assert call_kwargs["temperature"] == 0.0


# ─── 任务卡倒置检测与转正 ───


def _write_asymmetric_image(path) -> None:
    """写一张非对称小图（左半白右半黑，右下角红色块），供旋转 180° 语义断言。"""
    image = np.zeros((16, 32, 3), dtype=np.uint8)
    image[:, :16] = 255
    image[12:, 28:] = (0, 0, 255)
    cv2.imwrite(str(path), image)


def _image_url_b64(mock_create: AsyncMock, call_index: int) -> str:
    """取第 N 次多模态调用的 image_url base64 载荷。"""
    messages = mock_create.call_args_list[call_index].kwargs["messages"]
    for part in messages[1]["content"]:
        if part.get("type") == "image_url":
            return part["image_url"]["url"].split(",", 1)[1]
    raise AssertionError("调用中无图片载荷")


def _decode_image(b64: str) -> np.ndarray:
    """base64 → cv2 图像数组。"""
    return cv2.imdecode(np.frombuffer(base64.b64decode(b64), np.uint8), cv2.IMREAD_COLOR)


class TestCardOrientation:
    """任务卡倒置检测与转正：方向判断与识别分开两次调用，倒置旋转 180° 再识别。"""

    def test_parse_orientation_takes_last_digit(self):
        """输出解析取最后一个 0/1（与意图解析同风格）。"""
        assert AIClient.parse_orientation("1") is True
        assert AIClient.parse_orientation("0") is False
        assert AIClient.parse_orientation("倒置 1") is True
        assert AIClient.parse_orientation("先排除0，最终是1") is True

    def test_parse_orientation_no_digit_defaults_upright(self):
        """无有效数字按正立（保守不旋转）。"""
        assert AIClient.parse_orientation("无法判断") is False
        assert AIClient.parse_orientation("") is False

    @pytest.mark.asyncio
    async def test_detect_uses_dedicated_prompt(self, tmp_path):
        """判断调用走独立方向 prompt，输出 "1" → 倒置。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        client, mock_create = _make_client(orientation="1")

        assert await client.detect_card_orientation(str(img)) is True
        system = mock_create.call_args.kwargs["messages"][0]["content"]
        assert system == CARD_ORIENTATION_SYSTEM

    @pytest.mark.asyncio
    async def test_analyze_scene_upright_passes_original_bytes(self, tmp_path):
        """正立：识别调用收到原图文件 bytes（不旋转不重编码）。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        client, mock_create = _make_client()  # 方向判断固定回 "0"
        mock_create.return_value = _make_response("桌面上有一个红色方块。")

        await client.analyze_scene(str(img))
        assert _image_url_b64(mock_create, 1) == base64.b64encode(img.read_bytes()).decode("ascii")

    @pytest.mark.asyncio
    async def test_analyze_scene_rotates_when_inverted(self, tmp_path):
        """倒置：识别调用收到旋转 180° 的图（左白右黑 → 左黑右白）。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        client, mock_create = _make_client(orientation="1")
        mock_create.return_value = _make_response("桌面上有一个红色方块。")

        result = await client.analyze_scene(str(img))
        assert result.success is True
        received = _decode_image(_image_url_b64(mock_create, 1))
        assert received[:, :16].mean() < 30  # 原左半白 → 黑
        assert received[:, 16:].mean() > 200  # 原右半黑 → 白

    @pytest.mark.asyncio
    async def test_parse_assembly_rotates_when_inverted(self, tmp_path):
        """倒置：任务2 识别调用同样收到转正图，JSON 解析不受影响。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        client, mock_create = _make_client(orientation="1")
        mock_create.return_value = _make_response(
            json.dumps({"tasks": [{"seq": 1, "block_color": "红", "target_kind": "tray", "target_color": "黄"}]})
        )

        result = await client.parse_assembly(str(img))
        assert result.success is True
        assert result.executable_total == 1
        received = _decode_image(_image_url_b64(mock_create, 1))
        assert received[:, :16].mean() < 30
        assert received[:, 16:].mean() > 200

    @pytest.mark.asyncio
    async def test_orientation_failure_falls_back_upright(self, tmp_path):
        """方向判断调用失败 → 按正立继续识别（原图 bytes，不向调用方抛）。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        client, mock_create = _make_client(orientation_error=RuntimeError("服务超时"))
        mock_create.return_value = _make_response("桌面上有一个红色方块。")

        result = await client.analyze_scene(str(img))
        assert result.success is True
        assert _image_url_b64(mock_create, 1) == base64.b64encode(img.read_bytes()).decode("ascii")

    @pytest.mark.asyncio
    async def test_inverted_temporary_file_removed(self, tmp_path, monkeypatch):
        """倒置路径：临时转正文件识别结束后删除。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        created: list[str] = []
        rotate = AIClient._rotate_180_file

        def _rotate_spy(image_path: str) -> str:
            path = rotate(image_path)
            created.append(path)
            return path

        monkeypatch.setattr(AIClient, "_rotate_180_file", staticmethod(_rotate_spy))
        client, mock_create = _make_client(orientation="1")
        mock_create.return_value = _make_response("桌面上有一个红色方块。")

        await client.analyze_scene(str(img))
        assert len(created) == 1
        assert not os.path.exists(created[0])

    def test_rotate_180_file_swaps_halves(self, tmp_path):
        """旋转内核：左白右黑 → 左黑右白（180° 语义）。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        rotated_path = AIClient._rotate_180_file(str(img))
        try:
            rotated = cv2.imread(rotated_path)
        finally:
            os.unlink(rotated_path)
        assert rotated[:, :16].mean() < 30
        assert rotated[:, 16:].mean() > 200

    @pytest.mark.asyncio
    async def test_rotate_failure_raises(self, tmp_path):
        """判断为倒置但图片不可读 → RuntimeError 直接抛（不做二次兜底）。"""
        img = tmp_path / "broken.jpeg"
        img.write_bytes(b"not-an-image")

        client, mock_create = _make_client(orientation="1")
        mock_create.return_value = _make_response("任意")

        with pytest.raises(RuntimeError, match="图片读取失败"):
            await client.analyze_scene(str(img))


# ─── 四图直读模式（ai_card_mode=quadrant） ───


def _image_parts(mock_create: AsyncMock) -> list[str]:
    """取多图调用全部 image_url base64 载荷（按发送顺序）。"""
    messages = mock_create.call_args.kwargs["messages"]
    parts = messages[1]["content"]
    return [part["image_url"]["url"].split(",", 1)[1] for part in parts if part.get("type") == "image_url"]


class TestQuadrantCardMode:
    """quadrant 模式：同一张卡四个正交旋转版本一次直读，无方向判断调用。"""

    @pytest.mark.asyncio
    async def test_parse_assembly_single_call_with_four_rotations(self, tmp_path):
        """任务2：仅 1 次调用（无方向判断），4 图 part + 四图装配 prompt，解析正常。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        client, mock_create = _make_client(card_mode="quadrant")
        mock_create.return_value = _make_response(
            json.dumps({"tasks": [{"seq": 1, "block_color": "红", "target_kind": "tray", "target_color": "黄"}]})
        )

        result = await client.parse_assembly(str(img))
        assert result.success is True
        assert result.executable_total == 1
        mock_create.assert_called_once()
        messages = mock_create.call_args.kwargs["messages"]
        assert messages[0]["content"] == ASSEMBLY_QUADRANT_SYSTEM
        assert len(_image_parts(mock_create)) == 4

    @pytest.mark.asyncio
    async def test_analyze_scene_uses_scene_quadrant_prompt(self, tmp_path):
        """任务1：四图场景 prompt，单次调用。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        client, mock_create = _make_client(card_mode="quadrant")
        mock_create.return_value = _make_response("桌面上有一个红色方块。")

        result = await client.analyze_scene(str(img))
        assert result.success is True
        mock_create.assert_called_once()
        messages = mock_create.call_args.kwargs["messages"]
        assert messages[0]["content"] == SCENE_QUADRANT_SYSTEM
        assert len(_image_parts(mock_create)) == 4

    def test_quadrant_parts_rotation_semantics(self, tmp_path):
        """旋转版本语义：第 1 份=原图（左白右黑），第 3 份=180°（左黑右白），
        第 2/4 份=90° 族（宽高互换）。"""
        img = tmp_path / "card.jpeg"
        _write_asymmetric_image(img)

        parts = AIClient._quadrant_parts(str(img))
        assert len(parts) == 4
        decoded = [_decode_image(b64.split(",", 1)[1]) for b64 in [p["image_url"]["url"] for p in parts]]
        assert decoded[0][:, :16].mean() > 200  # 原图左白
        assert decoded[0][:, 16:].mean() < 30
        assert decoded[2][:, :16].mean() < 30  # 180° 左黑
        assert decoded[2][:, 16:].mean() > 200
        assert decoded[1].shape[:2] == (32, 16)  # 90° 族宽高互换
        assert decoded[3].shape[:2] == (32, 16)

    @pytest.mark.asyncio
    async def test_quadrant_unreadable_image_raises(self, tmp_path):
        """图片不可读 → RuntimeError 直接抛。"""
        img = tmp_path / "broken.jpeg"
        img.write_bytes(b"not-an-image")

        client, mock_create = _make_client(card_mode="quadrant")
        mock_create.return_value = _make_response("任意")

        with pytest.raises(RuntimeError, match="图片读取失败"):
            await client.parse_assembly(str(img))

    @pytest.mark.asyncio
    async def test_thinking_disabled_sent_by_default(self, tmp_path):
        """thinking_disabled 默认开：请求带 extra_body 关思考参数。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response("0")

        await client.recognize_intent("停止")
        assert mock_create.call_args.kwargs["extra_body"] == {"thinking": {"type": "disabled"}}

    @pytest.mark.asyncio
    async def test_thinking_disabled_false_omits_extra_body(self, tmp_path):
        """显式关闭开关：请求不带 extra_body（LM Studio 等本地服务零假设）。"""
        client, mock_create = _make_client(thinking_disabled=False)
        mock_create.return_value = _make_response("0")

        await client.recognize_intent("停止")
        assert "extra_body" not in mock_create.call_args.kwargs


class TestCloudImageDownscale:
    """云端发图 1080P 压缩（带宽：四图 base64 实测 7.4MB→~1.8MB/请求）。"""

    def test_quadrant_parts_downscaled_to_1080p(self, tmp_path):
        import base64

        import cv2

        from embodied_agent.ai.client import AIClient

        big = cv2.imwrite(str(tmp_path / "card.jpeg"), np.zeros((2048, 3072, 3), dtype=np.uint8))
        assert big
        parts = AIClient._quadrant_parts(str(tmp_path / "card.jpeg"))
        assert len(parts) == 4
        total = 0
        for part in parts:
            raw = base64.b64decode(part["image_url"]["url"].split(",", 1)[1])
            image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
            assert max(image.shape[:2]) <= 1620 + 1, f"长边 {max(image.shape[:2])} 超盒"  # 旋转版本竖版 1080×1620 合法
            assert min(image.shape[:2]) <= 1080 + 1, f"短边 {min(image.shape[:2])} 超盒"
            total += len(raw)
        assert total < 2_200_000, f"四图总量 {total / 1024:.0f}KB 未达压缩目标"
