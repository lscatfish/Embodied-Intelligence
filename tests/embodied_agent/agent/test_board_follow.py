# SPDX-License-Identifier: Apache-2.0
"""板位姿跟随（issue #273，ADR 0011）：三信号触发 → 全板观测 → 跟随/中止 + 失败不毒化。

覆盖：位置偏离/框角跳变/同色歧义三触发器；constellation 一致跟随（先验+补偿同步）；
误识别现形与特征不足两种中止（不放置、不毒化 WorldState）；confirm FAILED 不再毒化。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly.prior import MappingStation
from embodied_agent.agent.tasks.assembly.step import AssemblyStepFailure
from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner
from embodied_agent.agent.workspace import AssemblyWorkspace, WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.vision.models import BlockObject, TrayObject
from embodied_agent.vision.service import SelectionCandidate, VisionSelectionResult
from robot_protocol.colors import to_zh

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import (  # noqa: E402
    FakeCompensation,
    RecordingRobot,
    StepEnv,
    VmHeightSeam,
    make_cancel,
    make_executor,
    make_follower,
)

# 复用 test_assembly_step_order 的点位与运动工厂
from test_assembly_step_order import (  # noqa: E402
    SOURCE_POSE,
    TARGET_POSE,
    make_motion,
)

# 六槽整板先验在 testkit_data 单点定义（中文色，2 行 × 3 列，槽距 85mm，框角 5°）；
# 本文件消费英文缝键（workspace 内部口径），由 TRAY_PRIORS 经 constellation_key 派生
# （#390/#678 唯一生产者），不新增第二张英文表
from testkit_data import FRAME_ANGLE_DEG, TRAY_PRIORS  # noqa: E402

_TRAY_PRIORS = {WorkspaceObject.tray(color).constellation_key: xy for color, xy in TRAY_PRIORS.items()}


class BoardFakeVision(VmHeightSeam):
    """目标区视觉 fake：单色选择结果与全板观测数据均可注入。

    高度 seam（VM 后端无存档语义）混入 VmHeightSeam（issue #637）。
    """

    def __init__(
        self,
        *,
        tray: TrayObject | None,
        candidates: list[TrayObject] | None = None,
        board: dict[str, list[TrayObject]] | None = None,
        blocks: dict[str, list[BlockObject]] | None = None,
        placed_ok: bool = True,
    ):
        self._tray = tray
        self._candidates = candidates if candidates is not None else ([tray] if tray is not None else [])
        self._board = board or {}
        self._blocks = blocks or {}
        self._placed_ok = placed_ok
        self.multi_calls = 0

    async def find_tray_detailed(self, color, pose, *, waypoint, **_kwargs):
        candidates = [
            SelectionCandidate(index=index, obj=obj, pixel=None) for index, obj in enumerate(self._candidates)
        ]
        return VisionSelectionResult(selected=self._tray, candidates=candidates, selection_reason="mock")

    async def find_block_detailed(self, color, pose, *, waypoint, **_kwargs):
        block = BlockObject(x=0.34, y=-0.21, z=0.10, angle=0.0, color=color, capture_pose=SOURCE_POSE)
        return VisionSelectionResult(selected=block, candidates=[], selection_reason="mock")

    async def detect_trays_multi(self, colors, pose, *, waypoint):
        self.multi_calls += 1
        return {color: self._board.get(color, []) for color in colors}

    async def detect_blocks_multi(self, colors, pose, *, waypoint, purpose=None):
        return {color: self._blocks.get(color, []) for color in colors}

    async def confirm_placed(self, color, pose, *, waypoint, **_kwargs):
        return self._placed_ok

    def base_position(self, obj):
        return (obj.x, obj.y)


def _tray(color: str, x: float, y: float, angle: float = FRAME_ANGLE_DEG) -> TrayObject:
    return TrayObject(x=x, y=y, z=0.10, angle=angle, color=color, capture_pose=TARGET_POSE)


def _board_at(*, dx: float = 0.0, dy: float = 0.0, angle: float = FRAME_ANGLE_DEG) -> dict[str, list[TrayObject]]:
    """全板观测：六槽位于 先验 + (dx, dy) 处（平移场景）。键为中文色（检测口径）。"""
    return {
        to_zh(key.removeprefix("T_")): [_tray(to_zh(key.removeprefix("T_")), xy[0] + dx, xy[1] + dy, angle)]
        for key, xy in _TRAY_PRIORS.items()
    }


def _board_rotated(rotation_deg: float) -> dict[str, list[TrayObject]]:
    """全板观测（独立真值）：整板绕板心旋转，槽位与框角随动（物理一致）。"""
    cx = sum(xy[0] for xy in _TRAY_PRIORS.values()) / 6
    cy = sum(xy[1] for xy in _TRAY_PRIORS.values()) / 6
    theta = math.radians(rotation_deg)
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    board = {}
    for key, (x, y) in _TRAY_PRIORS.items():
        color = to_zh(key.removeprefix("T_"))
        rx, ry = x - cx, y - cy
        board[color] = [
            _tray(color, cx + rx * cos_t - ry * sin_t, cy + rx * sin_t + ry * cos_t, FRAME_ANGLE_DEG + rotation_deg)
        ]
    return board


def _slot_rotated(key: str, rotation_deg: float) -> tuple[float, float]:
    """单槽绕板心旋转后的位置（与 _board_rotated 同真值）。"""
    cx = sum(xy[0] for xy in _TRAY_PRIORS.values()) / 6
    cy = sum(xy[1] for xy in _TRAY_PRIORS.values()) / 6
    theta = math.radians(rotation_deg)
    rx, ry = _TRAY_PRIORS[key][0] - cx, _TRAY_PRIORS[key][1] - cy
    return (cx + rx * math.cos(theta) - ry * math.sin(theta), cy + rx * math.sin(theta) + ry * math.cos(theta))


def _make_ctx(*, tray, candidates=None, board=None, blocks=None, placed_ok=True, anchor=None):
    robot = RecordingRobot()
    vision = BoardFakeVision(tray=tray, candidates=candidates, board=board, blocks=blocks, placed_ok=placed_ok)
    ctx = StepEnv(robot, vision)
    compensation = FakeCompensation(anchor=anchor)
    ctx.compensation = compensation
    ctx.workspace = AssemblyWorkspace(compensation, log=ctx.log)
    for key, xy in _TRAY_PRIORS.items():
        ctx.workspace.record_mapping(
            WorkspaceObject.tray(to_zh(key.removeprefix("T_"))), xy, frame_angle_deg=FRAME_ANGLE_DEG
        )
    ctx.follower = make_follower(robot, vision, ctx.workspace)
    return ctx, compensation


class TestPositionDeviationTrigger:
    @pytest.mark.asyncio
    async def test_board_moved_follows_and_places(self):
        """板平移 30mm：位置偏离触发 → 全板观测一致 → 跟随（先验+补偿同步），照常放置。"""
        tray = _tray("黄", 0.47 + 0.03, 0.40)
        ctx, compensation = _make_ctx(tray=tray, board=_board_at(dx=0.03))

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is None
        assert len(compensation.follows) == 1
        assert compensation.follows[0].dx_m == pytest.approx(0.03, abs=0.005)
        # 建图先验随 M 更新
        assert ctx.workspace.prior_positions(WorkspaceObject.tray("黄"))[0][0] == pytest.approx(0.50, abs=0.005)
        assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == {"黄"}

    @pytest.mark.asyncio
    async def test_no_trigger_no_observation(self):
        """选中位置/框角都在容差内：无触发、零观测开销。"""
        tray = _tray("黄", 0.47, 0.40)
        ctx, compensation = _make_ctx(tray=tray, board=_board_at())

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is None
        assert ctx.vision.multi_calls == 0
        assert compensation.follows == []


class TestAbortOutcomes:
    @pytest.mark.asyncio
    async def test_misidentification_aborts_without_poisoning(self):
        """残留块冒充（89mm 实锤场景）：全板观测显示板未动、选中候选不在板几何上
        → 中止该步，不放置、不写 WorldState、补偿不跟随。"""
        residual = _tray("黄", 0.47 + 0.089, 0.40)  # 残留在邻槽的块被当成黄托盘
        ctx, compensation = _make_ctx(tray=residual, board=_board_at())  # 全板观测：板未动

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert result.failure is not None
        assert "pick" not in ctx.robot.calls
        assert "place" not in ctx.robot.calls
        assert not any(ctx.workspace.is_tray_occupied(c) for c in ("红", "橙", "黄", "绿", "蓝", "紫"))
        assert ctx.workspace.placed_exclusions() == ()
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_insufficient_features_aborts(self):
        """全板观测只检到 2 槽（遮挡）：无法重建 → 中止该步，不勉强估计。"""
        tray = _tray("黄", 0.47 + 0.03, 0.40)
        partial = {color: objects for color, objects in _board_at(dx=0.03).items() if color in ("红", "橙")}
        ctx, compensation = _make_ctx(tray=tray, board=partial)

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.TRAY_POSE_UNCERTAIN
        assert "place" not in ctx.robot.calls
        assert compensation.follows == []


class TestAmbiguityTrigger:
    @pytest.mark.asyncio
    async def test_ambiguity_resolved_by_constellation(self):
        """同色多候选（真槽 + 40mm 外残留块）：歧义触发 → 全板观测裁决出在板几何上的真槽。"""
        true_slot = _tray("黄", 0.47, 0.40)
        residual = _tray("黄", 0.47 + 0.04, 0.40)
        ctx, _ = _make_ctx(
            tray=residual,  # 既有消歧取先验最近者之外的候选时可能选中残留块
            candidates=[residual, true_slot],
            board=_board_at(),
        )

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is None
        # 裁决后放置目标 = 真槽位置（排除集记录的是裁决后的托盘位置）
        assert ctx.workspace.placed_exclusions()[-1] == pytest.approx((0.47, 0.40), abs=1e-9)


class TestFrameAngleTrigger:
    @pytest.mark.asyncio
    async def test_frame_angle_jump_triggers_follow(self):
        """纯旋转（板绕心转 4°，槽位偏移 ~7mm < 25mm 位置触发器失明）：框角跳变触发跟随。"""
        x, y = _slot_rotated("T_YELLOW", 4.0)
        tray = _tray("黄", x, y, angle=FRAME_ANGLE_DEG + 4.0)
        ctx, compensation = _make_ctx(tray=tray, board=_board_rotated(4.0))

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is None
        assert len(compensation.follows) == 1
        assert compensation.follows[0].rotation_deg == pytest.approx(4.0, abs=1.0)
        # 先验框角随 M 折叠更新
        assert ctx.workspace.prior_frame_angle(WorkspaceObject.tray("黄")) == pytest.approx(
            FRAME_ANGLE_DEG + 4.0, abs=1.0
        )


class TestAbortSpeech:
    @pytest.mark.asyncio
    async def test_abort_speech_names_reason(self):
        """中止播报带明确原因（误识别现形），不只笼统「位姿不确定」。"""
        residual = _tray("黄", 0.47 + 0.089, 0.40)
        ctx, _ = _make_ctx(tray=residual, board=_board_at())
        runner = AssemblyTaskRunner(ctx, make_cancel(), board_follow=ctx.follower)

        outcome = await runner.execute_one(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            total=1,
            motion=make_motion(ctx),
        )

        assert outcome.status == "skipped"  # 板位姿中止 → skipped（issue #1809 逐步状态）
        await ctx.announcer.wait_idle()  # 中止播报经 Announcer 异步串行播出（issue #340）
        assert any("疑似误识别" in text for text in ctx.speech.spoken)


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
        tray = _tray("黄", 0.47 + 0.04, 0.40)
        ctx, compensation = _make_ctx(tray=tray, board=_board_at(), anchor=self._anchor_at(dx=-0.04))

        result = await ctx.workspace.align_at_game_start()

        assert result == "aligned"
        assert len(compensation.follows) == 1
        assert compensation.follows[0].dx_m == pytest.approx(0.04, abs=0.005)

    @pytest.mark.asyncio
    async def test_bootstrap_when_anchor_missing(self):
        """无锚点（v3 旧经验）：按「板未动」默认假设以首局建图自举锚点。"""
        tray = _tray("黄", 0.47, 0.40)
        ctx, compensation = _make_ctx(tray=tray, board=_board_at(), anchor=None)

        result = await ctx.workspace.align_at_game_start()

        assert result == "bootstrap"
        assert compensation.board_anchor is not None
        assert len(compensation.board_anchor) == 6
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_noop_when_consistent(self):
        """锚点与建图一致：无事件、无跟随、无审计噪音。"""
        tray = _tray("黄", 0.47, 0.40)
        ctx, compensation = _make_ctx(tray=tray, board=_board_at(), anchor=self._anchor_at())

        result = await ctx.workspace.align_at_game_start()

        assert result == "noop"
        assert compensation.follows == []

    @pytest.mark.asyncio
    async def test_failed_when_unreconstructable(self):
        """锚点与建图几何矛盾（对半分裂）：诚实声明失败，不勉强对齐。"""
        tray = _tray("黄", 0.47, 0.40)
        anchor = self._anchor_at()
        # 锚点三个槽平移 60mm、三个不动：与新建图（未动）对半矛盾
        for key in ("T_RED", "T_ORANGE", "T_YELLOW"):
            slot = anchor[key]
            anchor[key] = type(slot)(x_m=slot.x_m + 0.06, y_m=slot.y_m, frame_angle_deg=slot.frame_angle_deg)
        ctx, compensation = _make_ctx(tray=tray, board=_board_at(), anchor=anchor)

        result = await ctx.workspace.align_at_game_start()

        assert result == "failed"
        assert compensation.follows == []


class TestMarkPlacedFix:
    @pytest.mark.asyncio
    async def test_failed_confirmation_does_not_poison_world(self):
        """复检 FAILED：占用保护保留（目标位不再触碰），但不写 placed_positions——
        位置未知，写入即毒化「就近已放置排除」（issue #273 修复失败也毒化）。"""
        tray = _tray("黄", 0.47, 0.40)
        ctx, _ = _make_ctx(tray=tray, board=_board_at(), placed_ok=False)

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is AssemblyStepFailure.PLACEMENT_FAILED
        assert ctx.workspace.is_tray_occupied("黄")
        assert ctx.workspace.placed_exclusions() == ()


