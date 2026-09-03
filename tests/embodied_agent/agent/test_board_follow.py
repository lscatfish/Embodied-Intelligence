# SPDX-License-Identifier: Apache-2.0
"""板位姿触发裁决（issue #273，ADR 0011 → #1333 W3b v2 收缩）。

v2 口径：裁决锚点 = 全场景帧分类结果（classify_scene_candidates）的混合锚点
（可见槽 + 方块标记；propagated 是基线派生传播值，进拟合即循环论证，一律排除）。
覆盖：锚点来源过滤单测；误识别现形与特征不足两种中止（不放置、不毒化）；
框角跳变触发跟随；中止播报带原因；开局锚点对齐；已放块仅中心进锚点。

注：位置偏离触发（>25mm）在 v2 锚点口径下 FOLLOW 数学不可达（classify 槽匹配
容差 20mm < 位置触发阈值 25mm，板偏超容差时锚点全部 propagated）——该路径的
中止行为锁在 test_step_recheck_tiers.py（unreconstructable，安全不放置）。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

from embodied_agent.agent.observation.assessment import classify_scene_candidates
from embodied_agent.agent.observation.models import SceneClassification
from embodied_agent.agent.tasks.assembly.step import AssemblyStepFailure
from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner
from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
from embodied_agent.agent.workspace import (
    AssemblyWorkspace,
    BoardAdjudication,
    BoardFollowAction,
    BoardFollowTrigger,
    WorkspaceObject,
)
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.models import TraySlotObservation

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import (  # noqa: E402
    TRAY_COLOR_PRIORS,
    FakeCompensation,
    FakeExplorer,
    RecordingRobot,
    StepEnv,
    VmHeightSeam,
    make_cancel,
    make_executor,
    make_follower,
    make_snapshot,
    slot_obs,
    slot_priors,
)
from test_assembly_step_order import make_motion  # noqa: E402
from testkit_data import (  # noqa: E402
    FRAME_ANGLE_DEG,
    TARGET_POSE,
    block_instance_snapshot,
    tray_baseline_snapshot,
)

_TRAY_PRIORS = {WorkspaceObject.tray(color).constellation_key: xy for color, xy in TRAY_COLOR_PRIORS.items()}
_SESSION = "board-follow-test"


class _Vision(VmHeightSeam):
    """最小视觉替身：高度组装 seam + 槽底接触高度存档口径。"""

    def slot_floor_touch_z(self):
        return 0.06


# ─── 帧构造（托盘几何真值复用 assessment_testkit，单一事实源） ───

_BOARD_CENTER = (
    sum(xy[0] for xy in _TRAY_PRIORS.values()) / 6,
    sum(xy[1] for xy in _TRAY_PRIORS.values()) / 6,
)


def _rotated_xy(key: str, rotation_deg: float) -> tuple[float, float]:
    """单槽绕板心旋转后的位置（物理一致真值）。"""
    theta = math.radians(rotation_deg)
    x, y = _TRAY_PRIORS[key]
    rx, ry = x - _BOARD_CENTER[0], y - _BOARD_CENTER[1]
    return (
        _BOARD_CENTER[0] + rx * math.cos(theta) - ry * math.sin(theta),
        _BOARD_CENTER[1] + rx * math.sin(theta) + ry * math.cos(theta),
    )


def board_frame(
    *,
    dx: float = 0.0,
    dy: float = 0.0,
    rotation_deg: float = 0.0,
    drop_colors: tuple[str, ...] = (),
    extra_slots: tuple[TraySlotObservation, ...] = (),
) -> object:
    """整板观测帧：六槽（可整体平移/绕板心旋转/去色）+ 追加候选（残留块/块标记）。

    平铺 frame 工厂：make_snapshot + slot_obs 组合（几何真值不复制第二份）。
    """
    angle = FRAME_ANGLE_DEG + rotation_deg
    slots = [
        slot_obs(
            color,
            _rotated_xy(f"T_{color}", rotation_deg) if rotation_deg else xy,
            frame_angle_deg=angle,
        ).__class__(
            slot_id=f"T_{color}",
            color=color,
            center_xy_m=(
                (_rotated_xy(f"T_{color}", rotation_deg) if rotation_deg else xy)[0] + dx,
                (_rotated_xy(f"T_{color}", rotation_deg) if rotation_deg else xy)[1] + dy,
            ),
            frame_angle_deg=angle,
            source="direct_color",
            visible=True,
            line_quality=None,
            evidence_ids=(),
        )
        for color, xy in TRAY_COLOR_PRIORS.items()
        if color not in drop_colors
    ]
    slots.extend(extra_slots)
    return make_snapshot(tray_slots=slots)


def yellow_at(x: float, y: float, *, angle: float = FRAME_ANGLE_DEG) -> TraySlotObservation:
    """黄槽候选（残留块冒充场景用）。"""
    return slot_obs("YELLOW", (x, y), frame_angle_deg=angle)


def _make_ctx(explorer: FakeExplorer, *, anchor=None):
    robot = RecordingRobot()
    vision = _Vision()
    ctx = StepEnv(robot, vision, explorer=explorer)
    compensation = FakeCompensation(anchor=anchor)
    ctx.compensation = compensation
    ctx.workspace = AssemblyWorkspace(compensation, log=ctx.log)
    # 建图走托盘基线链路（issue #1333：基线即建图先验，同步写 _mapped/_mapped_frame_angles）
    ctx.workspace.record_tray_baseline(tray_baseline_snapshot(slot_priors()))
    ctx.follower = make_follower(ctx.workspace)
    return ctx, compensation


def _execute(ctx, explorer):
    executor = make_executor(
        ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower, explorer=explorer
    )
    return executor.execute(
        AssemblyTask(seq=1, block_color="红", target_color="黄"),
        motion=make_motion(ctx),
        session_id=_SESSION,
    )


# ─── 锚点来源过滤（resolve_from_classification 单测） ───


class _RecordingWorkspace:
    """裁决 I/O 替身：记录 follow_board 收到的 observed/候选，返回固定 FOLLOW。

    只伪造裁决边界（生产 follow_board 数学/补偿提交在 test_workspace 锁定），
    不复制生产数学。
    """

    def __init__(self):
        self.observed: dict | None = None
        self.candidates: list | None = None
        self.triggers: list = []

    async def follow_board(self, *, target_color, candidates, observed, trigger):
        self.observed = observed
        self.candidates = list(candidates)
        self.triggers.append(trigger)
        return BoardAdjudication(action=BoardFollowAction.FOLLOW, tray=candidates[0] if candidates else None)


def _classification_with_sources() -> SceneClassification:
    """三来源槽观测各一：direct_color（带框角）/ block_marker（无框角）/ propagated。"""
    return SceneClassification(
        slots=(
            slot_obs("RED", TRAY_COLOR_PRIORS["RED"], frame_angle_deg=FRAME_ANGLE_DEG),
            TraySlotObservation(
                slot_id="T_GREEN",
                color="GREEN",
                center_xy_m=TRAY_COLOR_PRIORS["GREEN"],
                frame_angle_deg=None,  # 方块标记槽不带托盘框角（方案 §6）
                source="block_marker",
                visible=True,
                line_quality=None,
                evidence_ids=("block_marker:B_RED_1",),
            ),
            TraySlotObservation(
                slot_id="T_YELLOW",
                color="YELLOW",
                center_xy_m=TRAY_COLOR_PRIORS["YELLOW"],
                frame_angle_deg=None,
                source="propagated",
                visible=False,
                line_quality=None,
                evidence_ids=("propagated:T_YELLOW",),
            ),
        ),
        blocks=(),
        status="ok",
        reason="",
    )


class TestAnchorFiltering:
    @pytest.mark.asyncio
    async def test_propagated_excluded_marker_included_without_frame_angle(self):
        """锚点过滤：propagated 不进 observed；block_marker 进且 frame_angle=None。"""
        workspace = _RecordingWorkspace()
        follower = BoardPoseFollower(workspace)
        classification = _classification_with_sources()

        await follower.resolve_from_classification(
            "黄",
            trigger=BoardFollowTrigger.AMBIGUITY,
            classification=classification,
            candidates=[],
        )

        assert set(workspace.observed) == {"T_RED", "T_GREEN"}
        assert workspace.observed["T_RED"].frame_angle_deg == FRAME_ANGLE_DEG
        assert workspace.observed["T_GREEN"].frame_angle_deg is None  # 块标记无框角透传
        assert workspace.observed["T_RED"].x_m == pytest.approx(TRAY_COLOR_PRIORS["RED"][0])

    @pytest.mark.asyncio
    async def test_observed_transfers_slot_world_coordinates(self):
        """observed 槽观测世界坐标与 classification 槽逐位一致（不重算）。"""
        workspace = _RecordingWorkspace()
        follower = BoardPoseFollower(workspace)

        await follower.resolve_from_classification(
            "黄",
            trigger=BoardFollowTrigger.FRAME_ANGLE_JUMP,
            classification=_classification_with_sources(),
            candidates=[],
        )

        green = workspace.observed["T_GREEN"]
        assert green.y_m == pytest.approx(TRAY_COLOR_PRIORS["GREEN"][1])
        assert workspace.triggers == [BoardFollowTrigger.FRAME_ANGLE_JUMP]


# ─── 触发与跟随（executor 集成，板未动/小扰动场景） ───


class TestAmbiguityTrigger:
    @pytest.mark.asyncio
    async def test_ambiguity_resolved_by_constellation(self):
        """同色多候选（真槽 + 40mm 外残留块）：歧义触发 → 全板锚点裁决出真槽。"""
        from step_testkit import recheck_frame

        yellow = TRAY_COLOR_PRIORS["YELLOW"]
        frame = board_frame(extra_slots=(yellow_at(yellow[0] + 0.04, yellow[1]),))
        explorer = FakeExplorer(
            frames={"placement_check": [recheck_frame("红", "黄")]},
            default=lambda: frame,
        )
        ctx, _ = _make_ctx(explorer)

        result = await _execute(ctx, explorer)

        assert result.failure is None
        # 裁决后放置目标 = 真槽位置（排除集记录的是裁决后的托盘位置）
        assert ctx.workspace.placed_exclusions()[-1] == pytest.approx(yellow, abs=1e-9)


class TestFrameAngleTrigger:
    @pytest.mark.asyncio
    async def test_frame_angle_jump_triggers_follow(self):
        """纯旋转（板绕心转 4°，槽位偏移 ~7mm < 25mm 位置触发器失明）：框角跳变
        触发跟随，六槽 direct 锚点拟合 M，先验框角随 Δθ 折叠更新。"""
        from step_testkit import recheck_frame

        rotated_yellow = _rotated_xy("T_YELLOW", 4.0)
        frame = board_frame(rotation_deg=4.0)
        explorer = FakeExplorer(
            frames={
                # 复检帧：红块落在旋转后的黄槽（占位与板一致）
                "placement_check": [
                    make_snapshot(
                        tray_slots=board_frame(rotation_deg=4.0).tray_slots
                        + (slot_obs("RED", rotated_yellow),)
                    )
                ],
            },
            default=lambda: frame,
        )
        ctx, compensation = _make_ctx(explorer)

        result = await _execute(ctx, explorer)

        assert result.failure is None
        assert result.confirmation.name == "CONFIRMED"
        assert len(compensation.follows) == 1
        assert compensation.follows[0].rotation_deg == pytest.approx(4.0, abs=1.0)
        # 先验框角随 M 折叠更新（5° + 4°）
        assert ctx.workspace.prior_frame_angle(WorkspaceObject.tray("黄")) == pytest.approx(
            FRAME_ANGLE_DEG + 4.0, abs=1.0
        )


# ─── 中止（不放置、不毒化） ───


class TestAbortOutcomes:
    @pytest.mark.asyncio
    async def test_misidentification_aborts_without_poisoning(self):
        """残留块冒充（89mm 实锤场景）：真黄槽缺测、候选在 89mm 外——位置偏离
        触发后五槽锚点拟合出「板未动」，候选不在板几何上 → 中止，不放置不写
        固连、补偿不跟随。"""
        yellow = TRAY_COLOR_PRIORS["YELLOW"]
        frame = board_frame(drop_colors=("YELLOW",), extra_slots=(yellow_at(yellow[0] + 0.089, yellow[1]),))
        explorer = FakeExplorer(default=lambda: frame)
        ctx, compensation = _make_ctx(explorer)

        result = await _execute(ctx, explorer)

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result.abort_reason.value == "misidentification"
        assert "pick" not in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        assert not any(ctx.workspace.is_tray_occupied(c) for c in ("红", "橙", "黄", "绿", "蓝", "紫"))
        assert ctx.workspace.placed_exclusions() == ()
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_insufficient_features_aborts(self):
        """锚点不足（帧仅 2 槽可匹配）：无法重建 → 中止该步，不勉强估计。"""
        yellow = TRAY_COLOR_PRIORS["YELLOW"]
        slots = (
            slot_obs("RED", TRAY_COLOR_PRIORS["RED"]),
            slot_obs("ORANGE", TRAY_COLOR_PRIORS["ORANGE"]),
            yellow_at(yellow[0] + 0.03, yellow[1]),  # 黄候选偏 30mm → 位置触发
        )
        explorer = FakeExplorer(default=lambda: make_snapshot(tray_slots=slots))
        ctx, compensation = _make_ctx(explorer)

        result = await _execute(ctx, explorer)

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result.abort_reason.value == "unreconstructable"
        assert "place" not in ctx.robot.calls
        assert compensation.follows == []


class TestAbortSpeech:
    @pytest.mark.asyncio
    async def test_abort_speech_names_reason(self):
        """中止播报带明确原因（误识别现形），不只笼统「位姿不确定」。"""
        yellow = TRAY_COLOR_PRIORS["YELLOW"]
        frame = board_frame(drop_colors=("YELLOW",), extra_slots=(yellow_at(yellow[0] + 0.089, yellow[1]),))
        explorer = FakeExplorer(default=lambda: frame)
        ctx, _ = _make_ctx(explorer)
        runner = AssemblyTaskRunner(ctx, make_cancel(), explorer=explorer, board_follow=ctx.follower)

        ok = await runner.execute_one(
            AssemblyTask(seq=1, block_color="红", target_color="黄"),
            total=1,
            motion=make_motion(ctx),
            session_id=_SESSION,
        )

        assert ok is False
        await ctx.announcer.wait_idle()  # 中止播报经 Announcer 异步串行播出（issue #340）
        assert any("疑似误识别" in text for text in ctx.speech.spoken)


# ─── 开局锚点对齐（workspace 层，不经 executor） ───


class TestGameStartAlignment:
    """开局锚点对齐（issue #273）：板在开局前被重摆时，补偿经验先对齐再生产。"""

    @staticmethod
    def _anchor_at(*, dx: float = 0.0):
        from embodied_agent.calibration.board.pose import SlotObservation

        return {
            key: SlotObservation(x_m=xy[0] + dx, y_m=xy[1], frame_angle_deg=FRAME_ANGLE_DEG)
            for key, xy in _TRAY_PRIORS.items()
        }

    @pytest.mark.asyncio
    async def test_aligns_when_board_moved_before_game(self):
        """板在开局前平移 40mm：建图是新的、锚点是旧的 → 比对出 M → 补偿跟随对齐。"""
        explorer = FakeExplorer()
        ctx, compensation = _make_ctx(explorer, anchor=self._anchor_at(dx=-0.04))

        result = await ctx.workspace.align_at_game_start()

        assert result == "aligned"
        assert len(compensation.follows) == 1
        assert compensation.follows[0].dx_m == pytest.approx(0.04, abs=0.005)

    @pytest.mark.asyncio
    async def test_bootstrap_when_anchor_missing(self):
        """无锚点（v3 旧经验）：按「板未动」默认假设以首局建图自举锚点。"""
        explorer = FakeExplorer()
        ctx, compensation = _make_ctx(explorer, anchor=None)

        result = await ctx.workspace.align_at_game_start()

        assert result == "bootstrap"
        assert compensation.board_anchor is not None
        assert len(compensation.board_anchor) == 6
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_noop_when_consistent(self):
        """锚点与建图一致：无事件、无跟随、无审计噪音。"""
        explorer = FakeExplorer()
        ctx, compensation = _make_ctx(explorer, anchor=self._anchor_at())

        result = await ctx.workspace.align_at_game_start()

        assert result == "noop"
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_failed_when_unreconstructable(self):
        """锚点与建图几何矛盾（对半分裂）：诚实声明失败，不勉强对齐。"""
        explorer = FakeExplorer()
        anchor = self._anchor_at()
        # 锚点三个槽平移 60mm、三个不动：与新建图（未动）对半矛盾
        for key in ("T_RED", "T_ORANGE", "T_YELLOW"):
            slot = anchor[key]
            anchor[key] = type(slot)(x_m=slot.x_m + 0.06, y_m=slot.y_m, frame_angle_deg=slot.frame_angle_deg)
        ctx, compensation = _make_ctx(explorer, anchor=anchor)

        result = await ctx.workspace.align_at_game_start()

        assert result == "failed"
        assert compensation.follows == []


