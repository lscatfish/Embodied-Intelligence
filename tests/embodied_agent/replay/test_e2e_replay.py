"""端到端回放测试（issue #175/#176）：真实业务全链路回放第 4 包任务 2。

⚠️ 休眠中：回放用旧 pack4 数据集已随 #573 退役（检测回归照片资产仍保留在
pack4_task2/），本用例待新数据包采集后重写（见 conftest DATASET 注释）；下文的
照片计数/事件序基准均为旧 pack4 录制当次事实，仅作重写参照。

整条管线的 tracer bullet：
- 真实业务代码：AgentOrchestrator 文本注入 "开始任务二" → judge_intent（真实 AI）
  → AssemblyTaskRunner（拍任务卡 → 真实 LM Studio 解析 → 3 点采样建图 → 6 步抓放复测）；
- 真实 TCP 客户端：VmClient / RobotClient ↔ 两个编程式拉起的冒烟服务；
- VM 冒烟（backend="opencv"，仅 CAPTURE）：load_replay_pool 装载 tests/embodied_agent/data/pack4_task2/
  的 55 张录制照片，按时间线事件序喂图（建图去重剔除 12 张、一图多色再剔除 20 张、
  单站位建档（#341）再剔除 3 张、按 #188 新序重剪，实际消费 20 次 CAPTURE）；颜色查询回 ERROR，
  视觉检测全走业务自己的 OpenCVDetectBackend（测试集标定：homography 用途文件夹 +
  颜色档案）——视觉算法在回路里；
- aubo 冒烟：ArmState 初始位姿 = 测试集 waypoints.json 的 home，指令环形日志留证。

录制当次的关键事实（timeline.json 提取，作为断言基准）：
- CAPTURE_POSITIONS=3（含 source/target_area_left+right 采样照）；
- AI 解析出 6 步：橙→绿, 绿→黄, 红→紫, 紫→红, 黄→蓝, 蓝→橙；
- CAPTURE 总数 55 = 1（任务卡）+ 36（6 色 × 双区 3 点位建图）+ 18（6 步 × 找块/找盘/复测）。

拍摄路径换序（issue #188）后业务 CAPTURE 事件序变为：任务卡 → 建图段 →
每步 [托盘照, 物块照, 复测照]；录制顺序是 [物块照, 托盘照, 复测照]，装载回放池时
按新序列重剪（load_replay_pool 的 order 参数），照片内容不变、仅喂图顺序换序。
复检升级为块落槽验证（issue #273）后每步复测只拍一帧：首帧检出块即定结论
（仅块未检出时才补拍复核帧，本回放正常路径不触发），#193 双帧喂图随之退役。
站位外循环 + 一图多色建图（issue #208）后建图段每站位只拍一张：每区 obs+left 两张
（right 被 #187 去重），共 4 张——按业务站位序取各站位首张录制照，其余 20 张
"每色每站位一张"的冗余录制照经 load_replay_pool 的 drop_filenames 剔除
（录制场景同站位各照内容静态等价，单张喂多色检测即忠实回放）。
单站位槽侧建档（issue #341，ADR 0014）后建图段只剩目标区主观察位一帧：源区两张 +
目标 left 共 3 张录制照随之剔除，块侧不建图、槽侧一帧六槽。
"""

from __future__ import annotations

import pytest

from embodied_agent.agent.orchestrator import AgentOrchestrator
from replay.conftest import DATASET, EXPECTED_CAPTURES, EXPECTED_PLACED

pytestmark = [
    pytest.mark.usefixtures("lm_studio_online"),  # LM Studio 探测在执行期（共享 fixture，ADR 0016）
    pytest.mark.skipif(not DATASET.is_dir(), reason="管线测试集缺失"),
]


class TestE2EReplayPack4Task2:
    @pytest.mark.asyncio
    # e2e 特例（仓规单测试 <5s/硬上限 120s 的正当豁免）：真实 LM Studio 跑意图判断 +
    # 任务卡多模态解析（思考型 2B 模型，实测当次解析 ~12s），叠加 29 次 CAPTURE 与
    # 23 张真实照片的 OpenCV 检测，整链路必然超过 5s；放宽到 180s 覆盖模型冷启动抖动。
    @pytest.mark.timeout(180)
    async def test_full_replay_six_blocks_into_trays(self, replay_stack):
        """文本注入"开始任务二"，回放第 4 包全流程：6 个方块按序入托盘。"""
        ctx = replay_stack["ctx"]
        vm_server = replay_stack["vm_server"]
        arm_state = replay_stack["arm_state"]

        orch = AgentOrchestrator(ctx)
        await orch.handle_text_command("开始任务二")
        assert orch._current_task is not None, "文本注入未触发任务（意图判断未命中 task2）"
        await orch._current_task

        # ── 任务返回成功 ──
        assert "task2" in orch._done, f"任务未成功完成，语音留痕: {ctx.speech.spoken}"
        await ctx.announcer.wait_idle()  # 播报经 Announcer 异步串行播出（issue #340）

        # ── workspace.placement_of：6 个方块→托盘映射，与录制当次 AI 解析一致 ──
        assert all(ctx.workspace.placement_of(block) == tray for block, tray in EXPECTED_PLACED.items())
        assert len(ctx.workspace.placed_exclusions()) == 6

        # ── 复测全部通过（无"放置异常"播报） ──
        assert not any("放置异常" in text for text in ctx.speech.spoken)

        # ── aubo 冒烟指令日志：GRIP×6、RELEASE×12（release() 双发兜底，每次调用发 2 条，issue #207）──
        commands = [entry["command"] for entry in arm_state.command_log]
        assert commands.count("GRIP") == 6
        assert commands.count("RELEASE") == 12

        # ── VM 回放池：20 条按新序（任务卡→建图 1 张一图六槽→每步[托盘,物块,复测]）全部消费 ──
        assert vm_server.pool_index > 10
        assert vm_server.pool_index == EXPECTED_CAPTURES

        # ── 关键中间事件：任务卡照片被拍摄且 AI parse_assembly 被调用 ──
        evidence_files = [f.name for f in replay_stack["evidence_dir"].glob("*")]
        assert any(name.startswith("taskcard2_") for name in evidence_files)  # 任务卡照片落盘
        assert any(name.startswith("ai_raw_assembly_") for name in evidence_files)  # parse_assembly 原始响应
        assert any(name.startswith("assembly_") for name in evidence_files)  # 解析出的指令 JSON
        assert any(name.startswith("report_task2_") for name in evidence_files)  # 完成报告

        # ── 总起句 + 步首预告（issue #340）：总起恰好一句含"共 6 步"；
        # 分句每步恰好一次、按任务序完整覆盖 6 条指令（任务书"复述指令内容"）──
        opening = [s for s in ctx.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 6 步。"]
        previews = [s for s in ctx.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            f"第{seq}步，把{block}方块放到{tray}托盘上。"
            for seq, (block, tray) in enumerate(EXPECTED_PLACED.items(), start=1)
        ]