class TestPlacedBlockObservation:
    """已放块仅中心进全板观测（ADR 0013）：遮挡缺测槽由块中心顶替，排除集随 M 变换。"""

    @pytest.mark.asyncio
    async def test_placed_block_center_substitutes_occluded_slot(self):
        """绿槽被已放红块遮挡缺测：块中心（frame_angle=None）顶替该槽观测点，M 仍可重建。"""
        tray = _tray("黄", 0.47 + 0.03, 0.40)
        board = {color: objects for color, objects in _board_at(dx=0.03).items() if color != "绿"}
        green_x, green_y = _TRAY_PRIORS["T_GREEN"]
        blocks = {
            "红": [BlockObject(x=green_x + 0.03, y=green_y, z=0.10, angle=44.0, color="红", capture_pose=TARGET_POSE)]
        }
        ctx, compensation = _make_ctx(tray=tray, board=board, blocks=blocks)
        ctx.workspace.record_placement("红", "绿", (green_x + 0.03, green_y), confirmed=True)

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=2, block_color="蓝", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is None
        assert len(compensation.follows) == 1
        assert compensation.follows[0].dx_m == pytest.approx(0.03, abs=0.005)

    @pytest.mark.asyncio
    async def test_placed_exclusions_follow_board_transform(self):
        """排除集随 M 变换（issue #331 bug 修复）：板平移后已放块排除圆心指向新位置。"""
        tray = _tray("黄", 0.47 + 0.03, 0.40)
        green_x, green_y = _TRAY_PRIORS["T_GREEN"]
        ctx, compensation = _make_ctx(tray=tray, board=_board_at(dx=0.03))
        ctx.workspace.record_placement("红", "绿", (green_x, green_y), confirmed=True)

        result = await make_executor(ctx.robot, ctx.vision, ctx.workspace, ctx.log, follower=ctx.follower).execute(
            AssemblyTask(seq=2, block_color="蓝", target_kind="tray", target_color="黄"), motion=make_motion(ctx)
        )

        assert result.failure is None
        assert len(compensation.follows) == 1
        # 首条排除点（红块→绿槽）随 M 平移到新位置；末条是本步新放的块（未随板）
        assert ctx.workspace.placed_exclusions()[0] == pytest.approx((green_x + 0.03, green_y), abs=0.005)


