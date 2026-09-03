# SPDX-License-Identifier: Apache-2.0
"""同色全局一对一物块关联纯算法 L0 测试（issue #1331 W2）。

锁规格 §3 的纯数学：按 (color, size_mm) 分组、不确定度归一代价、scipy
linear_sum_assignment 全局一对一分配、最优/次优完整分配代价差唯一性、
MOVED 置信区间、遮挡重现与板归一化关联。只 import 生产模块与手构值对象，
不复刻生产公式；所有数值经独立闭式推理或显式参数推导。
"""

from __future__ import annotations

import pytest

from embodied_agent.agent.observation.association import AssociationPolicy, associate_block_candidates
from embodied_agent.agent.observation.models import (
    BlockCandidateObservation,
    BlockTrack,
    ObservationTransition,
    TrackState,
)
from embodied_agent.calibration.board.pose import BoardTransform
from robot_protocol.compensation_math import rotate_xy_deg


def _candidate(
    candidate_id: str,
    *,
    color: str = "RED",
    size_mm: float = 30.0,
    xy: tuple[float, float] | None = None,
    sigma_m: float = 0.005,
    angle_deg: float | None = None,
    quality: float = 0.95,
) -> BlockCandidateObservation:
    return BlockCandidateObservation(
        candidate_id=candidate_id,
        color=color,
        size_mm=size_mm,
        center_xy_m=xy,
        position_sigma_m=sigma_m,
        angle_deg=angle_deg,
        detection_quality=quality,
        region_roles=("block_area",),
        evidence_ids=(f"ev:{candidate_id}",),
    )


def _track(
    instance_id: str,
    *,
    color: str = "RED",
    size_mm: float = 30.0,
    xy: tuple[float, float] | None = (0.0, 0.0),
    sigma_m: float = 0.005,
    angle_deg: float | None = None,
    state: TrackState = TrackState.ACTIVE,
    relation_slot_id: str | None = None,
    last_seen_revision: int = 1,
) -> BlockTrack:
    return BlockTrack(
        instance_id=instance_id,
        color=color,
        size_mm=size_mm,
        state=state,
        last_center_xy_m=xy,
        position_sigma_m=sigma_m,
        last_angle_deg=angle_deg,
        last_seen_revision=last_seen_revision,
        relation_slot_id=relation_slot_id,
        evidence_ids=(),
    )


def _associate(candidates, tracks, *, board_transform=None, relation_hints=(), policy=None):
    """公开入口的薄包装：固定 revision 与默认空关系。"""
    return associate_block_candidates(
        candidates=candidates,
        tracks=tracks,
        relation_hints=relation_hints,
        board_transform=board_transform,
        revision=7,
        policy=policy,
    )


class TestSameColorTwoBlocks:
    def test_two_blocks_each_matches_its_track(self):
        """同色双块、各自贴近自己轨迹 → 双双唯一确认 stable，轨迹推进。"""
        result = _associate(
            [_candidate("c1", xy=(0.0, 0.0)), _candidate("c2", xy=(0.2, 0.0))],
            [_track("T1", xy=(0.0, 0.0)), _track("T2", xy=(0.2, 0.0))],
        )

        assert result.ambiguities == ()
        assert len(result.observations) == 2
        by_id = {obs.instance_id: obs for obs in result.observations}
        assert set(by_id) == {"T1", "T2"}
        assert by_id["T1"].candidate_id == "c1"
        assert by_id["T2"].candidate_id == "c2"
        assert {t.kind for t in result.transitions} == {"stable"}
        assert all(t.scope == "block" for t in result.transitions)
        next_tracks = {t.instance_id: t for t in result.tracks}
        assert next_tracks["T1"].state is TrackState.ACTIVE
        assert next_tracks["T1"].last_seen_revision == 7
        assert next_tracks["T1"].last_center_xy_m == (0.0, 0.0)
        assert next_tracks["T2"].last_center_xy_m == (0.2, 0.0)


