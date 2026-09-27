# SPDX-License-Identifier: Apache-2.0
"""任务测量归中双拍（issue #673 期 5）：CenteredMeasurement 服务对象层测试。

覆盖三处测量入口（找块/找槽/落槽复检/放置确认）的双拍全流程、开关两侧行为锁
与失败语义：

- 双拍全流程：移位量闭环（归中位光轴落点 = 粗拍反解目标）、精拍结果被采用、
  task_optical_centering 证据链日志（粗拍位置 → 归中移位量 → 精拍位置）；
- 开关关 / 归中前提缺失（未发布模型、平面未存档）= 现状单拍（行为锁两侧）；
- 粗拍选择失败原样透传现有失败路径（返回该帧结果，不抛不兜底）；
- 精拍丢目标显式报错（绝不静默回退粗拍结果）。

fake vision 的像素与世界坐标全部经 camera_model_testkit 的 cv2 投影 oracle 与
生产 GlobalCameraModel 实例生成/解算（L1 纪律：fake 只伪造 I/O，不复刻解算数学）。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

cv2 = pytest.importorskip("cv2")

# tests/vision（camera_model_testkit）与本目录入 sys.path（step_testkit 同款先例）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    consistent_detection,
    flange_pose,
    synthetic_model,
)
from step_testkit import LogRecorder, make_cancel  # noqa: E402

from embodied_agent.agent.tasks.assembly.step import (  # noqa: E402
    AssemblyStepExecutor,
    PlacementConfirmation,
)
from embodied_agent.ai.models import AssemblyTask  # noqa: E402
from embodied_agent.camera.store import PlaneArchives, StoredCameraModel  # noqa: E402
from embodied_agent.motion.configuration import ACTION_CATALOG, MotionConfigurationSnapshot  # noqa: E402
from embodied_agent.motion.flows.task2 import Task2Motion  # noqa: E402
from embodied_agent.motion.optical_centering import (  # noqa: E402
    CenteredMeasurement,
    OpticalCenteringError,
    centered_capture_pose,
)
from embodied_agent.vision.models import BlockObject, TrayObject  # noqa: E402
from embodied_agent.vision.service import (  # noqa: E402
    PlacementMeasurement,
    VisionSelectionResult,
    assemble_block_top_touch_z,
    assemble_pick_target,
    assemble_place_target,
)
from embodied_agent.vision.surface_geometry import (  # noqa: E402
    ObservationSurface,
    SurfaceMeasurement,
    build_task_geometry,
)

MODEL = synthetic_model()
# 合成场景平面存档（camera_model_testkit.publish_synthetic_model 的缺省值同源）
SLOT_FLOOR = ANCHOR_TOUCH - 0.03
TABLE_TOUCH = 0.09
BLOCK_HEIGHT = ANCHOR_TOUCH - SLOT_FLOOR  # anchor 块顶 − 盘面（全触摸链口径）
# 场景目标：远离光轴落点的源区块（归中须真实移位才能对准光心）
BLOCK_WORLD = (0.46, -0.19)
TRAY_WORLD = (0.45, 0.15)
BASE_POSE = flange_pose()


class CenteringRobot:
    """位姿跟踪 fake 机械臂：get_pose 读当前位姿。"""

    def __init__(self, pose):
        self.pose = pose

    def waypoint_pose(self, name):
        return None  # 无点位档案：装配步 goto 走运动分支（不跳过）

    async def get_pose(self):
        return self.pose


class CenteringMotion:
    """记录归中微移的 fake motion：move_to_centered_observation 更新臂位姿。"""

    def __init__(self, robot: CenteringRobot):
        self._robot = robot
        self.centering_moves: list[tuple[float, float, str]] = []  # (x, y, area)

    async def move_to_centered_observation(self, pose, *, area):
        self.centering_moves.append((pose.x, pose.y, area))
        self._robot.pose = pose
        return True


class CenteringVision:
    """投影自洽 fake 视觉：按当前臂位姿把固定世界目标经 cv2 oracle 投到像素，
    再用生产模型解算回世界坐标——检测结果与生产解算链路同一数学。

    旋钮：
    - coarse_error_m：粗拍（第一次调用）叠加的世界系定位误差（模拟远场畸变/视差，
      精拍在光心附近应更准——fake 以零误差精拍表达「精拍更准」）；
    - find_mode：粗拍/精拍均选不中目标（selected=None 场景）；
    - measure_missing：复检粗拍双帧皆空（failure=not_detected 场景）；
    - fine_miss：第二次调用起检测丢失目标（精拍丢目标场景）；
    - measure_decoy_m：复检粗拍（第一次调用）测到偏移该量的假候选
      （issue #1889 同色托盘槽场景——真块在期望位，粗拍唯一候选是托盘槽）。。
    - fine_decoy_m：复检精拍（第二次调用）测到偏移该量的假候选
      （2026-09-27 紫块事故场景——粗拍测得真块，精拍选中远处同色槽）。

    容差判定归生产 measure_placement / measure_block_on_surface（FakeCompensationVision
    同口径，tests/vision/test_measure_placement.py 覆盖）：fake 不复制阈值规则——检出即
    failure=None；本文件所有断言场景均为投影自洽零误差检出。
    """

    def __init__(
        self,
        *,
        model=MODEL,
        coarse_error_m=(0.0, 0.0),
        find_mode="block",
        fine_miss=False,
        measure_missing=False,
        surface_first_miss=False,
        measure_decoy_m=None,
        fine_decoy_m=None,
    ):
        self._model = model
        self._coarse_error = coarse_error_m
        self._find_mode = find_mode
        self._fine_miss = fine_miss
        self._measure_missing = measure_missing
        self._surface_first_miss = surface_first_miss  # 表面入口：首拍空（原位重拍场景）
        self._measure_decoy = measure_decoy_m  # 复检粗拍假候选偏移（#1889）
        self._fine_decoy = fine_decoy_m  # 复检精拍假候选偏移（2026-09-27 紫块事故）
        self._measure_world = BLOCK_WORLD  # 复检测量的世界落点（executor 场景改指槽位）
        # 任务几何快照（issue #1813 表面入口）：与 fake 存档常数同源
        self._geometry = build_task_geometry(
            StoredCameraModel(
                model=model,
                plane_archives=PlaneArchives(slot_floor_touch_z=SLOT_FLOOR, table_touch_z=TABLE_TOUCH),
                calibrated_at="",
                revision_id="r",
                content_sha256="c",
                fingerprint="fp-surface-centered",
            )
        )
        self.calls = 0
        self.calls_kwargs: list[dict] = []
        self.confirm_delegated = 0

    def effective_model(self):
        return self._model

    def slot_floor_touch_z(self):
        return SLOT_FLOOR

    def slot_block_top_touch_z(self):
        """落槽块顶已知平面（2026-09-25 红块事故）：与本 fake 存档常数同源。"""
        return SLOT_FLOOR + BLOCK_HEIGHT

    def surface_tasks_available(self) -> bool:
        """等高接线齐备（模型 + 平面存档，工包 E）：executor 走显式序列。"""
        return True

    def table_plane_touch_z(self):
        return TABLE_TOUCH

    def block_height_m(self):
        return BLOCK_HEIGHT

    def block_top_touch_z(self):
        """块顶接触高度复用生产纯函数（issue #637 单点），数据取本 fake 存档常量。"""
        return assemble_block_top_touch_z(TABLE_TOUCH, BLOCK_HEIGHT)

    def build_pick_target(self, block, *, press_m):
        """抓放高度组装复用生产纯函数（issue #637 单点），数据取本 fake 存档常量。"""
        return assemble_pick_target(block, press_m=press_m, table_touch_z=TABLE_TOUCH, block_height_m=BLOCK_HEIGHT)

    def build_place_target(self, tray, *, press_m=None):
        return assemble_place_target(tray, block_height_m=BLOCK_HEIGHT, press_m=press_m)

    def _world_xy(self, shot_index: int, base_world: tuple[float, float]) -> tuple[float, float]:
        if shot_index == 0:
            return (base_world[0] + self._coarse_error[0], base_world[1] + self._coarse_error[1])
        return base_world

    def _solve(self, world_xy, pose, plane_touch_z, *, color, kind):
        det = consistent_detection(world_xy, plane_touch_z=plane_touch_z, pose=pose)
        x_mm, y_mm = self._model.transform(
            det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=plane_touch_z
        )
        if kind == "block":
            obj = BlockObject(x=x_mm / 1000.0, y=y_mm / 1000.0, z=plane_touch_z, angle=1.0, capture_pose=pose)
            obj.color = color
        else:
            obj = TrayObject(x=x_mm / 1000.0, y=y_mm / 1000.0, z=plane_touch_z, angle=0.5, capture_pose=pose)
            obj.color = color
        candidate = SimpleNamespace(excluded=False, selected=True, obj=obj, pixel=det)
        return VisionSelectionResult(selected=obj, candidates=[candidate], selection_reason="first_available")

    async def find_block_detailed(self, color, pose, *, waypoint, hint_xy=None, exclude_near=None):
        self.calls += 1
        self.calls_kwargs.append({"hint_xy": hint_xy, "exclude_near": exclude_near})
        if self._find_mode == "none" or (self._fine_miss and self.calls >= 2):
            return VisionSelectionResult(selected=None, candidates=[], selection_reason="not_found")
        return self._solve(
            self._world_xy(self.calls - 1, BLOCK_WORLD), pose, TABLE_TOUCH + BLOCK_HEIGHT, color=color, kind="block"
        )

    async def find_tray_detailed(self, color, pose, *, waypoint, hint_xy=None, exclude_near=None):
        self.calls += 1
        self.calls_kwargs.append({"hint_xy": hint_xy, "exclude_near": exclude_near})
        if self._find_mode == "none" or (self._fine_miss and self.calls >= 2):
            return VisionSelectionResult(selected=None, candidates=[], selection_reason="not_found")
        return self._solve(self._world_xy(self.calls - 1, TRAY_WORLD), pose, SLOT_FLOOR, color=color, kind="tray")

    async def measure_placement(self, block_color, capture_pose, *, waypoint, expected_xy):
        self.calls += 1
        if self._measure_missing:
            return PlacementMeasurement(measured=None, distance_m=None, image_path=None, failure="not_detected")
        world = self._measure_world
        if self.calls == 1 and self._measure_decoy is not None:
            world = (world[0] + self._measure_decoy[0], world[1] + self._measure_decoy[1])
        if self.calls >= 2 and self._fine_decoy is not None:
            world = (world[0] + self._fine_decoy[0], world[1] + self._fine_decoy[1])
        # 落槽块顶平面（2026-09-25 红块事故后生产口径）：像素与解算同平面，零误差自洽
        plane = SLOT_FLOOR + BLOCK_HEIGHT
        det = consistent_detection(world, plane_touch_z=plane, pose=capture_pose)
        x_mm, y_mm = self._model.transform(
            det["center_u"], det["center_v"], capture_pose=capture_pose, plane_touch_z=plane
        )
        if self._fine_miss and self.calls >= 2:
            return PlacementMeasurement(measured=None, distance_m=None, image_path=None, failure="not_detected")
        measured = BlockObject(x=x_mm / 1000.0, y=y_mm / 1000.0, z=plane, angle=1.0, capture_pose=capture_pose)
        distance = ((measured.x - expected_xy[0]) ** 2 + (measured.y - expected_xy[1]) ** 2) ** 0.5
        return PlacementMeasurement(
            measured=measured,
            distance_m=distance,
            image_path="/fake/recheck.jpg",
            failure=None,  # 容差判定归生产，fake 不复制阈值（见类 docstring）
            pixel=det,
        )

    async def confirm_placed(
        self, tray_color, capture_pose, *, waypoint, block_color=None, expected_xy=None, exclude_near=None
    ):
        self.confirm_delegated += 1
        return True

    # ─── 等高任务几何表面入口（issue #1813）：投影自洽 fake，表面解算同产线数学 ───

    def geometry_snapshot(self):
        return self._geometry

    async def find_block_on_surface(self, color, pose, *, waypoint, geometry, surface, hint_xy=None, exclude_near=None):
        self.calls += 1
        self.calls_kwargs.append({"hint_xy": hint_xy, "exclude_near": exclude_near})
        if (
            self._find_mode == "none"
            or (self._fine_miss and self.calls >= 2)
            or (self._surface_first_miss and self.calls == 1)
        ):
            return VisionSelectionResult(selected=None, candidates=[], selection_reason="not_found")
        plane = geometry.contact_z(surface)
        return self._solve(self._world_xy(self.calls - 1, BLOCK_WORLD), pose, plane, color=color, kind="block")

    async def measure_block_on_surface(
        self, color, capture_pose, *, waypoint, geometry, surface, expected_xy, support=None, reference_angle_deg=None
    ):
        self.calls += 1
        plane = geometry.contact_z(surface)
        if self._measure_missing or (self._fine_miss and self.calls >= 2):
            return SurfaceMeasurement(
                surface=surface,
                selected=None,
                pixel=None,
                image_path=None,
                distance_m=None,
                assessment=None,
                failure="not_detected",
            )
        # 检测点 = _measure_world（默认源块位；executor 场景改指槽位——__init__ 注释本意，
        # 工包 E 显式序列的 S+H 复检经本入口测槽内块）；粗拍可叠加假候选偏移（#1889）
        world = self._measure_world
        if self.calls == 1 and self._measure_decoy is not None:
            world = (world[0] + self._measure_decoy[0], world[1] + self._measure_decoy[1])
        if self.calls >= 2 and self._fine_decoy is not None:
            world = (world[0] + self._fine_decoy[0], world[1] + self._fine_decoy[1])
        det = consistent_detection(world, plane_touch_z=plane, pose=capture_pose)
        x_mm, y_mm = self._model.transform(
            det["center_u"], det["center_v"], capture_pose=capture_pose, plane_touch_z=plane
        )
        measured = BlockObject(x=x_mm / 1000.0, y=y_mm / 1000.0, z=plane, angle=1.0, capture_pose=capture_pose)
        measured.color = color
        distance = ((measured.x - expected_xy[0]) ** 2 + (measured.y - expected_xy[1]) ** 2) ** 0.5
        return SurfaceMeasurement(
            surface=surface,
            selected=measured,
            pixel=det,
            image_path="/fake/surface.jpg",
            distance_m=distance,
            assessment=None,
            failure=None,  # 容差判定归生产，fake 不复制阈值（见类 docstring）
        )

    def base_position(self, obj):
        return (obj.x, obj.y)