# ─── 等高任务几何板锚点（issue #1813 工包 C）：SUPPORT_BLOCK 表面解算 + 层判别 ───

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    FOCAL,
    HEIGHT,
    WIDTH,
    consistent_detection,
    flange_pose,
    synthetic_tiers,
)

from embodied_agent.calibration.board.observation import observe_board  # noqa: E402
from embodied_agent.camera.model import GlobalCameraModel  # noqa: E402
from embodied_agent.camera.store import PlaneArchives, StoredCameraModel  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectionBatch  # noqa: E402
from embodied_agent.vision.surface_geometry import (  # noqa: E402
    ObservationSurface,
    TaskGeometry,
    build_task_geometry,
)

_SLOT_TOUCH = ANCHOR_TOUCH - 0.03
_BLOCK_HEIGHT = ANCHOR_TOUCH - _SLOT_TOUCH
_OBS_POSE = flange_pose()


def _board_geometry() -> TaskGeometry:
    return build_task_geometry(
        StoredCameraModel(
            model=GlobalCameraModel.calibrate(
                synthetic_tiers(),
                reference_pose=_OBS_POSE,
                anchor_touch_z=ANCHOR_TOUCH,
                focal_px=FOCAL,
                image_size=(WIDTH, HEIGHT),
            ),
            plane_archives=PlaneArchives(slot_floor_touch_z=_SLOT_TOUCH, table_touch_z=0.09),
            calibrated_at="",
            revision_id="r",
            content_sha256="c",
            fingerprint="fp-board-surface",
        )
    )