class TestGlobalSwap:
    def test_crossed_proximity_assigns_globally_optimal_pairs(self):
        """候选/轨迹邻近关系交叉（逐个 min() 贪心会选错）→ 全局一对一分配给出
        唯一且总代价最小的配对，两实例均确认并 MOVED。

        数值：T1(0,0)、T2(0.5,0)；c1(0.45,0) 更靠近 T2 旧位、c2(0.55,0)。
        贪心逐个 min：c1→T2、c2→T1（总代价 6100）；全局最优：c1→T1、c2→T2
        （总代价 4100），且代价差 2000 ≫ 唯一性闸 4 → 唯一。
        """
        result = _associate(
            [_candidate("c1", xy=(0.45, 0.0)), _candidate("c2", xy=(0.55, 0.0))],
            [_track("T1", xy=(0.0, 0.0)), _track("T2", xy=(0.5, 0.0))],
        )

        assert result.ambiguities == ()
        assert len(result.observations) == 2
        by_id = {obs.instance_id: obs for obs in result.observations}
        assert by_id["T1"].candidate_id == "c1"
        assert by_id["T2"].candidate_id == "c2"
        assert {t.kind for t in result.transitions} == {"moved"}
        assert all(t.previous_xy_m is not None and t.current_xy_m is not None for t in result.transitions)


class TestMultiSolutionAmbiguity:
    def test_two_close_blocks_ambiguous_no_id_reuse(self):
        """同色双候选/双轨迹间距 ≈ 联合不确定度（次优分配代价差不足）→ 整组 AMBIGUOUS。"""
        result = _associate(
            [_candidate("c1", xy=(0.0, 0.0)), _candidate("c2", xy=(0.008, 0.0))],
            [_track("T1", xy=(0.0, 0.0)), _track("T2", xy=(0.008, 0.0))],
        )

        assert result.observations == ()
        assert len(result.ambiguities) == 2
        assert {c.candidate_ids for c in result.ambiguities} == {("c1",), ("c2",)}
        assert all(c.possible_instance_ids for c in result.ambiguities)
        assert {t.kind for t in result.transitions} == {"ambiguous"}
        # 歧义：轨迹保留现状（不复用 ID、不推进、不结束）
        assert len(result.tracks) == 2
        assert all(t.state is TrackState.ACTIVE for t in result.tracks)
        assert all(t.last_seen_revision == 1 for t in result.tracks)

    def test_two_candidates_one_track_ambiguous(self):
        """小位移：两个候选竞争同一轨迹且代价接近 → 双双歧义（不伪装 NEW）。"""
        result = _associate(
            [_candidate("c1", xy=(0.0, 0.0)), _candidate("c2", xy=(0.008, 0.0))],
            [_track("T1", xy=(0.0, 0.0))],
        )

        assert result.observations == ()
        assert len(result.ambiguities) == 2
        assert len(result.tracks) == 1
        assert result.tracks[0].instance_id == "T1"
        assert result.tracks[0].last_seen_revision == 1  # 未推进

    def test_large_displacement_unique_match(self):
        """大位移只要关联证据唯一即匹配（无固定毫米阈值）→ 唯一 + MOVED。"""
        result = _associate(
            [_candidate("c1", xy=(0.5, 0.0))],
            [_track("T1", xy=(0.0, 0.0))],
        )

        assert result.ambiguities == ()
        assert len(result.observations) == 1
        assert result.observations[0].instance_id == "T1"
        assert result.transitions[0].kind == "moved"
        assert result.transitions[0].previous_xy_m == (0.0, 0.0)
        assert result.transitions[0].current_xy_m == (0.5, 0.0)


