# SPDX-License-Identifier: Apache-2.0
"""任务二工作区 aggregate(issue #311):板跟随提交顺序的 failure injection。

验收口径(先红后绿):
- 补偿持久化失败 → 内存建图先验不发布(两边一致停在旧世界,无半同步);
- 持久化成功 → 先验更新发生在写盘之后(顺序可断言,不允许先改内存再写盘);
- 裁决中止路径(误识别现形)→ 不提交、先验不动、补偿不跟随。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.workspace import (
    AssemblyWorkspace,
    BoardAbortReason,
    BoardFollowAction,
    BoardFollowTrigger,
    WorkspaceObject,
)
from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation
from embodied_agent.vision.models import TrayObject

# 复用 tests/agent 的共享 Mock 群(tests/agent 目录入 sys.path)
sys.path.insert(0, str(Path(__file__).resolve().parent))

# 六槽整板建图先验:2 行 × 3 列,槽距 85mm,框角建档 5°(与 test_board_follow 同真值)
_TRAY_PRIORS = {
    "红": (0.30, 0.40),
    "橙": (0.385, 0.40),
    "黄": (0.47, 0.40),
    "绿": (0.30, 0.485),
    "蓝": (0.385, 0.485),
    "紫": (0.47, 0.485),
}
_FRAME_ANGLE = 5.0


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
            x_m=xy[0] + dx, y_m=xy[1], frame_angle_deg=_FRAME_ANGLE
        )
        for color, xy in _TRAY_PRIORS.items()
    }


def _workspace(compensation) -> AssemblyWorkspace:
    ws = AssemblyWorkspace(compensation)
    for color, xy in _TRAY_PRIORS.items():
        ws.record_mapping(WorkspaceObject.tray(color), xy, frame_angle_deg=_FRAME_ANGLE)
    if isinstance(compensation, RecordingCompensation):
        compensation.workspace = ws
    return ws


class TestCommitOrdering:
    """先写盘后发布:补偿持久化是提交点,内存先验只在写盘成功后才动。"""

    @pytest.mark.asyncio
    async def test_persist_failure_keeps_old_world(self):
        """写盘失败 → 先验不发布:六槽全部停在旧位置,无半同步状态。"""
        compensation = FailingCompensation()
        ws = _workspace(compensation)
        before = ws.prior_positions(WorkspaceObject.tray("黄"))

        ok = await ws.commit_board_follow(_translation(0.03), _observed_at(dx=0.03))

        assert ok is False
        assert compensation.attempts == 1  # 确实尝试过写盘
        assert ws.prior_positions(WorkspaceObject.tray("黄")) == before
        for color in _TRAY_PRIORS:
            assert ws.prior_positions(WorkspaceObject.tray(color)) == (_TRAY_PRIORS[color],)
            assert ws.prior_frame_angle(WorkspaceObject.tray(color)) == _FRAME_ANGLE

    @pytest.mark.asyncio
    async def test_persist_success_publishes_after_persist(self):
        """写盘成功 → 先验发布;写盘时刻先验必须还是旧值(顺序反了即半同步)。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        ok = await ws.commit_board_follow(_translation(0.03), _observed_at(dx=0.03))

        assert ok is True
        assert len(compensation.follows) == 1
        # 顺序断言:写盘发生的瞬间,内存先验仍是旧世界
        assert compensation.priors_at_persist == (_TRAY_PRIORS["黄"],)
        # 写盘成功后,先验随 M 平移发布
        assert ws.prior_positions(WorkspaceObject.tray("黄"))[0][0] == pytest.approx(0.50, abs=1e-9)
        # 纯平移不改变框角
        assert ws.prior_frame_angle(WorkspaceObject.tray("黄")) == pytest.approx(_FRAME_ANGLE)

    @pytest.mark.asyncio
    async def test_commit_rotates_frame_angle_with_fold(self):
        """旋转提交:先验框角按真实 Δθ 叠加后 mod 90 折叠(ADR 0011 口径不变)。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        rotation = BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=4.0, inlier_count=6, rms_residual_m=0.001)

        ok = await ws.commit_board_follow(rotation, _observed_at())

        assert ok is True
        assert ws.prior_frame_angle(WorkspaceObject.tray("黄")) == pytest.approx(_FRAME_ANGLE + 4.0)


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


class TestAbortNeverCommits:
    """裁决中止路径行为不变:误识别现形 → 不提交、先验不动、补偿不跟随。"""

    @pytest.mark.asyncio
    async def test_misidentification_aborts_without_commit(self):
        """选中候选不在板几何上(残留块 89mm 实锤场景)→ ABORT,零副作用。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        residual = TrayObject(x=0.47 + 0.089, y=0.40, color="黄")  # 残留在邻槽的块被当成黄托盘

        outcome = await ws.follow_board(
            target_color="黄",
            candidates=[residual],
            observed=_observed_at(),  # 全板观测:板未动
            trigger=BoardFollowTrigger.POSITION_DEVIATION,
        )

        assert outcome.action is BoardFollowAction.ABORT
        assert outcome.reason is BoardAbortReason.MISIDENTIFICATION
        assert compensation.follows == []
        assert ws.prior_positions(WorkspaceObject.tray("黄")) == (_TRAY_PRIORS["黄"],)

    @pytest.mark.asyncio
    async def test_unreconstructable_aborts_without_commit(self):
        """特征不足(只检到 2 槽)→ 诚实声明不可重建 → ABORT,零副作用。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        partial = {key: slot for key, slot in _observed_at(dx=0.03).items() if key in ("T_RED", "T_ORANGE")}

        outcome = await ws.follow_board(
            target_color="黄",
            candidates=[TrayObject(x=0.50, y=0.40, color="黄")],
            observed=partial,
            trigger=BoardFollowTrigger.POSITION_DEVIATION,
        )

        assert outcome.action is BoardFollowAction.ABORT
        assert outcome.reason is BoardAbortReason.UNRECONSTRUCTABLE
        assert compensation.follows == []