class SurfaceBoardVision:
    """板观测 fake：槽检出空（触发块顶替）、块检出注入表面批次（角点经投影 oracle）。"""

    def __init__(self, blocks_by_color: dict[str, OpenCVDetectionBatch]):
        self._blocks = blocks_by_color
        self.surface_calls: list[str] = []
        self.legacy_calls = 0

    async def detect_trays_multi(self, colors, pose, *, waypoint):
        return {color: [] for color in colors}

    async def detect_blocks_multi(self, colors, pose, *, waypoint, purpose=None):
        self.legacy_calls += 1
        return {color: [] for color in colors}

    async def detect_blocks_on_surface(self, colors, pose, *, waypoint, geometry, surface):
        self.surface_calls.append(surface.value)
        return {
            color: self._blocks.get(color, OpenCVDetectionBatch(objects=[], detections=[], image_path=""))
            for color in colors
        }


def _surface_batch(world_xy, geometry, *, surface=ObservationSurface.SUPPORT_BLOCK, color="红"):
    """真层候选批次：角点经投影 oracle 落像素，objects 为同源业务对象。"""
    contact = geometry.contact_z(surface)
    det = consistent_detection(world_xy, plane_touch_z=contact, pose=_OBS_POSE)
    block = BlockObject(x=world_xy[0], y=world_xy[1], z=contact, angle=0.0, color=color, capture_pose=_OBS_POSE)
    return OpenCVDetectionBatch(objects=[block], detections=[det], image_path="/fake/board.jpg", plane=surface.value)