class TestSpecConflict:
    def test_size_mismatch_never_matches(self):
        """规格不一致（同色不同 size_mm）不进入同一分配：旧轨迹 occluded，新候选 NEW。"""
        result = _associate(
            [_candidate("c1", size_mm=28.0, xy=(0.0, 0.0))],
            [_track("T1", size_mm=30.0, xy=(0.0, 0.0))],
        )

        # 规格 28 组：无轨迹 → NEW；规格 30 组：无候选 → occluded
        assert len(result.observations) == 1
        assert result.observations[0].size_mm == 28.0
        assert result.observations[0].instance_id != "T1"
        kinds = {t.kind for t in result.transitions}
        assert kinds == {"new", "occluded"}
        tracks = {t.instance_id: t for t in result.tracks}
        assert tracks["T1"].state is TrackState.OCCLUDED
        assert tracks[result.observations[0].instance_id].state is TrackState.ACTIVE
        assert result.observations[0].candidate_id == "c1"


class TestNewInstance:
    def test_no_tracks_generates_uuid_new(self):
        """无任何合理历史轨迹且候选解释唯一 → uuid4 新实例。"""
        result = _associate([_candidate("c1", xy=(0.1, 0.2)), _candidate("c2", xy=(0.3, 0.4))], [])

        assert len(result.observations) == 2
        assert len({obs.instance_id for obs in result.observations}) == 2
        assert {t.kind for t in result.transitions} == {"new"}
        assert all(len(t.instance_id) == 32 for t in result.observations)  # uuid4().hex
        assert len(result.tracks) == 2
        assert all(t.state is TrackState.ACTIVE for t in result.tracks)

    def test_new_tracks_can_be_associated_next_frame(self):
        """首帧 NEW 的轨迹在下一帧可被稳定关联（连续观测）。"""
        first = _associate([_candidate("c1", xy=(0.1, 0.2))], [])
        track = first.tracks[0]
        second = _associate([_candidate("c2", xy=(0.1, 0.2))], [track])

        assert len(second.observations) == 1
        assert second.observations[0].instance_id == track.instance_id
        assert second.transitions[0].kind == "stable"


class TestOcclusionReappearance:
    def test_missing_frame_occludes_then_reappears_with_id(self):
        """一帧缺失 → occluded 保留轨迹；重现且唯一关联 → reappeared 并重建连续性。"""
        first = _associate([_candidate("c1", xy=(0.1, 0.2))], [])
        track = first.tracks[0]

        occluded = _associate([], [track])
        assert occluded.observations == ()
        assert occluded.transitions[0].kind == "occluded"
        assert occluded.tracks[0].state is TrackState.OCCLUDED
        assert occluded.tracks[0].last_center_xy_m == (0.1, 0.2)  # 保留旧位置待重现

        reappeared = _associate([_candidate("c3", xy=(0.1, 0.2))], occluded.tracks)
        assert len(reappeared.observations) == 1
        assert reappeared.observations[0].instance_id == track.instance_id  # 唯一关联重建 ID
        assert reappeared.transitions[0].kind == "reappeared"
        assert reappeared.tracks[0].state is TrackState.ACTIVE


