# SPDX-License-Identifier: Apache-2.0
"""任务二显式动作序列 L2 测试（工包 E，issue #1814）。

等高形态（OpenCV 后端 + 平面存档 + 归中测量接线）下 executor 驱动
``AssemblySequence`` 的 tray/stack 两类序列：

- N+0 入槽 / N+1 叠放成功路径与关系提交（confirm_support / record_stack）；
- 红块在黄槽承载解析（承载现拍用 SUPPORT_BLOCK 表面 + 入槽记录 hint，不用红槽）；
- 两层不可见失败（持块 phase 留痕）、复检失败 attempted 占用保留、
  重复源/承载占用/承载未验证拒绝；
- task 层 N+2 卡片顺序驱动（第三个叠放因承载占用 blocked）。

替身纪律：fake 只伪造检测/测量 I/O（世界观测注入、失败旋钮），候选选择/
高度组装/叠放目标组装/足迹投影全部复用生产纯函数（select_unique_candidate /
assemble_* / stack_target / support_footprint）；CenteredMeasurement 用真对象
（effective_model=None → 单拍模式，聚焦序列编排而非双拍——双拍行为已由
test_centered_measurement 锁定）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from embodied_agent.agent.tasks.assembly.models import AssemblyPhase
from embodied_agent.agent.tasks.assembly.report import StepOutcome
from embodied_agent.agent.tasks.assembly.sequence import AssemblySequenceError
from embodied_agent.agent.tasks.assembly.step import AssemblyStepExecutor, AssemblyStepFailure
from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner
from embodied_agent.ai.models import AssemblyResult, AssemblyTask
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationSnapshot
from embodied_agent.motion.flows.task2 import Task2Motion
from embodied_agent.motion.optical_centering import CenteredMeasurement
from embodied_agent.vision.models import BlockObject, TrayObject
from embodied_agent.vision.service import (
    VisionSelectionResult,
    assemble_pick_target,
    assemble_place_target,
    select_candidates,
    select_unique_candidate,
)
from embodied_agent.vision.surface_geometry import (
    ObservationSurface,
    SurfaceMeasurement,
    TaskGeometry,
    stack_target,
)

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import RecordingRobot, StepEnv, make_cancel  # noqa: E402
from testkit_data import SOURCE_OBS, SOURCE_POSE, TARGET_OBS, goto  # noqa: E402

# ─── 场景常量（等高世界：台面/槽底/块高，米） ───

TABLE_TOUCH = 0.09
SLOT_TOUCH = 0.11
BLOCK_HEIGHT = 0.04
SOURCE_TOP = TABLE_TOUCH + BLOCK_HEIGHT
SUPPORT_TOP = SLOT_TOUCH + BLOCK_HEIGHT
STACK_TOP = SLOT_TOUCH + 2 * BLOCK_HEIGHT

SOURCE_XY = (0.30, -0.20)  # 源区块世界位
TRAY_XY = (0.31, 0.41)  # 黄槽位（红块入黄槽后的落点）
SOURCE_ANGLE = 10.0  # 源块精拍角（CarriedOrientation.source_angle 来源）
SUPPORT_ANGLE = 30.0  # 承载块（槽内红块）当前观测角


class _IdentityProjectionModel:
    """假全局相机模型：transform_points 恒等（像素即世界 mm）——只伪造投影 I/O。

    足迹投影（project_footprint → model.transform_points）是生产函数，本替身
    只提供「corners_px 即世界 mm」的投影数据源，不复刻投影数学。
    """

    @staticmethod
    def transform_points(points, *, capture_pose, plane_touch_z):  # noqa: ARG004
        return [(float(u), float(v)) for u, v in points]


GEOMETRY = TaskGeometry(
    model=_IdentityProjectionModel(),
    fingerprint="fp-sequence-l2",
    table_touch_z_m=TABLE_TOUCH,
    slot_touch_z_m=SLOT_TOUCH,
    block_height_m=BLOCK_HEIGHT,
)


def _corners_px(xy: tuple[float, float]) -> list[tuple[float, float]]:
    """世界 xy（米）→ 假模型恒等口径的角点像素（世界 mm，正方形序）。"""
    half = 15.0  # 30mm 块半边
    cx, cy = xy[0] * 1000.0, xy[1] * 1000.0
    return [(cx - half, cy - half), (cx + half, cy - half), (cx + half, cy + half), (cx - half, cy + half)]


class SurfaceSequenceVision:
    """等高序列视觉 fake：检测/测量按注入世界观测返回，选择与组装复用生产纯函数。

    旋钮（均只伪造 I/O 结果，不复刻判定规则）：

    - ``source_visible`` / ``support_visible``：表面定位候选可见性（False → 空检出）；
    - ``measure_failures``：{surface.value: failure 词}——注入指定表面测量的失败类别；
    - ``stack_land_xy``：S+2H 复检测得的上层块落点（缺省 = 承载位，即完美对齐）。
    """

    def __init__(
        self,
        *,
        source_visible: bool = True,
        support_visible: bool = True,
        measure_failures: dict[str, str] | None = None,
        support_xy: tuple[float, float] = TRAY_XY,
    ):
        self._source_visible = source_visible
        self._support_visible = support_visible
        self._measure_failures = measure_failures or {}
        self._support_xy = support_xy
        self.surface_calls: list[tuple[str, ObservationSurface, tuple | None]] = []
        self.measure_calls: list[tuple[str, ObservationSurface, tuple]] = []

    # ─── 等高接线 ───

    def surface_tasks_available(self) -> bool:
        return True

    def geometry_snapshot(self) -> TaskGeometry:
        return GEOMETRY

    def effective_model(self):
        return None  # CenteredMeasurement 走单拍模式（双拍行为由 test_centered_measurement 锁定）

    def slot_floor_touch_z(self):
        # CenteredMeasurement.find_tray 的双拍前提探针（本场景恒单拍，仅提供存档值）
        return SLOT_TOUCH

    # ─── 定位 ───

    async def find_tray_detailed(self, color, pose, *, waypoint, hint_xy=None, exclude_near=None):
        tray = TrayObject(x=TRAY_XY[0], y=TRAY_XY[1], z=SLOT_TOUCH, angle=5.0, color=color, capture_pose=pose)
        return select_candidates([tray], hint_xy=hint_xy, exclude_near=exclude_near)

    async def find_block_on_surface(self, color, pose, *, waypoint, geometry, surface, hint_xy=None, exclude_near=None):
        self.surface_calls.append((color, surface, hint_xy))
        visible = self._source_visible if surface is ObservationSurface.SOURCE_BLOCK else self._support_visible
        if not visible:
            return VisionSelectionResult(selected=None, candidates=[], selection_reason="not_found")
        xy = SOURCE_XY if surface is ObservationSurface.SOURCE_BLOCK else self._support_xy
        angle = SOURCE_ANGLE if surface is ObservationSurface.SOURCE_BLOCK else SUPPORT_ANGLE
        obj = BlockObject(x=xy[0], y=xy[1], z=geometry.contact_z(surface), angle=angle, color=color, capture_pose=pose)
        return select_unique_candidate(
            [obj], hint_xy=hint_xy, pixels=[{"corners_px": _corners_px(xy)}], exclude_near=exclude_near
        )

    # ─── 测量 ───

    async def measure_block_on_surface(
        self, color, capture_pose, *, waypoint, geometry, surface, expected_xy, support=None, reference_angle_deg=None
    ):
        self.measure_calls.append((color, surface, expected_xy))
        failure = self._measure_failures.get(surface.value)
        if failure is not None:
            return SurfaceMeasurement(
                surface=surface,
                selected=None,
                pixel=None,
                image_path=f"/fake/measure-{surface.value}-failed.jpg",
                distance_m=None,
                assessment=None,
                failure=failure,
            )
        # 世界自洽（#1892 角度门）：入槽复检（带槽角参照）的块与槽对齐；
        # 承载复测（无参照）保持承载块常量角
        if reference_angle_deg is not None:
            angle = reference_angle_deg
        else:
            angle = SUPPORT_ANGLE if surface is ObservationSurface.SUPPORT_BLOCK else SOURCE_ANGLE
        obj = BlockObject(
            x=expected_xy[0],
            y=expected_xy[1],
            z=geometry.contact_z(surface),
            angle=angle,
            color=color,
            capture_pose=capture_pose,
        )
        return SurfaceMeasurement(
            surface=surface,
            selected=obj,
            pixel={"corners_px": _corners_px(expected_xy)},
            image_path=f"/fake/measure-{surface.value}.jpg",
            distance_m=0.0,
            assessment=None,
            failure=None,
        )

    # ─── 组装（复用生产单点） ───

    def base_position(self, obj):
        return (obj.x, obj.y)

    def build_pick_target(self, block, *, press_m):
        return assemble_pick_target(block, press_m=press_m, table_touch_z=TABLE_TOUCH, block_height_m=BLOCK_HEIGHT)

    def build_place_target(self, tray, *, press_m=None):
        return assemble_place_target(tray, block_height_m=BLOCK_HEIGHT, press_m=press_m)

    def build_stack_target(self, support, *, geometry, press_m=None):
        return stack_target(support, geometry, press_m=press_m)


class _StackMotion(Task2Motion):
    """真 Task2Motion + 持块定向放置留痕（place_on_block 的 target/carried 断言用）。"""

    def __init__(self, robot):
        super().__init__(robot, _snapshot())

    async def place_on_block(self, target, carried) -> bool:
        self._robot.calls.append(("place_on_block", target, carried))
        return True


def _snapshot() -> MotionConfigurationSnapshot:
    return MotionConfigurationSnapshot(
        revision=1,
        assignments={action.id: action.default_profile for action in ACTION_CATALOG},
        confirmations=(),
    )


def _make_env(vision: SurfaceSequenceVision):
    robot = RecordingRobot()  # AWAY_POSE：远离两区观察位，goto 不被跳过（顺序断言前提）
    env = StepEnv(robot, vision)
    measurement = CenteredMeasurement(robot=robot, vision=vision)
    executor = AssemblyStepExecutor(
        robot=robot,
        vision=vision,
        workspace=env.workspace,
        log=env.log,
        cancel=make_cancel(),
        measurement=measurement,
    )
    motion = _StackMotion(robot)
    return SimpleNamespace(
        robot=robot, vision=vision, env=env, executor=executor, motion=motion, measurement=measurement
    )


def _confirm_red_in_yellow(ws) -> None:
    """预置：红块已入黄槽并通过 S+H 证据确认承载资格。"""
    ws.record_placement("红", "黄", TRAY_XY, confirmed=True)
    ws.confirm_support("红", TRAY_XY)


_TRAY_TASK = AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")
_STACK_TASK = AssemblyTask(seq=2, block_color="青", target_kind="block", target_color="红")


class TestTraySequence:
    """N+0 入槽步（等高显式序列）。"""

    @pytest.mark.asyncio
    async def test_success_commits_tray_relation_and_support(self):
        scene = _make_env(SurfaceSequenceVision())

        result = await scene.executor.execute(_TRAY_TASK, motion=scene.motion)

        assert result.failure is None
        assert result.confirmation is not None and result.confirmation.value == "confirmed"
        # 动作顺序：托盘定位（goto target）→ 源定位（goto source）→ pick → place → 复检（reobserve）
        assert scene.robot.calls[:4] == [
            goto(TARGET_OBS),
            goto(SOURCE_OBS),
            "pick",
            "place",
        ]
        # 提交槽关系：位置可信 + 承载资格（S+H 表面证据）
        assert scene.env.workspace.placement_of("红") == "黄"
        support = scene.env.workspace.support_for_color("红")
        assert support is not None and support.xy_m == TRAY_XY
        assert scene.env.workspace.placed_exclusions() == (TRAY_XY,)
        # SP-3：S+H 复检帧关联进本步结果（落盘帧不丢关联）
        assert result.recheck_image_paths == ("/fake/measure-support_block.jpg",)

    @pytest.mark.asyncio
    async def test_recheck_failure_keeps_attempted_occupation(self):
        """S+H 复检失败：占用保留、不写位置、承载资格不提交（不得重放空位）。"""
        scene = _make_env(SurfaceSequenceVision(measure_failures={"support_block": "position_out_of_tolerance"}))

        result = await scene.executor.execute(_TRAY_TASK, motion=scene.motion)

        assert result.failure is AssemblyStepFailure.PLACEMENT_FAILED
        ws = scene.env.workspace
        assert ws.is_tray_occupied("黄")
        assert ws.placed_exclusions() == ()
        assert ws.support_for_color("红") is None

    @pytest.mark.asyncio
    async def test_same_color_tray_recheck_confirms_via_layer_evidence(self):
        """等高同色入槽（块色=槽色）确认路：同色块顶与槽面印刷由 C 层判别区分。

        依赖假设：assess_block_surface 在 SUPPORT_BLOCK 假设（同色块顶 S+H、本色
        30/28 边长）与 SLOT 替代层（六色槽面 30mm）间有区分度——区分成立即
        S+H 证据在手，同色亦 confirm_support（可直接承载，规格"同色承载须
        重新通过 S+H 层证据"的序列侧体现）。
        """
        scene = _make_env(SurfaceSequenceVision())

        result = await scene.executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="红"),
            motion=scene.motion,
        )

        assert result.failure is None
        assert result.confirmation is not None and result.confirmation.value == "confirmed"
        # 复检测同色块色（SUPPORT_BLOCK 表面，无 INDETERMINATE 旧特判）
        assert scene.vision.measure_calls[-1][0] == "红"
        assert scene.env.workspace.support_for_color("红") is not None  # S+H 证据 → 同色亦可承载

    @pytest.mark.asyncio
    async def test_same_color_tray_recheck_failed_stays_honest(self):
        """等高同色入槽复检失败：不 confirm_support、不冒充成功（占用保护保留）。

        注入类别取位置门——2026-09-24 起层判别退出失败判据，layer_unresolved 不再
        是生产可产生的类别；同色块/托盘在层判别退役后由位置门裁决。
        """
        scene = _make_env(SurfaceSequenceVision(measure_failures={"support_block": "position_out_of_tolerance"}))

        result = await scene.executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="红"),
            motion=scene.motion,
        )

        assert result.failure is AssemblyStepFailure.PLACEMENT_FAILED
        ws = scene.env.workspace
        assert ws.is_tray_occupied("红")  # attempted 占用保留
        assert ws.support_for_color("红") is None  # 复检未过，承载资格不提交
        assert "/fake/measure-support_block-failed.jpg" in result.recheck_image_paths

    @pytest.mark.asyncio
    async def test_repeat_source_block_rejected(self):
        """重复源拒绝：同色块本局已使用即 blocked 类失败，不发起运动。"""
        scene = _make_env(SurfaceSequenceVision())
        scene.env.workspace.record_placement("红", "橙", (0.0, 0.0), confirmed=False)

        result = await scene.executor.execute(_TRAY_TASK, motion=scene.motion)

        assert result.failure is AssemblyStepFailure.BLOCK_CONSUMED
        assert scene.robot.calls == []


class TestStackSequence:
    """N+1 叠放步（定向放置 + 关系提交）。"""

    @pytest.mark.asyncio
    async def test_success_orients_to_current_support_observation(self):
        scene = _make_env(SurfaceSequenceVision())
        _confirm_red_in_yellow(scene.env.workspace)

        result = await scene.executor.execute(_STACK_TASK, motion=scene.motion)

        assert result.failure is None
        # 定向放置经 place_on_block；目标 = 承载现拍（build_stack_target：z=S+2H、角=现拍角）
        oriented = next(call for call in scene.robot.calls if isinstance(call, tuple) and call[0] == "place_on_block")
        target, carried = oriented[1], oriented[2]
        assert (target.x, target.y) == TRAY_XY
        assert target.z == pytest.approx(STACK_TOP)
        assert target.angle_deg == SUPPORT_ANGLE
        # 持块姿态：source_angle 来自抓取前精拍，grasp_pose 为 pick 后 GETPOSE
        assert carried.source_angle_deg == SOURCE_ANGLE
        assert (carried.grasp_pose.x, carried.grasp_pose.y) == (SOURCE_POSE.x, SOURCE_POSE.y)
        # 提交叠放关系：承载占用 + 源块消耗 + 不写入槽配对
        ws = scene.env.workspace
        assert ws.is_support_occupied("红")
        assert ws.is_block_consumed("青")
        assert ws.placement_of("青") is None
        assert ws.placed_blocks() == ()  # 红的底层锚点因上层占用被排除
        # S+2H 复检验证 STACK_TOP 表面（中心/方向/足迹门在 measure 单点）
        assert [call[1] for call in scene.vision.measure_calls] == [
            ObservationSurface.SUPPORT_BLOCK,
            ObservationSurface.STACK_TOP,
        ]
        # SP-3：承载再测帧 + S+2H 复检帧按发生序关联进本步结果
        assert result.recheck_image_paths == (
            "/fake/measure-support_block.jpg",
            "/fake/measure-stack_top.jpg",
        )

    @pytest.mark.asyncio
    async def test_support_resolved_from_tray_block_observation(self):
        """红块在黄槽承载解析：承载定位走 SUPPORT_BLOCK 表面 + 入槽记录 hint（不用红槽）。"""
        scene = _make_env(SurfaceSequenceVision(support_xy=(0.315, 0.412)))
        _confirm_red_in_yellow(scene.env.workspace)

        result = await scene.executor.execute(_STACK_TASK, motion=scene.motion)

        assert result.failure is None
        locate = scene.vision.surface_calls[0]
        assert locate[0] == "红"  # 检承载块色（不是黄槽色）
        assert locate[1] is ObservationSurface.SUPPORT_BLOCK
        assert locate[2] == TRAY_XY  # hint = 入槽记录位置（黄槽内红块）
        # 放置目标与承载资格刷新都用现拍位置（承载被微移过的当前观测）
        support = scene.env.workspace.support_for_color("红")
        assert support is not None and support.xy_m == (0.315, 0.412)

    @pytest.mark.asyncio
    async def test_support_unconfirmed_rejected_without_motion(self):
        """承载无任何入槽记录（#1947 后语义：无可验证对象）：blocked，不发起运动。

        记录在场但未验证（复测误报失败）的承载已改由承载定位现拍物理裁决
        （TestPrimaryStationFallback::test_dependency_releases_when_record_present）。"""
        scene = _make_env(SurfaceSequenceVision())  # 无 record_placement：无记录

        result = await scene.executor.execute(_STACK_TASK, motion=scene.motion)

        assert result.failure is AssemblyStepFailure.SUPPORT_UNCONFIRMED
        assert scene.robot.calls == []

    @pytest.mark.asyncio
    async def test_support_occupied_rejected(self):
        scene = _make_env(SurfaceSequenceVision())
        _confirm_red_in_yellow(scene.env.workspace)
        scene.env.workspace.record_stack("粉", "红", TRAY_XY, confirmed=True)

        result = await scene.executor.execute(_STACK_TASK, motion=scene.motion)

        assert result.failure is AssemblyStepFailure.SUPPORT_OCCUPIED
        assert scene.robot.calls == []

    @pytest.mark.asyncio
    async def test_support_invisible_before_pick_fails_without_pick(self):
        """抓取前承载现拍不可见：blocked 类失败，不抓取。"""
        scene = _make_env(SurfaceSequenceVision(support_visible=False))
        _confirm_red_in_yellow(scene.env.workspace)

        result = await scene.executor.execute(_STACK_TASK, motion=scene.motion)

        assert result.failure is AssemblyStepFailure.SUPPORT_NOT_FOUND
        assert "pick" not in scene.robot.calls

    @pytest.mark.asyncio
    async def test_support_moved_while_carried_keeps_held_phase(self):
        """持块后再测承载不可确认：结构化异常中止（上层仍被持有），phase 停在 carried。"""
        scene = _make_env(SurfaceSequenceVision(measure_failures={"support_block": "not_detected"}))
        _confirm_red_in_yellow(scene.env.workspace)

        with pytest.raises(AssemblySequenceError, match="不可再确认") as exc_info:
            await scene.executor.execute(_STACK_TASK, motion=scene.motion)

        # 已结构化的异常原样上浮（run 不二次包装——消息不嵌「序列异常」外层）
        assert exc_info.value.args[0].startswith("持块后承载")
        state = exc_info.value.state
        assert state.phase is AssemblyPhase.CARRIED
        assert state.carried_orientation is not None
        assert "pick" in scene.robot.calls  # 已抓取
        assert not any(isinstance(call, tuple) for call in scene.robot.calls)  # 未放置

    @pytest.mark.asyncio
    async def test_stack_recheck_failure_keeps_support_occupied(self):
        """S+2H 复检失败：已释放不重触，attempted 占用与源块消耗保留。"""
        scene = _make_env(SurfaceSequenceVision(measure_failures={"stack_top": "out_of_footprint"}))
        _confirm_red_in_yellow(scene.env.workspace)

        result = await scene.executor.execute(_STACK_TASK, motion=scene.motion)

        assert result.failure is AssemblyStepFailure.PLACEMENT_FAILED
        ws = scene.env.workspace
        assert ws.is_support_occupied("红")  # attempted 即占用，不当空位重放
        assert ws.is_block_consumed("青")
        assert ws.placed_exclusions() == (TRAY_XY,)  # 承载入槽位置保留（底层记录不受影响）


class TestTaskLayerN2:
    """task 层 N+2 卡片顺序驱动：前置失败阻断对应叠放，独立步骤继续。"""

    @pytest.mark.asyncio
    async def test_n2_third_stack_blocked_by_support_occupation(self):
        """红→黄槽；青→红；粉→红（承载被青占用）：第三步 blocked，前两步完成。"""
        vision = SurfaceSequenceVision()
        scene = _make_env(vision)
        runner = AssemblyTaskRunner(
            scene.env,
            make_cancel(),
            measurement=CenteredMeasurement(robot=scene.robot, vision=vision),
        )
        motion = scene.motion
        tasks = [
            _TRAY_TASK,
            _STACK_TASK,
            AssemblyTask(seq=3, block_color="粉", target_kind="block", target_color="红"),
        ]

        outcomes = [await runner.execute_one(task, total=3, motion=motion) for task in tasks]

        assert [outcome.status for outcome in outcomes] == ["completed", "completed", "blocked"]
        assert outcomes[2].reason == "support_occupied"
        assert outcomes[0].geometry_fingerprint == "fp-sequence-l2"
        # SP-3：复检帧进逐步 image_evidence（定位帧 fake 未提供 image_path，仅复检帧）
        assert outcomes[0].image_evidence == ["/fake/measure-support_block.jpg"]
        assert outcomes[1].image_evidence == [
            "/fake/measure-support_block.jpg",
            "/fake/measure-stack_top.jpg",
        ]


class _FlakySupportVision(SurfaceSequenceVision):
    """承载定位前 k 次 SUPPORT 表面零检出（副位成像错配模拟），其后恢复正常。"""

    def __init__(self, fail_times: int):
        super().__init__()
        self._fail_times = fail_times

    async def find_block_on_surface(self, color, pose, *, waypoint, geometry, surface, hint_xy=None, exclude_near=None):
        if surface is ObservationSurface.SUPPORT_BLOCK and self._fail_times > 0:
            self._fail_times -= 1
            self.surface_calls.append((color, surface, hint_xy))
            return VisionSelectionResult(selected=None, candidates=[], selection_reason="not_found")
        return await super().find_block_on_surface(
            color,
            pose,
            waypoint=waypoint,
            geometry=geometry,
            surface=surface,
            hint_xy=hint_xy,
            exclude_near=exclude_near,
        )


class _FlakyMeasureVision(SurfaceSequenceVision):
    """表面测量前 k 次零检出（副位复测误报模拟），其后恢复正常。

    ``fail_surfaces`` 限定失败生效的表面（缺省全部）；不命中的表面正常测量。
    """

    def __init__(self, fail_times: int, *, fail_surfaces: set[str] | None = None):
        super().__init__()
        self._fail_times = fail_times
        self._fail_surfaces = fail_surfaces

    async def measure_block_on_surface(
        self, color, capture_pose, *, waypoint, geometry, surface, expected_xy, support=None, reference_angle_deg=None
    ):
        if self._fail_times > 0 and (self._fail_surfaces is None or surface.value in self._fail_surfaces):
            self._fail_times -= 1
            self.measure_calls.append((color, surface, expected_xy))
            return SurfaceMeasurement(
                surface=surface,
                selected=None,
                pixel=None,
                image_path=f"/fake/measure-{surface.value}-flaky.jpg",
                distance_m=None,
                assessment=None,
                failure="not_detected",
            )
        return await super().measure_block_on_surface(
            color,
            capture_pose,
            waypoint=waypoint,
            geometry=geometry,
            surface=surface,
            expected_xy=expected_xy,
            support=support,
            reference_angle_deg=reference_angle_deg,
        )


class TestPrimaryStationFallback:
    """副位零检出回落主位重测（#1947，2026-09-26 实机误报自愈）。

    大扭转后目标区首选观察位多为恢复搜索记下的副位，副位成像与主位颜色
    档案错配可成片零检出——零选中时回主观察位重跑一次。
    """

    @pytest.mark.asyncio
    async def test_support_locate_falls_back_to_primary_station(self):
        """承载定位副位零检出 → 回主位重找成功，叠放步照常完成。"""
        vision = _FlakySupportVision(fail_times=1)
        scene = _make_env(vision)
        scene.env.workspace.set_preferred_station("target", ("target_sub_1", "target_area_obs"))
        _confirm_red_in_yellow(scene.env.workspace)
        runner = AssemblyTaskRunner(scene.env, make_cancel(), measurement=scene.measurement)

        outcome = await runner.execute_one(_STACK_TASK, total=1, motion=scene.motion)

        assert outcome.status == "completed"
        support_calls = [c for c in vision.surface_calls if c[1] is ObservationSurface.SUPPORT_BLOCK]
        assert len(support_calls) == 2  # 副位零检出一次 + 主位重测一次
        assert "goto:target_area_obs" in scene.robot.calls  # 回落确发生在主观察位

    @pytest.mark.asyncio
    async def test_measure_placed_falls_back_to_primary_station(self):
        """入槽复检副位零检出 → 回主位重测通过，入槽步照常完成。"""
        vision = _FlakyMeasureVision(fail_times=1)
        scene = _make_env(vision)
        scene.env.workspace.set_preferred_station("target", ("target_sub_1", "target_area_obs"))
        runner = AssemblyTaskRunner(scene.env, make_cancel(), measurement=scene.measurement)

        outcome = await runner.execute_one(_TRAY_TASK, total=1, motion=scene.motion)

        assert outcome.status == "completed"
        assert len(vision.measure_calls) == 2  # 副位零检出一次 + 主位重测一次
        assert "goto:target_area_obs" in scene.robot.calls

    @pytest.mark.asyncio
    async def test_primary_station_failure_stands_no_second_fallback(self):
        """主观察位本身零检出：无从回落，结果原样返回（不做二次兜底）。"""
        vision = _FlakySupportVision(fail_times=99)
        scene = _make_env(vision)  # 首选位缺省 = 主观察位
        _confirm_red_in_yellow(scene.env.workspace)
        runner = AssemblyTaskRunner(scene.env, make_cancel(), measurement=scene.measurement)

        outcome = await runner.execute_one(_STACK_TASK, total=1, motion=scene.motion)

        assert outcome.status == "blocked"  # SUPPORT_NOT_FOUND 归 blocked 通道（资源不满足）
        assert outcome.reason == "support_not_found"
        # 已在主观察位：无从回落，goto 不因回落增加（无 target_area_obs 二次 goto 链）

    @pytest.mark.asyncio
    async def test_dependency_releases_when_record_present(self):
        """依赖放行物理裁决（#1947）：承载步复测误报失败但入槽记录在场（放置
        后即记、复测失败不回滚）→ 叠放步不再短路，承载定位现拍裁决照常执行。"""
        # 入槽复检（support_block 表面）前 2 次零检出（副位首测 + 主位回落重测，
        # 复刻 2026-09-26 实机最坏情形）：步1 failed 且 attempted 记录在场；
        # 其后测量（持块再确认/叠放复检）正常：步2 若被放行即可完成
        vision = _FlakyMeasureVision(fail_times=2, fail_surfaces={"support_block"})
        scene = _make_env(vision)
        scene.env.workspace.set_preferred_station("target", ("target_sub_1", "target_area_obs"))
        runner = AssemblyTaskRunner(scene.env, make_cancel(), measurement=scene.measurement)
        result = AssemblyResult(tasks=[_TRAY_TASK, _STACK_TASK], card_total=2, success=True)
        steps: list[StepOutcome] = []
        await runner._run_steps(result, 2, steps, motion=scene.motion)

        # 旧短路逻辑此处为 ["failed", "blocked"]；放行后承载定位现拍成功 → 完成
        assert [step.status for step in steps] == ["failed", "completed"]