def make_service(vision, robot, *, switch=True, recorder: LogRecorder | None = None):
    config = SimpleNamespace(task_optical_centering_enabled=switch)
    # log 缝为 (action, message)，模块名归调用方；测试统一挂 agent 模块
    log = (lambda action, message: recorder.log("agent", action, message)) if recorder is not None else None
    return CenteredMeasurement(robot=robot, vision=vision, config=config, log=log)


def centering_env(
    *,
    switch=True,
    coarse_error_m=(0.0, 0.0),
    fine_miss=False,
    find_mode="block",
    measure_missing=False,
    surface_first_miss=False,
    measure_decoy_m=None,
    fine_decoy_m=None,
):
    robot = CenteringRobot(BASE_POSE)
    vision = CenteringVision(
        coarse_error_m=coarse_error_m,
        fine_miss=fine_miss,
        find_mode=find_mode,
        measure_missing=measure_missing,
        surface_first_miss=surface_first_miss,
        measure_decoy_m=measure_decoy_m,
        fine_decoy_m=fine_decoy_m,
    )
    recorder = LogRecorder()
    motion = CenteringMotion(robot)
    service = make_service(vision, robot, switch=switch, recorder=recorder)
    return SimpleNamespace(robot=robot, vision=vision, motion=motion, service=service, recorder=recorder)


