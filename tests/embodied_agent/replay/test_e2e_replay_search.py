"""出视野搜索恢复的回放测试（issue #341，ADR 0014 验收：两场景回放管线行为测试）。

⚠️ 休眠中：回放用旧数据集已随 #573 退役，本用例待新数据包采集后重写
（见 conftest DATASET 注释）。

场景（同一局内覆盖两侧）：步 1 托盘现拍与搜索首拍喂合成黑帧（模拟板/手瞬挡空检出），
搜索原地重拍命中（resolve_recovery FOLLOW）；步 2 物块现拍与搜索首拍喂黑帧，
搜索重拍命中。黑帧 = 零检出（忠实模拟「视野里什么都没有」的瞬时遮挡），
重拍帧喂该站位真实录制照——观察位 XY 补偿与检测算法全程在回路里。
跨站位遍历命中（补充站位）由 tests/agent/test_visual_search.py 的 Mock 测试覆盖；
本回放钉「触发 → 重拍恢复 → 首选位不变（=主位）→ 全流程零回归」链路。
"""

from __future__ import annotations

import pytest

from embodied_agent.agent.orchestrator import AgentOrchestrator
from replay.conftest import DATASET, EXPECTED_PLACED, SEARCH_EXPECTED_CAPTURES

pytestmark = [
    pytest.mark.usefixtures("lm_studio_online"),  # LM Studio 探测在执行期（共享 fixture，ADR 0016）
    pytest.mark.skipif(not DATASET.is_dir(), reason="管线测试集缺失"),
]


class TestE2EReplaySearchRecovery:
    @pytest.mark.asyncio
    @pytest.mark.timeout(180)  # e2e 豁免同 test_e2e_replay（真实 LM 解析 + 全链路检测）
    async def test_out_of_view_recovery_both_sides(self, search_stack):
        """板出视野（步1）+ 块出视野（步2）均搜索重拍恢复：6 块全放、零失败播报、池全消费。"""
        ctx = search_stack["ctx"]
        vm_server = search_stack["vm_server"]
        arm_state = search_stack["arm_state"]

        orch = AgentOrchestrator(ctx)
        await orch.handle_text_command("开始任务二")
        assert orch._current_task is not None
        await orch._current_task

        # ── 任务成功 + 6 块全放（搜索恢复后无一步缺失） ──
        assert "task2" in orch._done, f"任务未成功完成，语音留痕: {ctx.speech.spoken}"
        await ctx.announcer.wait_idle()  # 播报经 Announcer 异步串行播出（issue #340）
        assert all(ctx.workspace.placement_of(block) == tray for block, tray in EXPECTED_PLACED.items())
        assert len(ctx.workspace.placed_exclusions()) == 6

        # ── 语音零变化且零失败播报：恢复在「缺失/识别失败」之前完成 ──
        assert not any("方块缺失" in text for text in ctx.speech.spoken)
        assert not any("托盘识别失败" in text for text in ctx.speech.spoken)
        assert not any("放置异常" in text for text in ctx.speech.spoken)

        # ── 抓放计数与池全消费（搜索路径恰好多吃 4 帧黑帧，无漂移） ──
        commands = [entry["command"] for entry in arm_state.command_log]
        assert commands.count("GRIP") == 6
        assert commands.count("RELEASE") == 12
        assert vm_server.pool_index == SEARCH_EXPECTED_CAPTURES
