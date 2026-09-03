# SPDX-License-Identifier: Apache-2.0
"""workspace 帧级原子提交（issue #1331 §5/§八，#1357 W5）L1 行为测试。

被测对象 = AssemblyWorkspace.apply_observation_transitions（一整帧 transition
元组为提交单位）：先验证全部事件 → board_moved 复用 commit_board_follow → 明确
独立移动的已固连方块转 ANOMALOUS → 失败不半更新；occluded/reappeared/capture_failed
不撤销固连。断言只走公开接口；替身只伪造 I/O（补偿持久化 fake 记录/失败注入/
顺序探针），不复制生产数学（板拟合/传播数学归 workspace 与 board_pose seam 锁定）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.observation.models import ObservationTransition, RelationState
from embodied_agent.agent.workspace import AssemblyWorkspace, WorkspaceObject
from embodied_agent.calibration.board.pose import BoardTransform

# tests/agent 目录入 sys.path（复用 testkit 数据/工厂单一事实源）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from assessment_testkit import TRAY_COLOR_PRIORS, slot_priors  # noqa: E402
from testkit_data import tray_baseline_snapshot  # noqa: E402


class RecordingCompensation:
    """补偿持久化 fake：记录板跟随（只伪造 I/O，不重写业务算法）。"""

    def __init__(self):
        self.follows: list = []

    async def apply_board_follow(self, transform, observed_anchor):
        self.follows.append(transform)


class FailingCompensation:
    """补偿持久化 failure injection：写盘永远失败（磁盘满/文件占用等价物）。"""

    def __init__(self):
        self.attempts = 0

    async def apply_board_follow(self, transform, observed_anchor):
        self.attempts += 1
        raise RuntimeError("disk full")


class OrderProbeCompensation(RecordingCompensation):
    """提交顺序探针：在板持久化发生的瞬间抓取固连关系状态。

    只伪造 I/O 边界（apply_board_follow 即持久化点），经公开查询
    relation_for_block 读取状态，证明「板先、块后」（板提交时刻块关系仍是
    CONFIRMED，尚未被标异常）。workspace 为公开字段，构造后接线。
    """

    def __init__(self):
        super().__init__()
        self.workspace: AssemblyWorkspace | None = None
        self.relation_state_at_persist: RelationState | None = None

    async def apply_board_follow(self, transform, observed_anchor):
        assert self.workspace is not None
        self.relation_state_at_persist = self.workspace.relation_for_block("INST_RED_1").state
        await super().apply_board_follow(transform, observed_anchor)


def _workspace(compensation) -> AssemblyWorkspace:
    """六槽基线 + 两条 CONFIRMED 固连关系的工作区（原子提交被测装配）。"""
    ws = AssemblyWorkspace(compensation)
    ws.record_tray_baseline(tray_baseline_snapshot(slot_priors()))
    ws.register_instance_color("INST_RED_1", "RED")
    ws.record_block_on_slot(instance_id="INST_RED_1", slot_id="T_GREEN", reason="placement_action")
    ws.register_instance_color("INST_CYAN_1", "CYAN")
    ws.record_block_on_slot(instance_id="INST_CYAN_1", slot_id="T_BLUE", reason="placement_action")
    return ws


def _board_moved(*, dx: float = 0.03) -> ObservationTransition:
    """板整体平移事件（板先拟合产物：带整板刚体变换）。"""
    return ObservationTransition(
        kind="board_moved",
        scope="tray",
        instance_id=None,
        previous_xy_m=None,
        current_xy_m=None,
        board_transform=BoardTransform(dx_m=dx, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.001),
        evidence_ids=(),
        reason="板锚点拟合出显著刚体变换",
    )


def _moved(instance_id: str) -> ObservationTransition:
    """明确独立移动事件（实例已确认同一但位置显著变化）。"""
    return ObservationTransition(
        kind="moved",
        scope="block",
        instance_id=instance_id,
        previous_xy_m=(0.10, 0.20),
        current_xy_m=(0.16, 0.20),
        board_transform=None,
        evidence_ids=(),
        reason="独立移动",
    )


def _occluded(instance_id: str) -> ObservationTransition:
    """暂时不可见但无移动证据事件。"""
    return ObservationTransition(
        kind="occluded",
        scope="block",
        instance_id=instance_id,
        previous_xy_m=(0.10, 0.20),
        current_xy_m=None,
        board_transform=None,
        evidence_ids=(),
        reason="遮挡",
    )


def _reappeared(instance_id: str) -> ObservationTransition:
    """中断后重现但连续性未证明事件。"""
    return ObservationTransition(
        kind="reappeared",
        scope="block",
        instance_id=instance_id,
        previous_xy_m=(0.10, 0.20),
        current_xy_m=(0.10, 0.20),
        board_transform=None,
        evidence_ids=(),
        reason="重现",
    )


def _capture_failed(instance_id: str) -> ObservationTransition:
    """采图/文件/相机链路失败事件。"""
    return ObservationTransition(
        kind="capture_failed",
        scope="capture",
        instance_id=instance_id,
        previous_xy_m=None,
        current_xy_m=None,
        board_transform=None,
        evidence_ids=(),
        reason="采集链路异常",
    )


class TestMultipleEventsInOneFrame:
    """一帧多事件共存（板移动 + 块移动 + 块遮挡同帧提交，板先块后）。"""

    @pytest.mark.asyncio
    async def test_board_and_moved_and_occluded_in_same_frame(self):
        """同一帧：board_moved → 基线传播；moved（红块）已固连 → ANOMALOUS；
        occluded（青块）不撤销固连，仍 CONFIRMED。"""
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        result = await ws.apply_observation_transitions(
            [_board_moved(dx=0.03), _moved("INST_RED_1"), _occluded("INST_CYAN_1")]
        )

        assert result.applied is True
        # 板先：基线随 M 平移 30mm（黄槽先验指向传播后的新位置）
        yellow_x = ws.prior_positions(WorkspaceObject.tray("黄"))[0][0]
        assert yellow_x == pytest.approx(TRAY_COLOR_PRIORS["YELLOW"][0] + 0.03)
        # 块后：moved 固连块转 ANOMALOUS；occluded 不撤销
        assert ws.relation_for_block("INST_RED_1").state is RelationState.ANOMALOUS
        assert ws.relation_for_block("INST_CYAN_1").state is RelationState.CONFIRMED
        assert result.changed_instance_ids == ("INST_RED_1",)
        assert result.board_revision == 1


class TestBoardBeforeBlocks:
    """板先、块后：板提交发生在块关系标异常之前（同一帧共存时的顺序）。"""

    @pytest.mark.asyncio
    async def test_board_persist_happens_before_anomalous_marking(self):
        """提交顺序探针：apply_board_follow（板持久化点）瞬间，moved 块关系仍
        CONFIRMED；提交完成后才转 ANOMALOUS。"""
        compensation = OrderProbeCompensation()
        ws = _workspace(compensation)
        compensation.workspace = ws

        result = await ws.apply_observation_transitions([_board_moved(), _moved("INST_RED_1")])

        assert result.applied is True
        assert compensation.relation_state_at_persist is RelationState.CONFIRMED  # 板先
        assert ws.relation_for_block("INST_RED_1").state is RelationState.ANOMALOUS  # 块后
        assert len(compensation.follows) == 1


class TestNoPartialUpdateOnFailure:
    """提交失败不半更新：板持久化失败 → applied=False，基线与固连关系全部保持旧世界。"""

    @pytest.mark.asyncio
    async def test_board_persist_failure_keeps_everything_old(self):
        """board_moved + moved 同帧，板写盘失败：板基线不传播、moved 块关系
        也不被标异常（不得半更新）。"""
        compensation = FailingCompensation()
        ws = _workspace(compensation)
        yellow_before = ws.prior_positions(WorkspaceObject.tray("黄"))

        result = await ws.apply_observation_transitions([_board_moved(dx=0.03), _moved("INST_RED_1")])

        assert result.applied is False
        assert "持久化失败" in result.reason
        assert compensation.attempts == 1  # 确实尝试过写盘
        assert ws.prior_positions(WorkspaceObject.tray("黄")) == yellow_before  # 基线未动
        assert ws.relation_for_block("INST_RED_1").state is RelationState.CONFIRMED  # 关系未动
        assert ws.relation_for_block("INST_CYAN_1").state is RelationState.CONFIRMED
        assert result.changed_instance_ids == ()
        assert result.board_revision == 0


class TestNoRevokeOnOcclusionEtc:
    """occluded/reappeared/capture_failed 不撤销固连关系（#1331 §六.2/3/7）。"""

    @pytest.mark.asyncio
    async def test_occlusion_and_reappear_and_capture_failed_keep_confirmed(self):
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        result = await ws.apply_observation_transitions(
            [_occluded("INST_RED_1"), _reappeared("INST_CYAN_1"), _capture_failed("INST_RED_1")]
        )

        assert result.applied is True
        assert ws.relation_for_block("INST_RED_1").state is RelationState.CONFIRMED
        assert ws.relation_for_block("INST_CYAN_1").state is RelationState.CONFIRMED
        assert result.changed_instance_ids == ()
        assert result.board_revision == 0  # 无板事件，板基线不动
        assert compensation.follows == []