class TestBoardAndBlockMove:
    BOARD = BoardTransform(dx_m=0.05, dy_m=0.03, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.001)

    def _fixed_track(self) -> BlockTrack:
        # 固连轨迹存板归一化坐标（基线槽位），relation_slot_id 标记固连
        return _track("B_FIXED", xy=(0.30, 0.20), relation_slot_id="T_RED")

    def test_board_moved_block_stayed_fixed_is_stable(self):
        """板整体平移、固连方块随板走 → 板归一化坐标不变 → stable（非 moved）。"""
        # 固连方块当前世界位 = 板变换施加到基线（随板走）
        world = rotate_xy_deg(0.30, 0.20, self.BOARD.rotation_deg)
        world = (world[0] + self.BOARD.dx_m, world[1] + self.BOARD.dy_m)
        result = _associate(
            [_candidate("c1", xy=world)],
            [self._fixed_track()],
            board_transform=self.BOARD,
            relation_hints=(),
        )

        assert result.ambiguities == ()
        assert len(result.observations) == 1
        assert result.observations[0].instance_id == "B_FIXED"
        assert result.transitions[0].kind == "stable"

    def test_board_moved_and_block_slid_is_moved(self):
        """板移动同时固连方块在板上滑移（板归一化位移显著）→ moved。"""
        # 世界位 = 随板走 + 板上滑移 0.03m（x 向）
        slid = (0.30 + 0.03, 0.20)
        world = rotate_xy_deg(slid[0], slid[1], self.BOARD.rotation_deg)
        world = (world[0] + self.BOARD.dx_m, world[1] + self.BOARD.dy_m)
        result = _associate(
            [_candidate("c1", xy=world)],
            [self._fixed_track()],
            board_transform=self.BOARD,
        )

        assert result.observations[0].instance_id == "B_FIXED"
        assert result.transitions[0].kind == "moved"

    def test_free_block_unaffected_by_board_move(self):
        """自由方块（无固连）在世界系比较：板动不影响其稳定关联。"""
        result = _associate(
            [_candidate("c1", xy=(0.1, 0.2))],
            [_track("B_FREE", xy=(0.1, 0.2))],
            board_transform=self.BOARD,
        )

        assert result.observations[0].instance_id == "B_FREE"
        assert result.transitions[0].kind == "stable"

    def test_rotation_board_normalization(self):
        """板带旋转时固连方块随板转 → 板归一化后稳定。"""
        rotated = BoardTransform(dx_m=0.02, dy_m=0.01, rotation_deg=5.0, inlier_count=6, rms_residual_m=0.001)
        world = rotate_xy_deg(0.30, 0.20, rotated.rotation_deg)
        world = (world[0] + rotated.dx_m, world[1] + rotated.dy_m)
        result = _associate(
            [_candidate("c1", xy=world)],
            [self._fixed_track()],
            board_transform=rotated,
        )

        assert result.transitions[0].kind == "stable"

    def test_fixed_track_update_stores_board_normalized(self):
        """固连轨迹推进存板归一化坐标（P1-2 回归，#1331 §3）：确认匹配后
        last_center_xy_m = R(θ).T@(p_world−t)（≈ 基线槽位），不得写世界系坐标。"""
        first = _associate(
            [_candidate("c1", xy=(0.35, 0.23))],
            [self._fixed_track()],
            board_transform=self.BOARD,
        )

        assert first.transitions[0].kind == "stable"
        updated = first.tracks[0]
        assert updated.last_center_xy_m == pytest.approx((0.30, 0.20), abs=1e-9)  # 板归一化（基线槽位）
        assert updated.last_center_xy_m != pytest.approx((0.35, 0.23))  # 不是世界系坐标

    def test_fixed_track_survives_consecutive_board_moves(self):
        """连续两次板动、固连块始终随板走 → 轨迹存板归一化坐标使两帧均 stable
        （P1-2 回归：修复前首帧写入世界系坐标，第二帧板归一化比较误报 moved）。"""
        move1 = self.BOARD
        world1 = rotate_xy_deg(0.30, 0.20, move1.rotation_deg)
        world1 = (world1[0] + move1.dx_m, world1[1] + move1.dy_m)
        first = _associate(
            [_candidate("c1", xy=world1)],
            [self._fixed_track()],
            board_transform=move1,
        )

        # 第二次板动（与第一次差 60mm ≫ 3σ），块继续随板走
        move2 = BoardTransform(dx_m=0.11, dy_m=0.03, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.001)
        world2 = rotate_xy_deg(0.30, 0.20, move2.rotation_deg)
        world2 = (world2[0] + move2.dx_m, world2[1] + move2.dy_m)
        second = _associate(
            [_candidate("c2", xy=world2)],
            list(first.tracks),
            board_transform=move2,
        )

        assert second.transitions[0].kind == "stable"  # 板归一化坐标不变 → 不误报 moved
        assert second.observations[0].instance_id == "B_FIXED"

    def test_fixed_displacement_without_board_baseline_ambiguous(self):
        """固连方块显著位移但板基准不可用（#1331 §七.6 不猜测）：无法区分板带动
        与独立移动 → 歧义上报，不判 moved、不推进轨迹（P1-1 大位移板动场景的
        关联侧防线：moved 会错误触发固连关系转 ANOMALOUS）。"""
        result = _associate(
            [_candidate("c1", xy=(0.45, 0.20))],  # 距板归一化存位 (0.30, 0.20) 偏 150mm
            [self._fixed_track()],
            board_transform=None,
        )

        assert result.observations == ()  # 不产出确定观测（不猜身份延续）
        assert len(result.ambiguities) == 1
        assert result.ambiguities[0].possible_instance_ids == ("B_FIXED",)
        assert {t.kind for t in result.transitions} == {"ambiguous"}
        # 轨迹保留现状（不推进、不判 moved）
        assert result.tracks[0].instance_id == "B_FIXED"
        assert result.tracks[0].last_center_xy_m == (0.30, 0.20)
        assert result.tracks[0].last_seen_revision == 1

    def test_fixed_small_shift_without_board_baseline_still_stable(self):
        """板基准不可用但位移不显著（块与板都没动）→ 照常 stable（无板动即无需
        板基准裁决）。"""
        result = _associate(
            [_candidate("c1", xy=(0.305, 0.20))],  # 5mm 偏移 < 3σ
            [self._fixed_track()],
            board_transform=None,
        )

        assert result.transitions[0].kind == "stable"
        assert result.tracks[0].last_center_xy_m == (0.305, 0.20)  # 无板基准存世界系