def _log_texts(recorder: LogRecorder) -> list[str]:
    return [message for _module, action, message in recorder.logs if action == "task_optical_centering"]


# ─── 找块：双拍全流程 ───


class TestFindBlock:
    @pytest.mark.asyncio
    async def test_double_shot_moves_once_and_uses_fine_result(self):
        """粗拍（带 12mm 远场误差）→ 归中移位一次 → 精拍零误差结果被采用。"""
        env = centering_env(coarse_error_m=(0.012, 0.008))
        result = await env.service.find_block("红", waypoint="obs", motion=env.motion)

        assert env.vision.calls == 2  # 粗拍 + 精拍
        assert len(env.motion.centering_moves) == 1
        moved_x, moved_y, area = env.motion.centering_moves[0]
        assert area == "source"
        # 精拍结果被采用：returned selection 即第二拍（精拍零误差 → 坐标 = 真值）
        assert result.selected.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)
        assert result.selected.y == pytest.approx(BLOCK_WORLD[1], abs=1e-3)
        assert result.selected.capture_pose == env.robot.pose
        # 闭环：归中位的光轴落点 = 粗拍反解目标（粗拍世界点 = 真值 + 粗拍误差）
        footprint_x_mm, footprint_y_mm = MODEL.optical_footprint_xy(env.robot.pose, TABLE_TOUCH + BLOCK_HEIGHT)
        assert footprint_x_mm / 1000.0 == pytest.approx(BLOCK_WORLD[0] + 0.012, abs=1e-3)
        assert footprint_y_mm / 1000.0 == pytest.approx(BLOCK_WORLD[1] + 0.008, abs=1e-3)

    @pytest.mark.asyncio
    async def test_evidence_chain_log(self):
        """日志 task_optical_centering：粗拍位置 → 归中移位量 → 精拍位置。"""
        env = centering_env(coarse_error_m=(0.012, 0.0))
        await env.service.find_block("红", waypoint="obs", motion=env.motion)

        texts = _log_texts(env.recorder)
        assert len(texts) == 1
        assert "粗拍" in texts[0] and "归中移位" in texts[0] and "精拍" in texts[0]
        assert f"{(BLOCK_WORLD[0] + 0.012) * 1000:.1f}" in texts[0]
        assert f"{BLOCK_WORLD[0] * 1000:.1f}" in texts[0]

    @pytest.mark.asyncio
    async def test_switch_off_locks_single_shot(self):
        """开关关 = 现状单拍（行为锁）：一次检测、零移位、结果即该拍。"""
        env = centering_env(switch=False, coarse_error_m=(0.05, 0.0))
        result = await env.service.find_block("红", waypoint="obs", motion=env.motion)

        assert env.vision.calls == 1
        assert env.motion.centering_moves == []
        # 单拍结果保留粗拍误差（现状行为，不被归中改写）
        assert result.selected.x == pytest.approx(BLOCK_WORLD[0] + 0.05, abs=1e-3)
        assert _log_texts(env.recorder) == []

    @pytest.mark.asyncio
    async def test_model_missing_single_shot_with_trace(self):
        """开关开但模型未发布（VM 后端/未标定）：单拍继续并留痕（能力边界声明）。"""
        robot = CenteringRobot(BASE_POSE)
        vision = CenteringVision()
        vision.effective_model = lambda: None
        recorder = LogRecorder()
        service = make_service(vision, robot, recorder=recorder)

        result = await service.find_block("红", waypoint="obs", motion=CenteringMotion(robot))

        assert vision.calls == 1
        assert result.selected is not None
        assert any("双拍前提缺失" in message for message in _log_texts(recorder))


