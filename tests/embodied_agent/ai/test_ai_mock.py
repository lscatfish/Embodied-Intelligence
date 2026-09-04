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
from embodied_agent.ai.models import (
    DEFAULT_ASSEMBLY_RULE_PROFILE,
    AssemblyResult,
    AssemblyRuleProfile,
    AssemblyTask,
    IntentResult,
    SceneResult,
)
from embodied_agent.ai.prompts import ASSEMBLY_IMAGE_SYSTEM, ASSEMBLY_TEXT_SYSTEM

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


def _task(seq: int, block_color: str = "红", kind: str = "tray", target_color: str = "黄") -> dict:
    """构造新契约单步 JSON。"""
    return {"seq": seq, "block_color": block_color, "target_kind": kind, "target_color": target_color}


def _payload(*tasks: dict) -> str:
    """把任务步骤序列化为模型响应文本。"""
    return json.dumps({"tasks": list(tasks)}, ensure_ascii=False)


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


# ─── 任务卡二 Prompt 契约 ───


class TestAssemblyPrompt:
    """任务卡二 Prompt（issue #1338 §一）：扁平四字段，退役固定数量/六色/固定叠放。"""

    def test_image_prompt_flat_four_fields(self):
        """图片 Prompt 描述 seq/block_color/target_kind/target_color 四字段。"""
        assert "seq" in ASSEMBLY_IMAGE_SYSTEM
        assert "block_color" in ASSEMBLY_IMAGE_SYSTEM
        assert "target_kind" in ASSEMBLY_IMAGE_SYSTEM
        assert "target_color" in ASSEMBLY_IMAGE_SYSTEM
        assert "tray" in ASSEMBLY_IMAGE_SYSTEM
        assert "block" in ASSEMBLY_IMAGE_SYSTEM

    def test_text_prompt_flat_four_fields(self):
        """文本 Prompt 描述同样的扁平四字段契约。"""
        assert "seq" in ASSEMBLY_TEXT_SYSTEM
        assert "block_color" in ASSEMBLY_TEXT_SYSTEM
        assert "target_kind" in ASSEMBLY_TEXT_SYSTEM
        assert "target_color" in ASSEMBLY_TEXT_SYSTEM

    @pytest.mark.parametrize("prompt", [ASSEMBLY_IMAGE_SYSTEM, ASSEMBLY_TEXT_SYSTEM])
    def test_prompt_retired_old_rules(self, prompt):
        """旧规则退役：不再出现六色限制、固定 4/6 条、最后一步叠放与固定组合。"""
        assert "颜色仅限" not in prompt
        assert "4 条" not in prompt and "6 条" not in prompt
        assert "最后一步" not in prompt

    @pytest.mark.parametrize("prompt", [ASSEMBLY_IMAGE_SYSTEM, ASSEMBLY_TEXT_SYSTEM])
    def test_prompt_only_output_json(self, prompt):
        """只输出 JSON、不输出解释；不允许实例 ID/坐标/高度/总数/嵌套对象。"""
        assert "只输出 JSON" in prompt
        assert "实例 ID" in prompt
        assert "坐标" in prompt
        assert "高度" in prompt
        assert "嵌套对象" in prompt

    @pytest.mark.parametrize("prompt", [ASSEMBLY_IMAGE_SYSTEM, ASSEMBLY_TEXT_SYSTEM])
    def test_prompt_target_kind_required(self, prompt):
        """target_kind 必填且明确 tray/block 语义。"""
        assert "必填" in prompt
        assert "放入托盘槽" in prompt
        assert "叠放到承载方块" in prompt


# ─── 装配指令解析（新契约） ───