class TestPolicyInjection:
    def test_stricter_uniqueness_margin_flips_to_ambiguous(self):
        """唯一性代价差闸经 AssociationPolicy 注入：收紧后唯一匹配转为歧义。"""
        # 双块各贴各自轨迹：默认 margin ≈ 1600 → 唯一；收紧到 > 1600 → 歧义
        candidates = [_candidate("c1", xy=(0.0, 0.0)), _candidate("c2", xy=(0.2, 0.0))]
        tracks = [_track("T1", xy=(0.0, 0.0)), _track("T2", xy=(0.2, 0.0))]
        strict_policy = AssociationPolicy(uniqueness_margin=5000.0)

        default = _associate(candidates, tracks)
        strict = _associate(candidates, tracks, policy=strict_policy)

        assert len(default.observations) == 2
        assert strict.observations == ()
        assert len(strict.ambiguities) == 2

    def test_confidence_level_gates_moved(self):
        """MOVED 置信水平经 AssociationPolicy 注入：抬高后位移不再显著 → stable。"""
        # 候选位移 0.03m、联合 σ² = 5e-5 → position_cost = 18，sqrt ≈ 4.24
        candidates = [_candidate("c1", xy=(0.03, 0.0))]
        tracks = [_track("T1", xy=(0.0, 0.0))]
        relaxed = _associate(candidates, tracks, policy=AssociationPolicy(confidence_level=6.0))

        assert relaxed.transitions[0].kind == "stable"

    def test_policy_has_no_max_movement_distance_field(self):
        """规格红线：AssociationPolicy 不得出现"最大允许移动距离"字段。"""
        fields = set(AssociationPolicy.__dataclass_fields__)
        assert "max_movement_m" not in fields
        assert not any("max" in name or "distance" in name for name in fields)


class TestMultiEventCoexistence:
    def test_new_and_occluded_transitions_in_same_frame(self):
        """一帧允许多个事件共存：一组 NEW + 一组 occluded。"""
        result = _associate(
            [
                _candidate("cyan1", color="CYAN", size_mm=28.0, xy=(0.1, 0.2)),
                _candidate("pink1", color="PINK", size_mm=28.0, xy=(0.2, 0.2)),
            ],
            [_track("RED1", color="RED", size_mm=30.0, xy=(0.5, 0.5))],
        )

        kinds = {t.kind for t in result.transitions}
        assert kinds == {"new", "occluded"}
        assert all(isinstance(t, ObservationTransition) for t in result.transitions)
        # NEW 的观察与轨迹、occluded 的轨迹都在同一结果中
        assert len(result.observations) == 2
        assert len(result.tracks) == 3