# ─── 失败语义 ───


class TestFailureSemantics:
    @pytest.mark.asyncio
    async def test_coarse_selection_miss_passes_through(self):
        """粗拍选择失败：返回该帧结果（selected=None），无移位、不抛——现有失败路径接管。"""
        env = centering_env(find_mode="none")
        result = await env.service.find_block("红", waypoint="obs", motion=env.motion)

        assert result.selected is None
        assert result.selection_reason == "not_found"
        assert env.vision.calls == 1
        assert env.motion.centering_moves == []

    @pytest.mark.asyncio
    async def test_fine_target_loss_returns_empty_for_recovery(self):
        """精拍丢目标：返回精拍空帧结果（selected=None）交既有搜索恢复链，不再上抛炸步。

        2026-09-27 实机证伪「精拍丢=机械异常」：成因是档案窗口随照明/机位漂移
        （业务第 4 步单发死亡）——精拍空是诚实「此刻此处检不到」，换点位重试归
        调用方恢复链（找槽 recover_tray / 找块站搜索）。
        """
        env = centering_env(fine_miss=True)
        result = await env.service.find_block("红", waypoint="obs", motion=env.motion)

        assert result.selected is None
        assert result.selection_reason == "not_found"
        assert env.vision.calls == 2
        assert len(env.motion.centering_moves) == 1  # 臂已移位（现场可追溯）
        assert any("精拍丢目标" in text for text in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_coarse_measure_not_detected_passes_through(self):
        """复检粗拍双帧皆空：返回该帧 measurement（failure=not_detected）走现有 recheck 失败路径。"""
        env = centering_env(measure_missing=True)
        measurement = await env.service.measure_placement(
            "红", waypoint="obs", expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert measurement.measured is None
        assert measurement.failure == "not_detected"
        assert env.motion.centering_moves == []

    @pytest.mark.asyncio
    async def test_fine_measure_loss_falls_back_to_coarse(self):
        """复检精拍丢目标：降级粗拍结果（单拍精度）并留痕，不再上抛炸步。

        粗拍候选已过期望先验门（≤50mm）——块刚被粗拍看到、臂只移位数厘米，
        物理上不可能消失，精拍空 = 档案窗口失检。
        """
        env = centering_env(fine_miss=True)
        measurement = await env.service.measure_placement(
            "红", waypoint="obs", expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert measurement.failure is None
        assert env.vision.calls == 2
        assert any("精拍丢目标" in text for text in _log_texts(env.recorder))


# ─── 找槽与复检 ───


class TestFindTrayAndMeasure:
    @pytest.mark.asyncio
    async def test_find_tray_double_shot(self):
        """找槽双拍：目标区语义（area=target）、hint/exclude 原样透传、精拍结果采用。"""
        env = centering_env()
        result = await env.service.find_tray(
            "黄", waypoint="obs", hint_xy=TRAY_WORLD, exclude_near=[(0.5, 0.5)], motion=env.motion
        )

        assert env.vision.calls == 2
        assert len(env.motion.centering_moves) == 1
        assert env.motion.centering_moves[0][2] == "target"
        for kwargs in env.vision.calls_kwargs:
            assert kwargs == {"hint_xy": TRAY_WORLD, "exclude_near": [(0.5, 0.5)]}
        assert result.selected.x == pytest.approx(TRAY_WORLD[0], abs=1e-3)

    @pytest.mark.asyncio
    async def test_find_tray_slot_floor_missing_single_shot(self):
        """槽底存档缺失：找槽单拍并留痕（PlaneNotCalibratedError 由检测层自己把关）。"""
        robot = CenteringRobot(BASE_POSE)
        vision = CenteringVision()
        vision.slot_floor_touch_z = lambda: None
        recorder = LogRecorder()
        service = make_service(vision, robot, recorder=recorder)

        await service.find_tray("黄", waypoint="obs", motion=CenteringMotion(robot))

        assert vision.calls == 1
        assert any("槽底存档缺失" in message for message in _log_texts(recorder))

    @pytest.mark.asyncio
    async def test_measure_placement_double_shot(self):
        """复检双拍：粗拍像素驱动归中、精拍 measurement 被采用（在槽 → failure=None）。"""
        env = centering_env()
        measurement = await env.service.measure_placement(
            "红", waypoint="obs", expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert env.vision.calls == 2
        assert len(env.motion.centering_moves) == 1
        assert measurement.failure is None
        assert measurement.measured.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)
        assert any("复检" in message for message in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_confirm_placed_centered_route(self):
        """放置确认（OpenCV 语义分支）：双拍可用时走归中落槽测量。"""
        env = centering_env()
        ok = await env.service.confirm_placed(
            "黄", waypoint="obs", block_color="红", expected_xy=BLOCK_WORLD, motion=env.motion
        )
        assert ok is True
        assert env.vision.confirm_delegated == 0  # 未委托旧口径
        assert len(env.motion.centering_moves) == 1

    @pytest.mark.asyncio
    async def test_confirm_placed_delegates_when_unavailable(self):
        """双拍不可用：委托 VisionService.confirm_placed 原路径（VM 后端口径）。"""
        robot = CenteringRobot(BASE_POSE)
        vision = CenteringVision()
        vision.effective_model = lambda: None
        service = make_service(vision, robot)

        ok = await service.confirm_placed(
            "黄", waypoint="obs", block_color="红", expected_xy=BLOCK_WORLD, motion=CenteringMotion(robot)
        )
        assert ok is True
        assert vision.confirm_delegated == 1


class TestRecheckExpectedPriorGate:
    """复检期望位先验门（issue #1889）：粗拍同色托盘槽假候选 → 归中改按期望位。

    事故链（2026-09-21）：块贴画面底边截断死在方形门 → 唯一候选 = 红托盘槽
    （离期望 114mm）→ 归中/测量全程对着托盘槽 → 假超差。先验门触发时归中
    目标改期望位，精拍在期望位画面中心定论。
    """

    @pytest.mark.asyncio
    async def test_measure_placement_decoy_redirects_to_expected(self):
        """粗拍假候选 114mm → 归中目标 = 期望位（非假候选），精拍测得真块。"""
        env = centering_env(measure_decoy_m=(0.114, 0.0))
        measurement = await env.service.measure_placement(
            "红", waypoint="obs", expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert env.vision.calls == 2  # 粗拍 + 精拍
        assert len(env.motion.centering_moves) == 1
        # 归中位姿与「对期望位归中」的生产原语逐位一致（不是对假候选归中）；
        # 平面 = 落槽块顶（2026-09-25 红块事故后口径）
        expected_pose = centered_capture_pose(MODEL, BASE_POSE, BLOCK_WORLD, SLOT_FLOOR + BLOCK_HEIGHT)
        moved_x, moved_y, _area = env.motion.centering_moves[0]
        # abs=1e-3（1mm）：模型投影往返 ~0.1mm 误差内即证明对期望位归中（非 114mm 外假候选）
        assert (moved_x, moved_y) == pytest.approx((expected_pose.x, expected_pose.y), abs=1e-3)
        assert measurement.failure is None  # 精拍在期望位测得真块，假超差不再发生
        assert measurement.measured.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)
        assert any("先验门" in message for message in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_measure_placement_decoy_absent_block_honest_not_detected(self):
        """先验门改道后精拍为空：期望位没有块 = 诚实 not_detected，不上抛归中异常。"""
        env = centering_env(measure_decoy_m=(0.114, 0.0), fine_miss=True)
        measurement = await env.service.measure_placement(
            "红", waypoint="obs", expected_xy=BLOCK_WORLD, motion=env.motion
        )
        assert measurement.failure == "not_detected"
        assert measurement.measured is None

    @pytest.mark.asyncio
    async def test_measure_placement_near_candidate_not_redirected(self):
        """粗拍候选离期望 12mm（真放置小偏差量级）：先验门不触发，正常按候选归中。"""
        env = centering_env(measure_decoy_m=(0.012, 0.0))
        await env.service.measure_placement("红", waypoint="obs", expected_xy=BLOCK_WORLD, motion=env.motion)

        assert len(env.motion.centering_moves) == 1
        # 归中目标 = 粗拍候选本身（BLOCK_WORLD + 12mm），未被先验门改道；
        # 平面 = 落槽块顶（2026-09-25 红块事故后口径）
        expected_pose = centered_capture_pose(
            MODEL, BASE_POSE, (BLOCK_WORLD[0] + 0.012, BLOCK_WORLD[1]), SLOT_FLOOR + BLOCK_HEIGHT
        )
        moved_x, moved_y, _area = env.motion.centering_moves[0]
        # abs=1e-3（1mm）：模型投影往返 ~0.1mm 误差内即证明对期望位归中（非 114mm 外假候选）
        assert (moved_x, moved_y) == pytest.approx((expected_pose.x, expected_pose.y), abs=1e-3)
        assert not any("先验门" in message for message in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_measure_on_surface_decoy_redirects_to_expected(self):
        """表面复检同款先验门：假候选改道期望位，精拍测得真块。"""
        env = centering_env(measure_decoy_m=(0.114, 0.0))
        geometry = env.vision.geometry_snapshot()
        surface = ObservationSurface.SOURCE_BLOCK

        measurement = await env.service.measure_on_surface(
            "红", waypoint="obs", geometry=geometry, surface=surface, expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert len(env.motion.centering_moves) == 1
        expected_pose = centered_capture_pose(MODEL, BASE_POSE, BLOCK_WORLD, geometry.contact_z(surface))
        moved_x, moved_y, _area = env.motion.centering_moves[0]
        # abs=1e-3（1mm）：模型投影往返 ~0.1mm 误差内即证明对期望位归中（非 114mm 外假候选）
        assert (moved_x, moved_y) == pytest.approx((expected_pose.x, expected_pose.y), abs=1e-3)
        assert measurement.failure is None
        assert any("先验门" in message for message in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_measure_placement_fine_far_candidate_rejected(self):
        """精拍选中 82mm 外同色候选（2026-09-27 紫块事故）：判误检弃用，降级粗拍结果。

        粗拍测得真块（在期望位）→ 归中移位 → 精拍选中远处假候选 → 先验门挡下，
        返回粗拍测量（failure=None、位置在期望位），不再把 82mm 假超差当放置失败。
        """
        env = centering_env(fine_decoy_m=(0.082, 0.0))
        measurement = await env.service.measure_placement(
            "红", waypoint="obs", expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert measurement.failure is None
        assert measurement.measured is not None
        assert measurement.measured.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)
        assert measurement.measured.y == pytest.approx(BLOCK_WORLD[1], abs=1e-3)
        assert any("判同色误检弃用" in message for message in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_measure_on_surface_fine_far_candidate_rejected(self):
        """表面复检同款：精拍选中远处同色候选判误检，降级粗拍结果。"""
        env = centering_env(fine_decoy_m=(0.082, 0.0))
        geometry = env.vision.geometry_snapshot()
        surface = ObservationSurface.SUPPORT_BLOCK

        measurement = await env.service.measure_on_surface(
            "红", waypoint="obs", geometry=geometry, surface=surface, expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert measurement.failure is None
        assert measurement.selected is not None
        assert measurement.selected.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)
        assert any("判同色误检弃用" in message for message in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_measure_placement_coarse_far_fine_far_not_detected(self):
        """粗拍假候选改道期望位后精拍仍只有远处同色物（2026-09-28 蓝块 84.6mm
        事故形态）：两帧都没看到期望位的块——按未检出处理，不把远候选当测量
        谎报 position_out_of_tolerance（旧序 prior_redirect 先短路，弃用成分支）。
        """
        env = centering_env(measure_decoy_m=(0.0846, 0.0), fine_decoy_m=(0.0811, 0.0))

        measurement = await env.service.measure_placement(
            "红", waypoint="obs", expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert measurement.failure == "not_detected"
        assert measurement.measured is None
        assert measurement.pixel is None
        assert measurement.image_path == "/fake/recheck.jpg"  # 精拍证据帧保留
        assert any("按未检出处理" in message for message in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_measure_on_surface_coarse_far_fine_far_not_detected(self):
        """表面复检同款：改道后精拍仍远 → 诚实 not_detected。"""
        env = centering_env(measure_decoy_m=(0.0846, 0.0), fine_decoy_m=(0.0811, 0.0))
        geometry = env.vision.geometry_snapshot()
        surface = ObservationSurface.SUPPORT_BLOCK

        measurement = await env.service.measure_on_surface(
            "红", waypoint="obs", geometry=geometry, surface=surface, expected_xy=BLOCK_WORLD, motion=env.motion
        )

        assert measurement.failure == "not_detected"
        assert measurement.selected is None
        assert measurement.pixel is None
        assert measurement.image_path == "/fake/surface.jpg"
        assert any("按未检出处理" in message for message in _log_texts(env.recorder))


# ─── 装配缺守卫 ───


@pytest.mark.asyncio
async def test_motion_wiring_is_required_for_double_shot():
    """双拍发起需要 motion flow（归中移位无接线 = 装配错误，显式报错）。"""
    env = centering_env()
    with pytest.raises(OpticalCenteringError, match="motion flow"):
        await env.service.find_block("红", waypoint="obs")


# ─── 装配步骤接入（L1：executor 三处测量经 CenteredMeasurement） ───


class _ExecutorMotion:
    """executor.execute 所需的最小 motion fake：观察位/goto + 归中微移 + 抓放。"""

    def __init__(self, robot: CenteringRobot):
        self._robot = robot
        self.centering_moves = 0

    async def move_to_target_observation(self):
        return True

    async def reobserve_target(self):
        return True

    async def move_to_source_observation(self):
        return True

    async def move_to_centered_observation(self, pose, *, area):
        self.centering_moves += 1
        self._robot.pose = pose
        return True

    async def pick_block(self, target):
        return True

    async def place_block(self, target, *, tray_key=None):
        return True


class _ExecutorVision(CenteringVision):
    """executor 场景视觉：找槽/找块/复检三入口全部投影自洽（颜色路由）。"""

    def __init__(self):
        super().__init__()
        self.placed_checked = False
        self._measure_world = TRAY_WORLD  # 放置后块在槽位：复检测的是槽内块

    async def find_block_detailed(self, color, pose, *, waypoint, hint_xy=None, exclude_near=None):
        self.calls_kwargs.append({"hint_xy": hint_xy, "exclude_near": exclude_near})
        self.calls += 1
        return self._solve(BLOCK_WORLD, pose, TABLE_TOUCH + BLOCK_HEIGHT, color=color, kind="block")

    async def find_tray_detailed(self, color, pose, *, waypoint, hint_xy=None, exclude_near=None):
        self.calls_kwargs.append({"hint_xy": hint_xy, "exclude_near": exclude_near})
        self.calls += 1
        return self._solve(TRAY_WORLD, pose, SLOT_FLOOR, color=color, kind="tray")


class TestAssemblyStepIntegration:
    """单步装配三处测量全部经双拍：块/槽选择与复检确认均为精拍帧。"""

    @staticmethod
    def _env():
        from step_testkit import StepEnv

        robot = CenteringRobot(BASE_POSE)
        vision = _ExecutorVision()
        env = StepEnv(robot, vision)
        motion = _ExecutorMotion(robot)
        measurement = CenteredMeasurement(
            robot=robot,
            vision=vision,
            config=SimpleNamespace(task_optical_centering_enabled=True),
            log=lambda action, message: env.log("agent", action, message),
        )
        executor = AssemblyStepExecutor(
            robot=robot,
            vision=vision,
            workspace=env.workspace,
            log=env.log,
            cancel=make_cancel(),
            measurement=measurement,
        )
        return SimpleNamespace(robot=robot, vision=vision, executor=executor, motion=motion, env=env)

    @pytest.mark.asyncio
    async def test_step_measurements_all_centered(self):
        scene = self._env()
        result = await scene.executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=scene.motion
        )

        assert result.failure is None
        assert result.confirmation is PlacementConfirmation.CONFIRMED
        # 三处测量各双拍：找槽 + 找块 + 复检 = 6 次检测、3 次归中微移
        assert scene.vision.calls == 6
        assert scene.motion.centering_moves == 3
        # 块/槽选择 = 精拍帧（投影自洽零误差）
        assert result.block_selection.selected.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)
        assert result.tray_selection.selected.x == pytest.approx(TRAY_WORLD[0], abs=1e-3)

    @pytest.mark.asyncio
    async def test_step_unwired_measurement_locks_single_shot(self):
        """未接线（None 边界）= 现状单拍：全流程 3 次检测、零归中微移（行为锁）。"""
        from step_testkit import StepEnv

        robot = CenteringRobot(BASE_POSE)
        vision = _ExecutorVision()
        env = StepEnv(robot, vision)
        executor = AssemblyStepExecutor(
            robot=robot, vision=vision, workspace=env.workspace, log=env.log, cancel=make_cancel()
        )
        motion = _ExecutorMotion(robot)

        result = await executor.execute(
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"), motion=motion
        )

        assert result.failure is None
        # 三处测量各单拍：找槽 + 找块各 1 次 + 复检委托 confirm_placed 1 次、零归中微移
        assert vision.calls == 2
        assert vision.confirm_delegated == 1
        assert motion.centering_moves == 0


# ─── motion flow：归中微移走区观察位档位 ───


class TestTask2MotionCenteringMove:
    def test_centering_move_uses_area_observation_profile(self):
        """归中微移：源区沿用前往物块观察位档位、目标区沿用复测观察位档位（不新增目录项）。"""
        from step_testkit import FakeRobotService

        robot = FakeRobotService()
        snapshot = MotionConfigurationSnapshot(
            revision=1,
            assignments={action.id: action.default_profile for action in ACTION_CATALOG},
            confirmations=(),
        )
        flow = Task2Motion(robot, snapshot)

        import asyncio

        asyncio.run(flow.move_to_centered_observation(BASE_POSE, area="source"))
        asyncio.run(flow.move_to_centered_observation(BASE_POSE, area="target"))

        assert [call[0] for call in robot.calls] == ["move_to", "move_to"]
        # 档位与所在区观察位动作一致（目录默认：观察位 transit = MEDIUM）
        assert robot.calls[0][2] == robot.calls[1][2] == "MEDIUM"
        assert robot.calls[0][1] is BASE_POSE


# ─── 表面入口（issue #1813 工包 C）：粗拍 → 归中 → 精拍，等高任务几何表面解算 ───


class TestSurfaceCentering:
    """CenteredMeasurement.find_on_surface / measure_on_surface 双拍行为锁。"""

    @pytest.mark.asyncio
    async def test_find_on_surface_double_shot(self):
        """表面找块双拍：粗拍误差被归中吸收、精拍结果采用、z = 表面接触高度。"""
        env = centering_env(coarse_error_m=(0.012, 0.008))
        geometry = env.vision.geometry_snapshot()

        result = await env.service.find_on_surface(
            "红",
            waypoint="obs",
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
            motion=env.motion,
        )

        assert env.vision.calls == 2  # 粗拍 + 精拍
        assert len(env.motion.centering_moves) == 1
        assert env.motion.centering_moves[0][2] == "source"
        assert result.selected.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)
        assert result.selected.z == pytest.approx(geometry.contact_z(ObservationSurface.SOURCE_BLOCK))

    @pytest.mark.asyncio
    async def test_find_on_surface_stack_surface_uses_target_area(self):
        """二层表面（STACK_TOP）归中区域 = 目标区（motion 档位语义）。"""
        env = centering_env()
        geometry = env.vision.geometry_snapshot()

        await env.service.find_on_surface(
            "红",
            waypoint="obs",
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            motion=env.motion,
        )

        assert env.motion.centering_moves[0][2] == "target"

    @pytest.mark.asyncio
    async def test_find_on_surface_coarse_empty_retries_once_in_place(self):
        """粗拍空帧：原位最多重拍一次；重拍命中则继续归中（3 次检测、1 次移位）。"""
        env = centering_env(surface_first_miss=True)
        geometry = env.vision.geometry_snapshot()

        result = await env.service.find_on_surface(
            "红",
            waypoint="obs",
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
            motion=env.motion,
        )

        assert env.vision.calls == 3  # 粗拍空 + 原位重拍 + 精拍
        assert len(env.motion.centering_moves) == 1
        assert result.selected is not None
        assert result.selected.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)

    @pytest.mark.asyncio
    async def test_find_on_surface_coarse_both_empty_passes_through(self):
        """粗拍两帧皆空：透传该帧失败结果（现有失败路径接管），不抛不兜底。"""
        env = centering_env(find_mode="none")
        geometry = env.vision.geometry_snapshot()

        result = await env.service.find_on_surface(
            "红",
            waypoint="obs",
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
            motion=env.motion,
        )

        assert result.selected is None
        assert result.selection_reason == "not_found"
        assert env.vision.calls == 2  # 粗拍 + 原位重拍一次后停止
        assert env.motion.centering_moves == []

    @pytest.mark.asyncio
    async def test_find_on_surface_fine_loss_returns_empty_for_recovery(self):
        """表面找块精拍丢目标：返回精拍空帧结果交站搜索恢复链，不再上抛炸步（2026-09-27 语义）。"""
        env = centering_env(fine_miss=True)
        geometry = env.vision.geometry_snapshot()

        result = await env.service.find_on_surface(
            "红",
            waypoint="obs",
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
            motion=env.motion,
        )
        assert result.selected is None
        assert result.selection_reason == "not_found"
        assert any("精拍丢目标" in text for text in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_measure_on_surface_double_shot(self):
        """表面复检双拍：粗拍像素驱动归中、精拍 measurement 被采用（1mm 门内成功）。"""
        env = centering_env()
        geometry = env.vision.geometry_snapshot()

        measurement = await env.service.measure_on_surface(
            "红",
            waypoint="obs",
            geometry=geometry,
            surface=ObservationSurface.STACK_TOP,
            expected_xy=BLOCK_WORLD,
            motion=env.motion,
        )

        assert env.vision.calls == 2
        assert len(env.motion.centering_moves) == 1
        assert measurement.failure is None
        assert measurement.selected.x == pytest.approx(BLOCK_WORLD[0], abs=1e-3)
        assert measurement.selected.z == pytest.approx(geometry.contact_z(ObservationSurface.STACK_TOP))
        assert any("表面复检" in message for message in _log_texts(env.recorder))

    @pytest.mark.asyncio
    async def test_measure_on_surface_switch_off_single_shot(self):
        """开关关 = 单拍（行为锁）：一次测量、零移位。"""
        env = centering_env(switch=False)
        geometry = env.vision.geometry_snapshot()

        measurement = await env.service.measure_on_surface(
            "红",
            waypoint="obs",
            geometry=geometry,
            surface=ObservationSurface.SOURCE_BLOCK,
            expected_xy=BLOCK_WORLD,
            motion=env.motion,
        )

        assert env.vision.calls == 1
        assert env.motion.centering_moves == []
        assert measurement.failure is None