class TestNoBoardEvent:
    """无板事件：板基线与版本号不动。"""

    @pytest.mark.asyncio
    async def test_without_board_event_baseline_untouched(self):
        compensation = RecordingCompensation()
        ws = _workspace(compensation)
        yellow_before = ws.prior_positions(WorkspaceObject.tray("黄"))

        result = await ws.apply_observation_transitions([_moved("INST_RED_1")])

        assert result.applied is True
        assert ws.prior_positions(WorkspaceObject.tray("黄")) == yellow_before
        assert result.board_revision == 0
        assert compensation.follows == []


class TestValidation:
    """先验证全部事件：非法事件/板事件冲突/基线缺失直接拒绝，不应用任何变化。"""

    @pytest.mark.asyncio
    async def test_illegal_kind_rejected(self):
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        result = await ws.apply_observation_transitions(
            [
                ObservationTransition(
                    kind="bogus",
                    scope="block",
                    instance_id="X",
                    previous_xy_m=None,
                    current_xy_m=None,
                    board_transform=None,
                    evidence_ids=(),
                    reason="非法",
                )
            ]
        )

        assert result.applied is False
        assert "非法观察事件" in result.reason
        assert compensation.follows == []
        assert ws.relation_for_block("INST_RED_1").state is RelationState.CONFIRMED

    @pytest.mark.asyncio
    async def test_multiple_board_moved_rejected(self):
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        result = await ws.apply_observation_transitions([_board_moved(), _board_moved()])

        assert result.applied is False
        assert "最多一个 board_moved" in result.reason
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_board_moved_without_baseline_rejected(self):
        compensation = RecordingCompensation()
        ws = AssemblyWorkspace(compensation)  # 无基线

        result = await ws.apply_observation_transitions([_board_moved()])

        assert result.applied is False
        assert "基线未建" in result.reason
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_moved_without_instance_id_rejected(self):
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        transition = ObservationTransition(
            kind="moved",
            scope="block",
            instance_id=None,
            previous_xy_m=None,
            current_xy_m=None,
            board_transform=None,
            evidence_ids=(),
            reason="移动",
        )
        result = await ws.apply_observation_transitions([transition])

        assert result.applied is False
        assert "缺少 instance_id" in result.reason
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_board_moved_without_transform_rejected(self):
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        transition = ObservationTransition(
            kind="board_moved",
            scope="tray",
            instance_id=None,
            previous_xy_m=None,
            current_xy_m=None,
            board_transform=None,
            evidence_ids=(),
            reason="板移动",
        )
        result = await ws.apply_observation_transitions([transition])

        assert result.applied is False
        assert "缺少 board_transform" in result.reason
        assert compensation.follows == []


class TestMovedWithoutRelation:
    """moved 但无固连关系：不报错，只算独立移动记录（workspace 无关系可标）。"""

    @pytest.mark.asyncio
    async def test_moved_without_relation_noop(self):
        compensation = RecordingCompensation()
        ws = _workspace(compensation)

        result = await ws.apply_observation_transitions([_moved("INST_GHOST_1")])

        assert result.applied is True
        assert result.changed_instance_ids == ()
        assert ws.relation_for_block("INST_RED_1").state is RelationState.CONFIRMED