class TestParseAssembly:
    """parse_assembly_json（issue #1338）：扁平四字段归一化 + 局部解析容错。"""

    # ── 基础归一化 ──

    def test_parse_5_plus_0(self):
        """5+0：五条全入槽，全部可执行。"""
        tasks = [_task(i + 1, "红", "tray", "黄") for i in range(5)]
        r = AIClient.parse_assembly_json(_payload(*tasks))
        assert r.success
        assert r.card_total == 5
        assert r.executable_total == 5
        assert r.unresolved_total == 0
        assert len(r.tasks) == 5
        assert r.tasks[0].target_kind == "tray"
        assert r.tasks[0].seq == 1

    def test_parse_6_plus_0(self):
        """6+0：六条全入槽。"""
        tasks = [_task(i + 1, "红", "tray", "黄") for i in range(6)]
        r = AIClient.parse_assembly_json(_payload(*tasks))
        assert r.success
        assert r.card_total == 6
        assert r.executable_total == 6

    def test_parse_5_plus_1(self):
        """5+1：五条入槽 + 末条叠放（target_kind=block）。"""
        tasks = [_task(i + 1, "红", "tray", "黄") for i in range(5)]
        tasks.append(_task(6, "蓝", "block", "红"))
        r = AIClient.parse_assembly_json(_payload(*tasks))
        assert r.success
        assert r.card_total == 6
        assert r.executable_total == 6
        assert r.tasks[-1].target_kind == "block"
        assert r.tasks[-1].block_color == "蓝"
        assert r.tasks[-1].target_color == "红"

    def test_parse_future_count_7_plus_2(self):
        """未来数量（7+2）：不固定步数，字段完整即可归一化。"""
        tasks = [_task(i + 1, "红", "tray", "黄") for i in range(7)]
        tasks.extend(_task(i + 1, "蓝", "block", "红") for i in range(7, 9))
        r = AIClient.parse_assembly_json(_payload(*tasks))
        assert r.success
        assert r.card_total == 9
        assert r.executable_total == 9
        assert [t.target_kind for t in r.tasks[7:]] == ["block", "block"]

    def test_colors_normalized_to_canonical_zh(self):
        """颜色归一化复用 robot_protocol.colors.to_zh：红色/橙/RED 等自然表达统一为中文标准色。"""
        tasks = [
            _task(1, "红色", "tray", "橙"),
            _task(2, "RED", "tray", "red"),
            _task(3, "青", "tray", "粉"),
        ]
        r = AIClient.parse_assembly_json(_payload(*tasks))
        assert r.success
        assert [t.block_color for t in r.tasks] == ["红", "红", "青"]
        assert [t.target_color for t in r.tasks] == ["橙", "红", "粉"]

    def test_unknown_color_goes_unresolved(self):
        """未知颜色不猜近似值：整步进入 unresolved，不静默丢其它步。"""
        tasks = [_task(1, "红", "tray", "黄"), _task(2, "白", "tray", "黄"), _task(3, "蓝", "tray", "绿")]
        r = AIClient.parse_assembly_json(_payload(*tasks))
        assert r.success
        assert r.executable_total == 2
        assert r.unresolved_total == 1
        assert r.tasks[0].seq == 1
        assert r.tasks[1].seq == 3

    # ── target_kind 校验 ──

    def test_target_kind_accepts_tray_block_and_equivalents(self):
        """target_kind 只接受 tray/block 及 Prompt 规定中英文等价词。"""
        cases = [("tray", "tray"), ("TRAY", "tray"), ("托盘", "tray"), ("托盘槽", "tray"), ("入槽", "tray")]
        for raw, expect in cases:
            r = AIClient.parse_assembly_json(_payload(_task(1, "红", raw, "黄")))
            assert r.success, raw
            assert r.tasks[0].target_kind == expect, raw
        for raw in ("block", "BLOCK", "方块", "叠放", "承载方块"):
            r = AIClient.parse_assembly_json(_payload(_task(1, "蓝", raw, "红")))
            assert r.success, raw
            assert r.tasks[0].target_kind == "block", raw

    def test_target_kind_invalid_goes_unresolved(self):
        """target_kind 非法值 → unresolved，不猜叠放。"""
        r = AIClient.parse_assembly_json(_payload(_task(1, "红", "放到别处", "黄"), _task(2, "绿", "tray", "红")))
        assert r.success
        assert r.executable_total == 1
        assert r.unresolved_total == 1
        assert "target_kind 非法" in r.unresolved_steps[0].reason

    def test_target_kind_missing_goes_unresolved(self):
        """缺 target_kind → 该步 unresolved，不用缺省值补 tray。"""
        item = {"seq": 1, "block_color": "红", "target_color": "黄"}
        r = AIClient.parse_assembly_json(json.dumps({"tasks": [item]}, ensure_ascii=False))
        assert not r.success
        assert r.unresolved_total == 1
        assert "缺字段 target_kind" in r.unresolved_steps[0].reason

    # ── 序号归一化 ──

    def test_seq_missing_renumbered_with_issue(self):
        """缺 seq：按数组顺序生成规范序号，raw_seq 为 None，issues 记录。"""
        r = AIClient.parse_assembly_json(
            _payload({"block_color": "红", "target_kind": "tray", "target_color": "黄"}, _task(2, "绿", "tray", "红"))
        )
        assert r.success
        assert [t.seq for t in r.tasks] == [1, 2]
        assert r.tasks[0].raw_seq is None
        assert any("缺失 seq" in issue for issue in r.issues)

    def test_seq_duplicate_renumbered_with_issue(self):
        """重复 seq：按数组顺序修正，原值写入 raw_seq 与 issues。"""
        r = AIClient.parse_assembly_json(_payload(_task(1, "红", "tray", "黄"), _task(1, "绿", "tray", "红")))
        assert r.success
        assert [t.seq for t in r.tasks] == [1, 2]
        assert r.tasks[1].raw_seq == 1
        assert any("重复" not in issue and "不符" in issue for issue in r.issues)

    def test_seq_skip_renumbered_with_issue(self):
        """跳号（1、3）：第二项改为数组序号 2，原始 3 进 raw_seq 与 issues。"""
        r = AIClient.parse_assembly_json(_payload(_task(1, "红", "tray", "黄"), _task(3, "绿", "tray", "红")))
        assert r.success
        assert [t.seq for t in r.tasks] == [1, 2]
        assert r.tasks[1].raw_seq == 3
        assert any("为 3" in issue for issue in r.issues)

    def test_seq_numeric_string_accepted(self):
        """数字字符串 seq 直接接受，不改写（5+0 现行赛制组合，issues 无序号与组合告警）。"""
        r = AIClient.parse_assembly_json(
            _payload(
                {"seq": "1", "block_color": "红", "target_kind": "tray", "target_color": "黄"},
                *(_task(i, "红", "tray", "黄") for i in range(2, 6)),
            )
        )
        assert r.success
        assert r.tasks[0].seq == 1
        assert r.tasks[0].raw_seq == "1"
        assert r.issues == ()

    def test_seq_non_numeric_goes_unresolved(self):
        """非数字 seq 无法处理 → 该步 unresolved，保留原因。"""
        r = AIClient.parse_assembly_json(
            _payload({"seq": "第一", "block_color": "红", "target_kind": "tray", "target_color": "黄"})
        )
        assert not r.success
        assert r.unresolved_total == 1
        assert "无法处理" in r.unresolved_steps[0].reason

    # ── 局部解析容错 ──

    def test_single_step_unresolved_keeps_others(self):
        """单步缺字段进 unresolved，其余完整步骤保留，不连坐整卡。"""
        r = AIClient.parse_assembly_json(
            _payload(
                _task(1, "红", "tray", "黄"),
                {"seq": 2, "block_color": "绿"},  # 缺 target_kind/target_color
                _task(3, "蓝", "block", "红"),
            )
        )
        assert r.success
        assert r.executable_total == 2
        assert r.unresolved_total == 1
        assert [t.seq for t in r.tasks] == [1, 3]
        step = r.unresolved_steps[0]
        assert step.array_index == 1
        assert step.raw["seq"] == 2
        assert "缺字段 target_kind" in step.reason

    def test_unresolved_keeps_raw_fields_and_reason(self):
        """unresolved 步骤保留原始字段（只读副本）与问题原因。"""
        raw_item = {"seq": 2, "block_color": "白", "target_kind": "tray", "target_color": "黄"}
        r = AIClient.parse_assembly_json(_payload(_task(1, "红", "tray", "黄"), raw_item))
        assert r.success
        step = r.unresolved_steps[0]
        assert step.array_index == 1
        assert step.raw_seq == 2
        assert step.raw["block_color"] == "白"
        assert step.raw["target_kind"] == "tray"
        assert "颜色无效 block_color" in step.reason

    def test_empty_tasks_list_fails(self):
        """空 tasks 数组 → 整体失败。"""
        r = AIClient.parse_assembly_json(json.dumps({"tasks": []}))
        assert not r.success
        assert "无任何可执行步骤" in r.error
        assert r.card_total == 0

    def test_zero_complete_steps_fails(self):
        """零完整步骤（全部 unresolved）→ 整体失败，但保留未决信息。"""
        r = AIClient.parse_assembly_json(
            _payload(
                {"seq": 1, "block_color": "红", "target_color": "黄"},
                {"seq": 2, "block_color": "白", "target_kind": "tray", "target_color": "黄"},
            )
        )
        assert not r.success
        assert "无任何可执行步骤" in r.error
        assert r.unresolved_total == 2
        assert r.card_total == 2

    # ── 顶层失败 ──

    def test_no_json_braces_fails(self):
        """回复不含花括号 → 无有效 JSON。"""
        r = AIClient.parse_assembly_json("抱歉，我无法识别图片内容。")
        assert not r.success
        assert "无有效 JSON" in r.error

    def test_malformed_json_fails(self):
        """非法 JSON → 结构化错误，不崩溃。"""
        r = AIClient.parse_assembly_json("这是一段没有JSON的废话 {invalid json!!!")
        assert not r.success
        assert r.error != ""
        assert r.tasks == []

    def test_non_object_top_level_fails(self):
        """顶层 JSON 数组（非对象）→ 整体失败。"""
        r = AIClient.parse_assembly_json('[{"seq": 1, "block_color": "红"}]')
        assert not r.success

    def test_missing_tasks_key_fails(self):
        """顶层对象缺 tasks 数组 → 整体失败。"""
        r = AIClient.parse_assembly_json('{"seq": 1, "block_color": "红"}')
        assert not r.success
        assert "缺少 tasks 数组" in r.error

    def test_error_field_passthrough(self):
        """模型报"无法识别" → 透传错误。"""
        r = AIClient.parse_assembly_json('{"tasks":[],"error":"图片模糊无法识别"}')
        assert not r.success
        assert "图片模糊无法识别" in r.error

    # ── 旧结构拒绝 ──

    def test_old_structure_tray_tasks_rejected(self):
        """tray_tasks 旧结构 → 整体拒绝，不转换。"""
        r = AIClient.parse_assembly_json('{"tray_tasks":[{"seq":1,"block_color":"红"}]}')
        assert not r.success
        assert "旧结构" in r.error

    def test_old_structure_stack_tasks_rejected(self):
        """stack_tasks 旧结构 → 整体拒绝。"""
        r = AIClient.parse_assembly_json('{"stack_tasks":[{"seq":1,"block_color":"红","target_color":"黄"}]}')
        assert not r.success
        assert "旧结构" in r.error

    def test_old_structure_groups_rejected(self):
        """groups 旧结构 → 整体拒绝。"""
        r = AIClient.parse_assembly_json('{"groups":[["红","黄"]]}')
        assert not r.success
        assert "旧结构" in r.error

    def test_old_two_field_tasks_rejected(self):
        """只有 block_color/target_color 的旧两字段任务 → 按新契约不匹配进 unresolved。"""
        r = AIClient.parse_assembly_json('{"tasks":[{"seq":1,"block_color":"红","target_color":"黄"}]}')
        assert not r.success
        assert r.unresolved_total == 1
        assert "缺字段 target_kind" in r.unresolved_steps[0].reason

    # ── 原始响应与包裹文字 ──

    def test_raw_preserved(self):
        """原始模型响应始终保存为证据。"""
        content = _payload(_task(1, "红", "tray", "黄"))
        r = AIClient.parse_assembly_json(content)
        assert r.raw == content

    def test_markdown_code_block_extracted(self):
        """容忍 Markdown 代码块包裹。"""
        content = "好的，解析结果如下：\n```json\n" + _payload(_task(1, "红", "tray", "黄")) + "\n```\n"
        r = AIClient.parse_assembly_json(content)
        assert r.success
        assert r.card_total == 1
        assert r.raw == content

    def test_wrapped_text_extracted(self):
        """少量包裹文字不影响 JSON 提取。"""
        content = "以下是指令：\n" + _payload(_task(1, "红", "tray", "黄")) + "\n请查收。"
        r = AIClient.parse_assembly_json(content)
        assert r.success
        assert r.card_total == 1

    def test_model_provided_stats_not_used(self):
        """模型额外返回组合统计 → 只作旁路信息，不影响步骤解析。"""
        content = json.dumps(
            {"tasks": [_task(1, "红", "tray", "黄"), _task(2, "绿", "tray", "红")], "total_steps": 2, "组合": "2入槽"},
            ensure_ascii=False,
        )
        r = AIClient.parse_assembly_json(content)
        assert r.success
        assert r.card_total == 2
        assert len(r.tasks) == 2

    # ── 可配置 AssemblyRuleProfile（#1338 W5/#1368）──

    def test_default_profile_allows_current_competition_combos(self):
        """默认 profile（现行赛制）：5+0/5+1/6+0 组合校验通过，无组合告警。"""
        for tray_count, block_count in ((5, 0), (5, 1), (6, 0)):
            tasks = [_task(i + 1, "红", "tray", "黄") for i in range(tray_count)]
            tasks.extend(_task(i + 1, "蓝", "block", "红") for i in range(tray_count, tray_count + block_count))
            r = AIClient.parse_assembly_json(_payload(*tasks))
            assert r.success, (tray_count, block_count)
            assert r.rule_profile == "现行赛制"
            assert not any("组合(" in issue for issue in r.issues)

    def test_default_profile_warns_on_off_competition_combo(self):
        """默认 profile：7+2 超出现行赛制组合 → 组合告警进 issues，但不拒绝、不改计数。"""
        tasks = [_task(i + 1, "红", "tray", "黄") for i in range(7)]
        tasks.extend(_task(i + 1, "蓝", "block", "红") for i in range(7, 9))
        r = AIClient.parse_assembly_json(_payload(*tasks))
        assert r.success  # 通用解析器不拒绝任意步数
        assert r.card_total == 9
        assert r.executable_total == 9
        assert any("组合(" in issue and "现行赛制" in issue for issue in r.issues)

    def test_custom_profile_changes_validation(self):
        """自定义 profile：合法组合集变化，解析行为随配置变化。"""
        custom = AssemblyRuleProfile(name="测试赛制", allowed_combinations=((2, 0), (1, 1)))
        # 2+0 在自定义集内 → 无告警
        two = [_task(i + 1, "红", "tray", "黄") for i in range(2)]
        r2 = AIClient.parse_assembly_json(_payload(*two), profile=custom)
        assert r2.success
        assert r2.rule_profile == "测试赛制"
        assert not any("组合(" in issue for issue in r2.issues)
        # 同一 2+0 在默认集内 → 有告警（对比：默认集只含 5+1/5+0/6+0）
        r2_default = AIClient.parse_assembly_json(_payload(*two))
        assert any("组合(" in issue for issue in r2_default.issues)
        # 5+0 在自定义集内告警、在默认集内无告警
        five = [_task(i + 1, "红", "tray", "黄") for i in range(5)]
        r5 = AIClient.parse_assembly_json(_payload(*five), profile=custom)
        assert any("组合(" in issue for issue in r5.issues)
        r5_default = AIClient.parse_assembly_json(_payload(*five))
        assert not any("组合(" in issue for issue in r5_default.issues)

    def test_rule_profile_validate_direct(self):
        """AssemblyRuleProfile.validate 直测：命中返回 None，未命中返回中文提示。"""
        profile = DEFAULT_ASSEMBLY_RULE_PROFILE
        assert profile.validate(tray_total=5, block_total=1) is None
        assert profile.validate(tray_total=5, block_total=0) is None
        assert profile.validate(tray_total=6, block_total=0) is None
        message = profile.validate(tray_total=3, block_total=2)
        assert message is not None
        assert "tray=3" in message and "block=2" in message
        assert "现行赛制" in message

    def test_rule_profile_recorded_on_failed_parse(self):
        """解析失败路径同样记录所消费的 profile（报告字段完整）。"""
        r = AIClient.parse_assembly_json("不是 JSON")
        assert not r.success
        assert r.rule_profile == "现行赛制"

    # ── total 兼容别名 ──

    def test_total_alias_equals_card_total(self):
        """total 为 card_total 的只读别名，不出现两个不同总数。"""
        tasks = [
            _task(1, "红", "tray", "黄"),
            {"seq": 2, "block_color": "白", "target_kind": "tray", "target_color": "黄"},
        ]
        r = AIClient.parse_assembly_json(_payload(*tasks))
        assert r.total == r.card_total == 2
        assert r.executable_total == 1

    # ── 异步链路（mock 大模型） ──

    @pytest.mark.asyncio
    async def test_valid_assembly_response(self, tmp_path):
        """正常 JSON 响应 → 返回带 tasks 的 AssemblyResult（图片链路）。"""
        img = tmp_path / "task2.jpeg"
        img.write_bytes(b"\xff\xd8\xff\xe0fake-jpeg")

        ai_json = _payload(_task(1, "红", "tray", "黄"), _task(2, "绿", "tray", "红"), _task(3, "蓝", "tray", "绿"))
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(f"解析结果如下：\n{ai_json}")

        result = await client.parse_assembly(str(img))
        assert isinstance(result, AssemblyResult)
        assert result.success is True
        assert result.card_total == 3
        assert result.tasks[0] == AssemblyTask(
            seq=1, block_color="红", target_kind="tray", target_color="黄", raw_seq=1
        )

    @pytest.mark.asyncio
    async def test_valid_assembly_text_response(self, tmp_path):
        """语音/文本链路：parse_assembly_text 走新 Prompt 与统一解析。"""
        client, mock_create = _make_client()
        mock_create.return_value = _make_response(_payload(_task(1, "红", "tray", "黄")))

        result = await client.parse_assembly_text("把红方块放到黄托盘上")
        assert result.success is True
        assert result.card_total == 1
        assert result.tasks[0].target_kind == "tray"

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
