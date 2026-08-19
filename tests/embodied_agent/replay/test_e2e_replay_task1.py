"""端到端回放测试（issue #191）：真实业务全链路回放第 2 包任务 1（场景识别）。

整条管线的 tracer bullet（结构照 test_e2e_replay.py 的任务 2 回放）：
- 真实业务代码：AgentOrchestrator 文本注入 "开始任务一" → judge_intent（真实 AI）
  → SceneRecognitionTask（scene_obs 拍任务卡 1 → 真实 LM Studio analyze_scene → 语音播报场景描述）；
- 真实 TCP 客户端：VmClient / RobotClient ↔ 两个编程式拉起的冒烟服务；
- VM 冒烟（backend="opencv"，仅 CAPTURE）：load_replay_pool 装载 tests/embodied_agent/data/pack2_task1/
  的 1 张录制照片（任务 1 全程只拍一次任务卡，不跑视觉检测）；
- aubo 冒烟：ArmState 初始位姿 = 测试集 waypoints.json 的 home，指令环形日志留证。

录制当次的关键事实（timeline.json 提取，作为断言基准）：
- CAPTURE 总数 1（scene_obs 点位的任务卡 1 照片）；
- AI analyze_scene 产出场景描述并播报（录制当次："一张纸上放着一个咖啡杯、一盒薄荷糖、
  一本笔记本、一个鼠标、一个日历和一支笔。"），证据落盘 taskcard1_* / ai_raw_scene_* / report_task1_*。
"""

from __future__ import annotations

import json

import pytest

from embodied_agent.agent.orchestrator import AgentOrchestrator
from replay.conftest import TASK1_DATASET, TASK1_EXPECTED_CAPTURES

pytestmark = [
    pytest.mark.usefixtures("lm_studio_online"),  # LM Studio 探测在执行期（共享 fixture，ADR 0016）
    pytest.mark.skipif(not TASK1_DATASET.is_dir(), reason="管线测试集缺失"),
]


class TestE2EReplayPack2Task1:
    @pytest.mark.asyncio
    # e2e 特例（仓规单测试 <5s/硬上限 120s 的正当豁免）：真实 LM Studio 跑意图判断 +
    # 场景多模态解析（录制当次 analyze_scene ~4s、intent ~8s），叠加真实照片读写，
    # 整链路必然超过 5s；放宽到 120s 覆盖模型冷启动抖动。
    @pytest.mark.timeout(120)
    async def test_full_replay_scene_recognition(self, task1_stack):
        """文本注入"开始任务一"，回放第 2 包任务 1：拍任务卡 → AI 场景识别 → 播报。"""
        ctx = task1_stack["ctx"]
        vm_server = task1_stack["vm_server"]
        arm_state = task1_stack["arm_state"]

        orch = AgentOrchestrator(ctx)
        await orch.handle_text_command("开始任务一")
        assert orch._current_task is not None, "文本注入未触发任务（意图判断未命中 task1）"
        await orch._current_task

        # ── 任务返回成功 ──
        assert "task1" in orch._done, f"任务未成功完成，语音留痕: {ctx.speech.spoken}"
        await ctx.announcer.wait_idle()  # 播报经 Announcer 异步串行播出（issue #340）

        # ── 场景描述生成并播报：唯一一次 speak 即场景描述（非文件播报） ──
        assert len(ctx.speech.spoken) == 1, f"应只播报一次场景描述，实际: {ctx.speech.spoken}"
        description = ctx.speech.spoken[0]
        assert len(description) >= 8, f"场景描述过短，疑似空结果: {description!r}"

        # ── VM 回放池：1 张任务卡照片被消费 ──
        assert vm_server.pool_index == TASK1_EXPECTED_CAPTURES

        # ── aubo 冒烟指令日志：开灯拍照 → 关灯 → 回原点；无抓放 ──
        commands = [entry["command"] for entry in arm_state.command_log]
        assert commands.count("LIGHT_ON") == 1
        assert commands.count("LIGHT_OFF") == 1
        # 回原点改走 home 命名点位（MOVEJ），HOME 命令已下线（issue #212）
        assert commands.count("HOME") == 0
        assert commands[-1].startswith("MOVEJ")
        assert commands.count("GRIP") == 0

        # ── 证据落盘：任务卡照片 + AI 原始响应 + 完成报告 ──
        evidence_files = [f.name for f in task1_stack["evidence_dir"].glob("*")]
        assert any(name.startswith("taskcard1_") for name in evidence_files)  # 任务卡照片落盘
        assert any(name.startswith("ai_raw_scene_") for name in evidence_files)  # analyze_scene 原始响应
        assert any(name.startswith("report_task1_") for name in evidence_files)  # 完成报告

        # ── 报告内容：成功 + 描述与播报一致 ──
        report_path = next(task1_stack["evidence_dir"].glob("report_task1_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["success"] is True
        assert report["description"] == description