class _PoseRobot:
    async def get_pose(self):
        return _OBS_POSE


class TestObserveBoardSurfaceAnchors:
    """geometry 在场：已放块锚点走 SUPPORT_BLOCK 表面解算，叠放上层不混入槽锚点。"""

    @pytest.mark.asyncio
    async def test_geometry_route_anchors_on_support_surface(self):
        """底层块顶替缺测槽（仅中心）；表面路径被调、旧逐检测估高路径不被调。"""
        geometry = _board_geometry()
        block_xy = (0.42, -0.20)
        vision = SurfaceBoardVision({"红": _surface_batch(block_xy, geometry)})
        observation = await observe_board(
            robot=_PoseRobot(),
            vision=vision,
            colors=["红", "橙", "黄", "绿", "蓝", "紫"],
            waypoint="obs",
            slot_prior=lambda _key: None,
            placed=[("红", "黄")],
            geometry=geometry,
        )
        assert vision.surface_calls == ["support_block"]
        assert vision.legacy_calls == 0
        anchored = observation.pool["T_YELLOW"]
        assert (anchored.x_m, anchored.y_m) == pytest.approx(block_xy, abs=0.001)
        assert anchored.frame_angle_deg is None  # 块观测仅中心（ADR 0013）

    @pytest.mark.asyncio
    async def test_stacked_upper_candidate_not_mixed_into_slot_anchor(self):
        """同色两候选（底层真层 + 叠放上层错层）：层判别只留底层，锚点不被上层顶替。"""
        geometry = _board_geometry()
        bottom_xy = (0.42, -0.20)
        stacked_xy = (0.426, -0.204)
        bottom = _surface_batch(bottom_xy, geometry, surface=ObservationSurface.SUPPORT_BLOCK)
        stacked = _surface_batch(stacked_xy, geometry, surface=ObservationSurface.STACK_TOP)
        merged = OpenCVDetectionBatch(
            objects=[*stacked.objects, *bottom.objects],
            detections=[*stacked.detections, *bottom.detections],
            image_path="/fake/board.jpg",
        )
        vision = SurfaceBoardVision({"红": merged})
        observation = await observe_board(
            robot=_PoseRobot(),
            vision=vision,
            colors=["黄"],
            waypoint="obs",
            slot_prior=lambda _key: None,
            placed=[("红", "黄")],
            geometry=geometry,
        )
        anchored = observation.pool["T_YELLOW"]
        assert (anchored.x_m, anchored.y_m) == pytest.approx(bottom_xy, abs=0.001)  # 上层被层判别过滤

    @pytest.mark.asyncio
    async def test_geometry_absent_keeps_legacy_estimation_route(self):
        """geometry 缺省：旧逐检测估高路径行为不变（补偿会话等既有调用方）。"""
        vision = SurfaceBoardVision({})
        await observe_board(
            robot=_PoseRobot(),
            vision=vision,
            colors=["黄"],
            waypoint="obs",
            slot_prior=lambda _key: None,
            placed=[("红", "黄")],
        )
        assert vision.legacy_calls == 1
        assert vision.surface_calls == []


