# SPDX-License-Identifier: Apache-2.0
"""任务二工作区 aggregate(issue #311)：本局唯一放置表（工包 E，issue #1814）。

覆盖：PlacementRecord 两级确认语义（confirmed 配对/attempted 只占用/复检失败不毒化）、
放置表派生（已放块排除承载 + 上层、attempted 叠放保留排除源、源块 consumed）、
承载资格（confirmed 不冒充 verified、confirm_support 升级与槽位前提、占用拒绝二叠）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.workspace import (
    AssemblyWorkspace,
    WorkspaceObject,
)
from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation

# 复用 tests/agent 的共享 Mock 群与 testkit 数据(tests/agent 目录入 sys.path)
sys.path.insert(0, str(Path(__file__).resolve().parent))
from testkit_data import FRAME_ANGLE_DEG, TRAY_PRIORS  # noqa: E402


class FailingCompensation:
    """补偿服务 failure injection:写盘永远失败(磁盘满/文件占用/断电等价物)。"""

    def __init__(self):
        self.attempts = 0

    async def apply_board_follow(self, transform, observed_anchor):
        self.attempts += 1
        raise RuntimeError("disk full")


class RecordingCompensation:
    """补偿服务 fake:记录跟随,并在写盘时刻抓取先验快照(断言提交顺序用)。"""

    def __init__(self):
        self.follows: list = []
        self.priors_at_persist: tuple | None = None
        self.workspace: AssemblyWorkspace | None = None

    async def apply_board_follow(self, transform, observed_anchor):
        # 提交顺序的关键探针:写盘发生的这一刻,内存先验必须还是旧值
        self.priors_at_persist = self.workspace.prior_positions(WorkspaceObject.tray("黄"))
        self.follows.append(transform)


def _translation(dx: float) -> BoardTransform:
    return BoardTransform(dx_m=dx, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.001)


def _observed_at(*, dx: float = 0.0) -> dict[str, SlotObservation]:
    """全板观测:六槽位于 先验 + (dx, 0) 处(整板一致平移)。英文键(board_pose seam 口径)。"""
    return {
        WorkspaceObject.tray(color).constellation_key: SlotObservation(
            x_m=xy[0] + dx, y_m=xy[1], frame_angle_deg=FRAME_ANGLE_DEG
        )
        for color, xy in TRAY_PRIORS.items()
    }


def _workspace(compensation) -> AssemblyWorkspace:
    ws = AssemblyWorkspace(compensation)
    for color, xy in TRAY_PRIORS.items():
        ws.record_mapping(WorkspaceObject.tray(color), xy, frame_angle_deg=FRAME_ANGLE_DEG)
    if isinstance(compensation, RecordingCompensation):
        compensation.workspace = ws
    return ws


class TestPlacementRecord:
    """放置结果记录:成功记位置,复检 FAILED 只记占用;配对查询回答「块放哪了」。"""

    def test_confirmed_records_pairing_and_exclusion(self):
        ws = _workspace(RecordingCompensation())
        ws.record_placement("红", "黄", (0.47, 0.40), confirmed=True)

        assert ws.placement_of("红") == "黄"
        assert ws.is_tray_occupied("黄")
        assert ws.placed_exclusions() == ((0.47, 0.40),)

    def test_failed_confirmation_records_occupation_only(self):
        """复检 FAILED:占用保护保留,但不进排除集(位置未知,写入即毒化)。"""
        ws = _workspace(RecordingCompensation())
        ws.record_placement("红", "黄", (0.47, 0.40), confirmed=False)

        assert ws.placement_of("红") == "黄"
        assert ws.is_tray_occupied("黄")
        assert ws.placed_exclusions() == ()

    def test_unplaced_block_has_no_pairing(self):
        ws = _workspace(RecordingCompensation())
        assert ws.placement_of("红") is None
        assert not ws.is_tray_occupied("黄")

    def test_reset_game_clears_everything(self):
        ws = _workspace(RecordingCompensation())
        ws.record_placement("红", "黄", (0.47, 0.40), confirmed=True)
        ws.reset_game()

        assert ws.placement_of("红") is None
        assert ws.placed_exclusions() == ()
        assert ws.mapped_count() == 0


# ─── 工包 E（issue #1814）：本局单表派生 / 承载资格 / 叠放关系 ───


def _confirmed_tray(ws: AssemblyWorkspace, block: str = "红", tray: str = "黄") -> None:
    """一条位置可信的入槽记录（等高序列复检通过后的形态）。"""
    ws.record_placement(block, tray, (0.47, 0.40), confirmed=True)


class TestPlacementTableDerivation:
    """单表派生：占用/排除/锚点清单全部从同一张 PlacementRecord 表导出。"""

    def test_placed_blocks_exclude_supports_with_upper_layer(self):
        """已被上层占用的底层不再进板观测锚点清单（顶面遮挡，S+H 层判别不可见）。"""
        ws = _workspace(RecordingCompensation())
        _confirmed_tray(ws)
        _confirmed_tray(ws, block="蓝", tray="紫")
        ws.confirm_support("红", (0.47, 0.40))
        ws.record_stack("青", "红", (0.47, 0.40), confirmed=False)  # attempted 即占用

        assert ws.placed_blocks() == (("蓝", "紫"),)

    def test_attempted_stack_keeps_exclusion_source_records(self):
        """叠放 attempted 不写位置（复检未过），也不进排除集；承载入槽位置保留。"""
        ws = _workspace(RecordingCompensation())
        _confirmed_tray(ws)
        ws.confirm_support("红", (0.47, 0.40))
        ws.record_stack("青", "红", (0.47, 0.40), confirmed=False)

        assert ws.placed_exclusions() == ((0.47, 0.40),)
        assert ws.is_block_consumed("青")
        assert ws.placement_of("青") is None  # 叠放不算入槽配对

    def test_repeat_source_block_is_consumed(self):
        """重复源拒绝：同色块二次执行在同一局被表拒绝（记录在场即消耗）。"""
        ws = _workspace(RecordingCompensation())
        _confirmed_tray(ws)

        assert ws.is_block_consumed("红")
        assert not ws.is_block_consumed("蓝")


class TestSupportQualification:
    """承载资格两级确认：位置可信 ≠ 承载可用，confirm_support 才升级。"""

    def test_confirmed_placement_alone_is_not_verified_support(self):
        """同色入槽旧口径（位置可信）不能冒充承载验证。"""
        ws = _workspace(RecordingCompensation())
        _confirmed_tray(ws)

        assert ws.support_for_color("红") is None
        assert ws.support_hint("红") == (0.47, 0.40)  # 位置仍可作 hint

    def test_confirm_support_upgrades_and_refreshes_position(self):
        """S+H 表面证据补确认后：承载资格可用、hint 刷新为现拍位置。"""
        ws = _workspace(RecordingCompensation())
        _confirmed_tray(ws)
        ws.confirm_support("红", (0.471, 0.402))

        record = ws.support_for_color("红")
        assert record is not None and record.target_color == "黄"
        assert ws.support_hint("红") == (0.471, 0.402)
        assert ws.placed_exclusions() == ((0.471, 0.402),)  # 位置随确认刷新

    def test_confirm_support_requires_tray_record(self):
        ws = _workspace(RecordingCompensation())
        with pytest.raises(ValueError, match="无入槽记录"):
            ws.confirm_support("红", (0.47, 0.40))

    def test_support_occupation_rejects_second_stack(self):
        """承载占用拒绝：attempted 即占用，复检失败也不得当空位重放。"""
        ws = _workspace(RecordingCompensation())
        _confirmed_tray(ws)
        ws.confirm_support("红", (0.47, 0.40))
        ws.record_stack("青", "红", (0.47, 0.40), confirmed=False)

        assert ws.is_support_occupied("红")
        assert not ws.is_support_occupied("蓝")

    def test_record_stack_requires_support_tray_record(self):
        ws = _workspace(RecordingCompensation())
        with pytest.raises(ValueError, match="无入槽记录"):
            ws.record_stack("青", "红", (0.47, 0.40), confirmed=True)

    def test_stack_record_keeps_support_tray_record_intact(self):
        """叠放登记不覆盖承载块自己的入槽记录（两记录分属两键，可并存）。"""
        ws = _workspace(RecordingCompensation())
        _confirmed_tray(ws)
        ws.confirm_support("红", (0.47, 0.40))
        ws.record_stack("青", "红", (0.47, 0.40), confirmed=True)

        record = ws.support_for_color("红")
        assert record is not None and record.xy_m == (0.47, 0.40)
        assert ws.placement_of("红") == "黄"
        assert ws.is_tray_occupied("黄")

        ws.reset_game()
        assert ws.support_for_color("红") is None
        assert not ws.is_support_occupied("红")
        assert not ws.is_block_consumed("青")
