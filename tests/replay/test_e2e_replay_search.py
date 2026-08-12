"""出视野搜索恢复的回放测试（issue #341，ADR 0014 验收：两场景回放管线行为测试）。

场景（同一局内覆盖两侧）：步 1 托盘现拍与搜索首拍喂合成黑帧（模拟板/手瞬挡空检出），
搜索原地重拍命中（resolve_recovery FOLLOW）；步 2 物块现拍与搜索首拍喂黑帧，
搜索重拍命中。黑帧 = 零检出（忠实模拟「视野里什么都没有」的瞬时遮挡），
重拍帧喂该站位真实录制照——观察位 XY 补偿与检测算法全程在回路里。
跨站位遍历命中（补充站位）由 tests/agent/test_visual_search.py 的 Mock 测试覆盖；
本回放钉「触发 → 重拍恢复 → 首选位不变（=主位）→ 全流程零回归」链路。
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
import pytest_asyncio

# 复用 test_e2e_replay 的回放栈与数据集（tests/replay 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_e2e_replay import (  # noqa: E402
    DATASET,
    EXPECTED_PLACED,
    build_replay_stack,
    load_replay_pool,
)

from embodied_agent.agent.orchestrator import AgentOrchestrator  # noqa: E402

pytestmark = [
    pytest.mark.usefixtures("lm_studio_online"),  # LM Studio 探测在执行期（共享 fixture，ADR 0016）
    pytest.mark.skipif(not DATASET.is_dir(), reason="管线测试集缺失"),
]

# 池消费数：1 任务卡 + 1 建图 + 步1[黑, 黑, 托盘重拍, 物块, 复测] + 步2[托盘, 黑, 黑, 物块重拍, 复测] + 步3~6×3
EXPECTED_CAPTURES = 24

_STEP_PHOTOS = 18  # 6 步 × [托盘照, 物块照, 复测照]（录制序，本测试不重剪）


def _search_dataset(tmp_path: Path) -> Path:
    """构造自定义回放数据集：必要录制照硬链 + 4 张合成黑帧，capture_event_idx 重编号即喂图序。

    录制序每步为 [物块, 托盘, 复测]，业务新序（#188）为 [托盘, 物块, 复测]——重剪同
    test_e2e_replay；黑帧插在指定现拍位：步1 托盘现拍黑×2（现拍 + 搜索首拍），
    步2 物块现拍黑×2，重拍帧均为该站位真实录制照。
    """
    timeline = json.loads((DATASET / "timeline.json").read_text(encoding="utf-8"))
    photos = sorted(
        (p for p in timeline["photos"] if p.get("capture_event_idx") is not None),
        key=lambda p: p["capture_event_idx"],
    )
    card = photos[0]
    mapping = next(p for p in photos[1:] if p["waypoint"] == "target_area_obs")
    steps = photos[-_STEP_PHOTOS:]

    # 业务 CAPTURE 序重组（步内 [托盘, 物块, 复测]，黑帧插在指定现拍位）
    black_names = ["black_1.jpg", "black_2.jpg", "black_3.jpg", "black_4.jpg"]
    sequence = [card, mapping]
    step1 = steps[0:3]
    step2 = steps[3:6]
    # 步1：托盘现拍出视野——[黑, 黑, 托盘照, 物块照, 复测照]
    sequence += [black_names[0], black_names[1], step1[1], step1[0], step1[2]]
    # 步2：物块现拍出视野——[托盘照, 黑, 黑, 物块照, 复测照]
    sequence += [step2[1], black_names[2], black_names[3], step2[0], step2[2]]
    for i in range(6, _STEP_PHOTOS, 3):
        block, tray, retest = steps[i : i + 3]
        sequence += [tray, block, retest]
    assert len(sequence) == EXPECTED_CAPTURES

    ds = tmp_path / "search_dataset"
    (ds / "photos").mkdir(parents=True)
    entries = []
    ref_entry = dict(card)
    for idx, item in enumerate(sequence):
        if isinstance(item, str):
            # 合成黑帧：与录制照同分辨率，零检出（瞬时遮挡的忠实模拟）
            sample = cv2.imread(str(DATASET / "photos" / card["filename"]))
            cv2.imwrite(str(ds / "photos" / item), np.zeros_like(sample))
            entry = {**ref_entry, "filename": item, "waypoint": "source_area_obs", "capture_event_idx": idx}
        else:
            # tmp 与仓库可能跨盘（Win32 硬链不支持跨驱动器），复制即可
            shutil.copy(DATASET / "photos" / item["filename"], ds / "photos" / item["filename"])
            entry = {**item, "capture_event_idx": idx}
        entries.append(entry)
    (ds / "timeline.json").write_text(json.dumps({"photos": entries}, ensure_ascii=False), encoding="utf-8")
    return ds


@pytest_asyncio.fixture
async def search_stack(tmp_path):
    """全栈回放（复用 build_replay_stack）：池 = 出视野合成序列。"""
    dataset = _search_dataset(tmp_path)

    def _load_pool(vm_server):
        pool_state = load_replay_pool(vm_server, dataset)
        assert pool_state["total"] == EXPECTED_CAPTURES

    async with build_replay_stack(tmp_path, _load_pool) as stack:
        yield stack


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
        assert orch.task2_done is True, f"任务未成功完成，语音留痕: {ctx.speech.spoken}"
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
        assert vm_server.pool_index == EXPECTED_CAPTURES