class TestObserveBoardPlacedExclusion:
    """#1943：槽候选先过已放块位置排除——已放实体块冒充同色槽不进池。

    相机实机化（#1936）后主位视角下实体方块会触发同色槽检测：恢复搜索的
    全板观测若不排除，已放块既会在首站冒充目标槽（搜索提前收工、裁决误识别
    中止），也会污染拼板池（板位姿被多数原则否决）。排除集 = 放置记录坐标，
    与正路 find_tray 同一份数据同一套算法（select_candidates）。
    """

    @pytest.mark.asyncio
    async def test_placed_block_masquerade_excluded_from_pool(self):
        """红「槽」候选 = 已放红块位置（黄槽处，红槽先验 85mm 外）→ 命中排除集剔除。"""
        yellow = _TRAY_PRIORS["T_YELLOW"]
        masquerade = [_tray("红", yellow[0], yellow[1])]
        vision = BoardFakeVision(tray=None, board={"红": masquerade})
        observation = await observe_board(
            robot=_PoseRobot(),
            vision=vision,
            colors=["红"],
            waypoint="obs",
            slot_prior=lambda _key: _TRAY_PRIORS["T_RED"],
            exclude_near=[yellow],
        )
        assert "T_RED" not in observation.pool
        assert "红" not in observation.trays

    @pytest.mark.asyncio
    async def test_true_slot_survives_exclusion(self):
        """排除点在别处（黄槽处的红块）：真红槽候选不受影响，带框角进池。"""
        red = _TRAY_PRIORS["T_RED"]
        vision = BoardFakeVision(tray=None, board={"红": [_tray("红", red[0], red[1])]})
        observation = await observe_board(
            robot=_PoseRobot(),
            vision=vision,
            colors=["红"],
            waypoint="obs",
            slot_prior=lambda _key: red,
            exclude_near=[_TRAY_PRIORS["T_YELLOW"]],
        )
        assert observation.pool["T_RED"].frame_angle_deg is not None

    @pytest.mark.asyncio
    async def test_placed_substitution_position_excludes_masquerade(self):
        """#1949：placed 块当帧位置回填排除——调用方排除集缺失/停旧坐标（局中板动）
        时，红槽双候选（真红袋 + placed 红块冒充）中的冒充者被块检测当帧位置自行
        排除，真红袋带框角进池，黄槽顶替照常。"""
        yellow = _TRAY_PRIORS["T_YELLOW"]
        red = _TRAY_PRIORS["T_RED"]
        vision = BoardFakeVision(
            tray=None,
            board={"红": [_tray("红", yellow[0], yellow[1]), _tray("红", red[0], red[1])]},
            blocks={
                "红": [BlockObject(x=yellow[0], y=yellow[1], z=0.13, angle=5.0, color="红", capture_pose=TARGET_POSE)]
            },
        )
        observation = await observe_board(
            robot=_PoseRobot(),
            vision=vision,
            colors=["红"],
            waypoint="obs",
            slot_prior=lambda _key: red,
            placed=[("红", "黄")],
            # 故意不传 exclude_near：调用方排除集失效（板动后旧坐标）形态
        )
        assert observation.pool["T_RED"].x_m == pytest.approx(red[0])
        assert observation.pool["T_RED"].frame_angle_deg is not None
        assert observation.pool["T_YELLOW"].x_m == pytest.approx(yellow[0])  # 顶替照常
        assert observation.pool["T_YELLOW"].frame_angle_deg is None

    @pytest.mark.asyncio
    async def test_follow_observation_applies_placed_exclusion(self):
        """board_follow 差异面注入（#1943）：观测排掉工作区已放块位置上的冒充槽，
        缺测槽仍由已放块中心顶替（ADR 0013 不变）。"""
        yellow = _TRAY_PRIORS["T_YELLOW"]
        robot = RecordingRobot()
        vision = BoardFakeVision(
            tray=None,
            board={"红": [_tray("红", yellow[0], yellow[1])]},  # 已放红块冒充红槽
            blocks={
                "红": [BlockObject(x=yellow[0], y=yellow[1], z=0.13, angle=5.0, color="红", capture_pose=TARGET_POSE)]
            },
        )
        workspace = AssemblyWorkspace(FakeCompensation(), log=lambda *_args: None)
        for key, xy in _TRAY_PRIORS.items():
            workspace.record_mapping(
                WorkspaceObject.tray(to_zh(key.removeprefix("T_"))), xy, frame_angle_deg=FRAME_ANGLE_DEG
            )
        workspace.record_placement("红", "黄", yellow, confirmed=True)
        follower = make_follower(robot, vision, workspace)

        observation = await follower.observe_board_at(
            MappingStation(waypoint="target_area_obs", calibration_owner="target_area_obs", detects="tray")
        )

        assert "T_RED" not in observation.pool  # 冒充槽被位置排除
        anchored = observation.pool["T_YELLOW"]  # 红块占的黄槽由块中心顶替
        assert (anchored.x_m, anchored.y_m) == pytest.approx(yellow, abs=0.001)
        assert anchored.frame_angle_deg is None