# ─── 已放块仅中心进锚点（ADR 0013） ───


class TestPlacedBlockObservation:
    """已放块仅中心进全板锚点：遮挡缺测槽由块中心顶替（无框角），排除集随 M 变换。"""

    @pytest.mark.asyncio
    async def test_placed_block_marker_substitutes_occluded_slot(self):
        """板转 4° 且绿槽被已放红块遮挡缺测：红块中心落绿槽旋转预测容差内 →
        block_marker 锚点（无框角）顶替缺测槽，M 仍可重建并跟随。"""
        rotated_green = _rotated_xy("T_GREEN", 4.0)
        frame = board_frame(
            rotation_deg=4.0,
            drop_colors=("GREEN",),
            extra_slots=(slot_obs("RED", rotated_green, frame_angle_deg=None),),
        )
        explorer = FakeExplorer(default=lambda: frame)
        ctx, compensation = _make_ctx(explorer)
        ctx.workspace.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        ctx.workspace.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")

        result = await _execute(ctx, explorer)

        assert result.failure is None
        assert len(compensation.follows) == 1
        assert compensation.follows[0].rotation_deg == pytest.approx(4.0, abs=1.0)

    @pytest.mark.asyncio
    async def test_placed_exclusions_follow_board_transform(self):
        """排除集随 M 变换（issue #331 bug 修复口径延续）：板转 4° 后已放块
        排除圆心指向旋转后的绿槽位置。"""
        rotated_green = _rotated_xy("T_GREEN", 4.0)
        frame = board_frame(rotation_deg=4.0)
        explorer = FakeExplorer(default=lambda: frame)
        ctx, compensation = _make_ctx(explorer)
        ctx.workspace.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        ctx.workspace.record_block_on_slot(instance_id="B_RED_1", slot_id="T_GREEN", reason="placement_action")

        result = await _execute(ctx, explorer)

        assert result.failure is None
        assert len(compensation.follows) == 1
        # 首条排除点（红块→绿槽）随 M 旋转到新位置
        assert ctx.workspace.placed_exclusions()[0] == pytest.approx(rotated_green, abs=0.005)
