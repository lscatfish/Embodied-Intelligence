"""place-verify 测量会话编排测试（issue #258）：fake 机械臂/运动边界 + 打桩检测后端。

组合根注入 fake（先例 issue #255 视觉误差会话测试的 fake 组合根，原
tests/vision/test_error_session.py，随 issue #257 迁至 tools/vision_error/tests/）：
HomographyCatalog 真目录（源区默认层 + 目标区托盘底板层/槽内物块顶层三层）
+ 打桩 _detect_sync（脚本化像素检出）+ 假臂 + 假 Task2Motion。
断言走位序列、指令落点来源、首轮确认次数、失败停止与落盘结构。
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from verify_session import (  # noqa: E402
    SOURCE_WAYPOINT,
    TARGET_WAYPOINT,
    PlaceVerifySessionError,
    PlaceVerifySessionService,
)

from embodied_agent.calibration.homography_catalog import (  # noqa: E402
    PURPOSE_TRAY_BLOCK_TOP,
    PURPOSE_TRAY_FLOOR,
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.calibration.placement import RigidCorrection  # noqa: E402
from embodied_agent.robot.placement_composition import (  # noqa: E402
    PlacementCorrectionStack,
    compose_place_pose,
)
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.opencv.homography import HomographyModel  # noqa: E402

SOURCE_OBS = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)
TARGET_OBS = RobotPose(x=0.35, y=0.1, z=0.15, qw=1.0)

SOURCE_ANCHOR_Z = 0.05
FLOOR_ANCHOR_Z = 0.02
BLOCK_TOP_ANCHOR_Z = 0.08

# 打桩像素：托盘框 (200,100)、源区块原始位 (100,60)、槽内实测块 (204,104)、源区复检块 (102,62)
TRAY_PX = (200.0, 100.0)
BLOCK_ORIGIN_PX = (100.0, 60.0)
BLOCK_IN_TRAY_PX = (204.0, 104.0)
BLOCK_BACK_SOURCE_PX = (102.0, 62.0)


def _det(u: float, v: float) -> dict:
    return {
        "center_u": u,
        "center_v": v,
        "angle_deg": 0.0,
        "area": 400.0,
        "corners_px": [(u - 10, v - 10), (u + 10, v - 10), (u + 10, v + 10), (u - 10, v + 10)],
    }


class _FakeRobot:
    """假机械臂：只读接口 + 灯 + 放置位姿合成（固定 yaw 偏置 5°，验证指令 yaw 取法兰位姿 rz）。"""

    PLACE_YAW_DEG = 5.0

    def __init__(self):
        self._pose = TARGET_OBS
        self.light_states: list[bool] = []
        self._stack = PlacementCorrectionStack(
            placement_correction=RigidCorrection(
                quaternion=rpy_to_quaternion(0.0, 0.0, math.radians(self.PLACE_YAW_DEG))
            )
        )

    def waypoint_pose(self, name: str):
        return {SOURCE_WAYPOINT: SOURCE_OBS, TARGET_WAYPOINT: TARGET_OBS}.get(name)

    async def get_pose(self) -> RobotPose:
        return self._pose

    async def light(self, on: bool) -> bool:
        self.light_states.append(on)
        return True

    def compute_place_target(self, target):
        return compose_place_pose(target, self._stack.without_compensation())

    def compute_place_target_for_tray(self, target, tray_key=None):
        return compose_place_pose(target, self._stack)


class _FakeMotion:
    """假 Task2Motion 运动边界：记录全部运动语义调用并同步假臂位姿。"""

    def __init__(self, robot: _FakeRobot):
        self._robot = robot
        self.ops: list[tuple] = []

    async def move_to_target_observation(self):
        self.ops.append(("target_obs",))
        self._robot._pose = TARGET_OBS
        return True

    async def move_to_source_observation(self):
        self.ops.append(("source_obs",))
        self._robot._pose = SOURCE_OBS
        return True

    async def pick_block(self, target):
        self.ops.append(("pick", target))
        return True

    async def place_block(self, target, *, tray_key=None):
        self.ops.append(("place", target))
        return True


class _CaptureVm:
    """CAPTURE 打桩：每次写一张真实 jpeg（复检原图落盘要复制）。"""

    def __init__(self, image_dir):
        self.count = 0
        self._dir = image_dir

    async def capture_task_card(self):
        self.count += 1
        image = np.full((96, 128, 3), 127, np.uint8)
        path = self._dir / f"00_20260805120000{self.count:02d}00.jpeg"
        cv2.imwrite(str(path), image)
        return str(path)


def _catalog(image_dir, with_block_top: bool = True) -> HomographyCatalog:
    """三层真目录：源区默认层（u*0.5=mm）、目标区底板层（同矩阵）、槽内物块顶层（+1/+2mm 偏移）。"""
    catalog = HomographyCatalog(image_dir / "homography")

    def _model(offset_x: float, offset_y: float) -> HomographyModel:
        model = HomographyModel()
        model._matrix = np.array([[0.5, 0, offset_x], [0, 0.5, offset_y], [0, 0, 1]], dtype=np.float64)
        return model

    catalog.publish(
        LayerDraft(
            LayerRef(LayerScope(SOURCE_WAYPOINT), "default"),
            _model(0.0, 0.0),
            anchor_z=SOURCE_ANCHOR_Z,
            calibration_pose=SOURCE_OBS,
        )
    )
    catalog.publish(
        LayerDraft(
            LayerRef(LayerScope(TARGET_WAYPOINT, PURPOSE_TRAY_FLOOR), "default"),
            _model(0.0, 0.0),
            anchor_z=FLOOR_ANCHOR_Z,
            calibration_pose=TARGET_OBS,
        )
    )
    if with_block_top:
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope(TARGET_WAYPOINT, PURPOSE_TRAY_BLOCK_TOP), "default"),
                _model(1.0, 2.0),
                anchor_z=BLOCK_TOP_ANCHOR_Z,
                calibration_pose=TARGET_OBS,
            )
        )
    return catalog


class _StubBackend(OpenCVDetectBackend):
    """打桩像素检测：handler(color, waypoint, call_no) → 检出列表（空 = 未检出）。"""

    def __init__(self, image_dir, vm, handler, with_block_top: bool = True):
        super().__init__(
            calibrations=_catalog(image_dir, with_block_top).inventory(),
            image_dir=str(image_dir),
            vm_client=vm,
            catalog=HomographyCatalog(image_dir / "homography"),
        )
        self._handler = handler
        self._calls: dict[tuple[str, str], int] = {}

    def _detect_sync(self, path, color, waypoint=None):
        key = (color, waypoint)
        self._calls[key] = self._calls.get(key, 0) + 1
        return [dict(det) for det in self._handler(color, waypoint, self._calls[key])]


def _happy_handler(color, waypoint, call_no):
    """正常脚本：托盘恒 (200,100)；源区块 (100,60) → 复检 (102,62)；目标区块恒 (204,104)。"""
    if color == "BLUE":
        return [_det(*TRAY_PX)]
    if waypoint == TARGET_WAYPOINT:
        return [_det(*BLOCK_IN_TRAY_PX)]
    # 源区：第 3 次起（每轮复检）返回偏移位置
    return [_det(*(BLOCK_BACK_SOURCE_PX if call_no >= 3 else BLOCK_ORIGIN_PX))]


def _make_session(tmp_path, handler=_happy_handler, rounds=2, confirm=None):
    """组合根：image_dir + vm + stub backend + fake 臂/运动边界 + session（固定输出目录）。"""
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    vm = _CaptureVm(image_dir)
    backend = _StubBackend(image_dir, vm, handler)
    robot = _FakeRobot()
    motion = _FakeMotion(robot)
    session = PlaceVerifySessionService(
        robot=robot,
        backend=backend,
        motion=motion,
        block_color="RED",
        tray_color="BLUE",
        rounds=rounds,
        output_dir=tmp_path / "place_verify" / "session",
        confirm=confirm,
    )
    return session, robot, vm, motion


class TestPlanAndWalkSequence:
    @pytest.mark.asyncio
    async def test_plan_targets_from_recon(self, tmp_path):
        """目标位清单：槽位=现测框中心+槽内顶层 anchor_z；源区=首轮实测块原始位。"""
        session, _, _, _ = _make_session(tmp_path)
        plan = await session.start()

        assert plan["tray_target"] == {"x_mm": 100.0, "y_mm": 50.0, "z_mm": BLOCK_TOP_ANCHOR_Z * 1000.0}
        assert plan["source_target"] == {
            "x_mm": 50.0,
            "y_mm": 30.0,
            "z_mm": SOURCE_ANCHOR_Z * 1000.0,
            "yaw_deg": 0.0,
        }
        assert plan["rounds"] == 2

    @pytest.mark.asyncio
    async def test_round_walk_sequence(self, tmp_path):
        """每轮走位：target 现测 → source 测块 → 抓 → 放 → target 复检 → 抓回 → 放源区 → source 复检。"""
        session, _, _, motion = _make_session(tmp_path, rounds=1)
        await session.start()
        start_ops = list(motion.ops)  # start 侦察：target_obs, source_obs
        assert [op[0] for op in start_ops] == ["target_obs", "source_obs"]

        await session.run()

        ops = motion.ops[len(start_ops) :]
        kinds = [op[0] for op in ops]
        assert kinds == [
            "target_obs",
            "source_obs",
            "pick",
            "place",
            "target_obs",
            "pick",
            "place",
            "source_obs",
        ]

    @pytest.mark.asyncio
    async def test_commanded_targets(self, tmp_path):
        """指令落点来源：放槽=现测框中心+槽内顶层 Z；放源区=首轮实测原始位（固定）。"""
        session, _, _, motion = _make_session(tmp_path, rounds=1)
        await session.start()
        await session.run()

        places = [op[1] for op in motion.ops if op[0] == "place"]
        assert len(places) == 2
        into_tray, onto_source = places
        assert into_tray.x == pytest.approx(0.1)  # 底板层解算 (100mm)
        assert into_tray.y == pytest.approx(0.05)
        assert into_tray.z == pytest.approx(BLOCK_TOP_ANCHOR_Z)  # 放置 Z = 槽内物块顶层 anchor_z
        assert onto_source.x == pytest.approx(0.05)  # 首轮实测原始位
        assert onto_source.y == pytest.approx(0.03)
        assert onto_source.z == pytest.approx(SOURCE_ANCHOR_Z)


class TestSamples:
    @pytest.mark.asyncio
    async def test_into_tray_sample_deviation_and_rel_frame(self, tmp_path):
        """槽内样本：实测槽内顶层解算 (103,54)；偏差 vs 指令 (100,50) = (3,4) 模 5mm；块-框同帧 (2,2)。

        指令 yaw = ΔT_mean 生效后法兰位姿 rz（fake 固定 5°），不是块检测角（生产
        compute_raw_place_target 忽略 angle_deg，放置 yaw 取拍照位姿态 rz）。
        """
        session, _, _, _ = _make_session(tmp_path, rounds=1)
        await session.start()
        await session.run()

        sample = [s for s in session.samples if s.direction == "into_tray"][0]
        assert sample.commanded_x_mm == pytest.approx(100.0)
        assert sample.commanded_y_mm == pytest.approx(50.0)
        assert sample.commanded_yaw_deg == pytest.approx(_FakeRobot.PLACE_YAW_DEG)
        assert sample.actual_x_mm == pytest.approx(103.0)
        assert sample.actual_y_mm == pytest.approx(54.0)
        assert sample.deviation_mm == pytest.approx(5.0)
        assert sample.rel_frame_dx_mm == pytest.approx(2.0)
        assert sample.rel_frame_dy_mm == pytest.approx(2.0)
        assert sample.status == "ok"
        assert sample.image == "r01_into_tray.jpeg"

    @pytest.mark.asyncio
    async def test_onto_source_commanded_fixed_across_rounds(self, tmp_path):
        """空区样本指令落点跨轮固定为首轮实测原始位，不随上一轮实测漂移。"""
        session, _, _, _ = _make_session(tmp_path, rounds=2)
        await session.start()
        await session.run()

        samples = [s for s in session.samples if s.direction == "onto_source"]
        assert len(samples) == 2
        for sample in samples:
            assert sample.commanded_x_mm == pytest.approx(50.0)
            assert sample.commanded_y_mm == pytest.approx(30.0)
            assert sample.commanded_yaw_deg == pytest.approx(_FakeRobot.PLACE_YAW_DEG)
            assert sample.actual_x_mm == pytest.approx(51.0)  # 复检 (102,62) → (51,31)
            assert sample.actual_y_mm == pytest.approx(31.0)

    @pytest.mark.asyncio
    async def test_pick_from_tray_uses_recheck_position(self, tmp_path):
        """从槽抓回：用槽内复检实测位（含槽内顶层 anchor_z）。"""
        session, _, _, motion = _make_session(tmp_path, rounds=1)
        await session.start()
        await session.run()

        picks = [op[1] for op in motion.ops if op[0] == "pick"]
        assert len(picks) == 2
        pick_back = picks[1]
        assert pick_back.x == pytest.approx(0.103)
        assert pick_back.y == pytest.approx(0.054)
        assert pick_back.z == pytest.approx(BLOCK_TOP_ANCHOR_Z)


class TestFirstRoundConfirm:
    @pytest.mark.asyncio
    async def test_first_round_pauses_only(self, tmp_path):
        """首轮回车确认制：第 1 轮 4 次暂停（抓/放/抓回/放回），第 2 轮起放开自动。"""
        prompts: list[str] = []

        async def confirm(prompt: str) -> None:
            prompts.append(prompt)

        session, _, _, _ = _make_session(tmp_path, rounds=2, confirm=confirm)
        await session.start()
        await session.run()

        assert len(prompts) == 4
        assert all("轮 1" in prompt for prompt in prompts)


class TestFailureStops:
    @pytest.mark.asyncio
    async def test_recheck_missing_block_fails_and_stops(self, tmp_path):
        """复检未检出块：当轮 failed + 原因，循环停止（无后续样本），报告照常落盘。"""

        def handler(color, waypoint, call_no):
            if color == "RED" and waypoint == TARGET_WAYPOINT:
                return []  # 槽内复检掉块
            return _happy_handler(color, waypoint, call_no)

        session, _, _, _ = _make_session(tmp_path, handler=handler, rounds=3)
        await session.start()
        with pytest.raises(PlaceVerifySessionError, match="复检未检出"):
            await session.run()

        assert len(session.samples) == 1
        failed = session.samples[0]
        assert failed.status == "failed"
        assert failed.direction == "into_tray"
        assert "复检未检出" in failed.fail_reason
        out = tmp_path / "place_verify" / "session"
        assert (out / "report.txt").exists()
        data = json.loads((out / "samples.json").read_text(encoding="utf-8"))
        assert data["samples"][0]["status"] == "failed"

    @pytest.mark.asyncio
    async def test_pick_failure_marks_round_failed(self, tmp_path):
        """抓放异常：当轮落 failed 样本（含指令与原因），循环停止，报告落盘。"""

        class _FailMotion(_FakeMotion):
            async def place_block(self, target, *, tray_key=None):
                self.ops.append(("place", target))
                raise RuntimeError("吸盘释放失败")

        image_dir = tmp_path / "images"
        image_dir.mkdir()
        vm = _CaptureVm(image_dir)
        backend = _StubBackend(image_dir, vm, _happy_handler)
        robot = _FakeRobot()
        session = PlaceVerifySessionService(
            robot=robot,
            backend=backend,
            motion=_FailMotion(robot),
            block_color="RED",
            tray_color="BLUE",
            rounds=2,
            output_dir=tmp_path / "place_verify" / "session",
        )
        await session.start()
        with pytest.raises(PlaceVerifySessionError, match="吸盘释放失败"):
            await session.run()

        assert len(session.samples) == 1
        failed = session.samples[0]
        assert failed.status == "failed"
        assert failed.direction == "into_tray"
        assert failed.commanded_x_mm == pytest.approx(100.0)  # 放置位姿已合成，指令落点照记
        assert failed.commanded_pose is not None
        assert "吸盘释放失败" in failed.fail_reason
        assert (tmp_path / "place_verify" / "session" / "report.txt").exists()

    @pytest.mark.asyncio
    async def test_observation_pose_gate_marks_round_failed(self, tmp_path):
        """位姿门槛拒绝（ObservationPoseMismatchError）：当轮落 failed 样本（指令未生成则为 None）。"""
        session, robot, _, _ = _make_session(tmp_path, rounds=2)
        await session.start()

        async def bad_pose():
            return replace(robot._pose, z=robot._pose.z + 0.01)  # +10mm，超生产 Z±5mm 门槛

        robot.get_pose = bad_pose
        with pytest.raises(PlaceVerifySessionError, match="循环停止"):
            await session.run()

        assert len(session.samples) == 1
        failed = session.samples[0]
        assert failed.status == "failed"
        assert failed.direction == "into_tray"  # 失败于槽位现测阶段
        assert failed.commanded_x_mm is None  # 指令尚未生成
        assert failed.fail_reason

    @pytest.mark.asyncio
    async def test_light_toggled_for_all_captures(self, tmp_path):
        """亮灯拍照生产口径：全部检测（含槽内同帧复检）都包在 light(True/False) 内。"""
        session, robot, _, _ = _make_session(tmp_path, rounds=1)
        await session.start()
        await session.run()

        assert robot.light_states
        assert len(robot.light_states) % 2 == 0  # 严格成对开关
        assert all(on for on in robot.light_states[::2])
        assert all(not off for off in robot.light_states[1::2])


class TestSameColorDisambiguation:
    """同色多候选位置先验消歧（issue #260 故障一）：最近邻 + 20mm 容差 + 超容差显式失败。"""

    # 干扰项像素：源区层 (300,200)→(150,100)mm 距原始位 ~122mm；槽内顶层 (400,300)→(201,152)mm 距指令 ~143mm
    DISTRACTOR_SOURCE_PX = (300.0, 200.0)
    DISTRACTOR_TRAY_PX = (400.0, 300.0)

    @pytest.mark.asyncio
    async def test_recheck_nearest_wins_over_area_order(self, tmp_path):
        """槽内复检：远距干扰项排在列表首位（旧口径 objects[0] 必中）时仍选近端真块。"""

        def handler(color, waypoint, call_no):
            if color == "BLUE":
                return [_det(*TRAY_PX)]
            if waypoint == TARGET_WAYPOINT:
                return [_det(*self.DISTRACTOR_TRAY_PX), _det(*BLOCK_IN_TRAY_PX)]  # 干扰项在前
            return [_det(*(BLOCK_BACK_SOURCE_PX if call_no >= 3 else BLOCK_ORIGIN_PX))]

        session, _, _, _ = _make_session(tmp_path, handler=handler, rounds=1)
        await session.start()
        await session.run()

        sample = [s for s in session.samples if s.direction == "into_tray"][0]
        assert sample.status == "ok"
        assert sample.actual_x_mm == pytest.approx(103.0)  # 近端真块，不是 201mm 干扰项
        assert sample.deviation_mm == pytest.approx(5.0)

    @pytest.mark.asyncio
    async def test_recheck_over_tolerance_fails_and_stops(self, tmp_path):
        """槽内复检只有超容差候选：显式失败（疑似同色干扰误检），循环停止，照片照落。"""

        def handler(color, waypoint, call_no):
            if color == "BLUE":
                return [_det(*TRAY_PX)]
            if waypoint == TARGET_WAYPOINT:
                return [_det(*self.DISTRACTOR_TRAY_PX)]  # 真块丢失，只剩干扰项
            return [_det(*BLOCK_ORIGIN_PX)]

        session, _, _, _ = _make_session(tmp_path, handler=handler, rounds=2)
        await session.start()
        with pytest.raises(PlaceVerifySessionError, match="消歧失败"):
            await session.run()

        assert len(session.samples) == 1
        failed = session.samples[0]
        assert failed.status == "failed"
        assert "超容差" in failed.fail_reason
        assert failed.image == "r01_into_tray.jpeg"  # 失败现场照片落盘
        assert (tmp_path / "place_verify" / "session" / "report.txt").exists()

    @pytest.mark.asyncio
    async def test_source_pick_uses_prior_not_first_candidate(self, tmp_path):
        """源区抓取：干扰项排在首位时仍按原始位先验取真块（抓取目标 = 首轮实测原始位）。"""

        def handler(color, waypoint, call_no):
            if color == "BLUE":
                return [_det(*TRAY_PX)]
            if waypoint == TARGET_WAYPOINT:
                return [_det(*BLOCK_IN_TRAY_PX)]
            if call_no == 1:  # start 侦察：无先验，单候选
                return [_det(*BLOCK_ORIGIN_PX)]
            return [_det(*self.DISTRACTOR_SOURCE_PX), _det(*BLOCK_BACK_SOURCE_PX)]  # 干扰项在前

        session, _, _, motion = _make_session(tmp_path, handler=handler, rounds=1)
        await session.start()
        await session.run()

        pick = [op[1] for op in motion.ops if op[0] == "pick"][0]
        assert pick.x == pytest.approx(0.051)  # 近端真块 (102,62)→(51,31)mm，不是 150mm 干扰项
        assert pick.y == pytest.approx(0.031)

    @pytest.mark.asyncio
    async def test_recon_tray_multi_candidate_raises(self, tmp_path):
        """start 侦察（无先验）：托盘框多候选 → 歧义检出显式报错，拒绝沉默取最大（#260）。"""

        def handler(color, waypoint, call_no):
            if color == "BLUE":
                return [_det(*TRAY_PX), _det(*self.DISTRACTOR_TRAY_PX)]
            return [_det(*BLOCK_ORIGIN_PX)]

        session, _, _, _ = _make_session(tmp_path, handler=handler, rounds=1)
        with pytest.raises(PlaceVerifySessionError, match="歧义检出"):
            await session.start()

    @pytest.mark.asyncio
    async def test_recon_block_multi_candidate_raises(self, tmp_path):
        """start 侦察（无先验）：源区块多候选 → 歧义检出显式报错（#260）。"""

        def handler(color, waypoint, call_no):
            if color == "BLUE":
                return [_det(*TRAY_PX)]
            if waypoint == TARGET_WAYPOINT:
                return [_det(*BLOCK_IN_TRAY_PX)]
            return [_det(*BLOCK_ORIGIN_PX), _det(*self.DISTRACTOR_SOURCE_PX)]

        session, _, _, _ = _make_session(tmp_path, handler=handler, rounds=1)
        with pytest.raises(PlaceVerifySessionError, match="歧义检出"):
            await session.start()

    @pytest.mark.asyncio
    async def test_tray_remeasure_uses_recon_prior(self, tmp_path):
        """托盘框逐轮现测：同帧出现其他同色框时按侦察先验消歧，指令落点不被带走。"""

        def handler(color, waypoint, call_no):
            if color == "BLUE":
                if call_no == 1:  # start 侦察
                    return [_det(*TRAY_PX)]
                return [_det(*self.DISTRACTOR_TRAY_PX), _det(*TRAY_PX)]  # 第 2 轮起混入同色框
            if waypoint == TARGET_WAYPOINT:
                return [_det(*BLOCK_IN_TRAY_PX)]
            return [_det(*(BLOCK_BACK_SOURCE_PX if call_no >= 3 else BLOCK_ORIGIN_PX))]

        session, _, _, motion = _make_session(tmp_path, handler=handler, rounds=2)
        await session.start()
        await session.run()

        places = [op[1] for op in motion.ops if op[0] == "place"]
        into_tray_round2 = places[2]  # [r1 放槽, r1 放源区, r2 放槽, r2 放源区]
        assert into_tray_round2.x == pytest.approx(0.1)  # 仍是先验框中心，未被 (201,152)mm 同色框带走
        assert into_tray_round2.y == pytest.approx(0.05)


class TestPickAngleRecord:
    @pytest.mark.asyncio
    async def test_pick_angle_and_yaw_diff_recorded(self, tmp_path):
        """pick_angle_deg 落样本：槽内=源区抓取检测角，空区=槽内抓回复检角；yaw 差=复检−抓取 mod 90°。"""
        session, _, _, _ = _make_session(tmp_path, rounds=1)
        await session.start()
        await session.run()

        into_tray = [s for s in session.samples if s.direction == "into_tray"][0]
        onto_source = [s for s in session.samples if s.direction == "onto_source"][0]
        assert into_tray.pick_angle_deg == pytest.approx(0.0)  # 打桩角点轴对齐 → 规范角 0
        assert onto_source.pick_angle_deg == pytest.approx(0.0)
        assert into_tray.yaw_diff_deg == pytest.approx(0.0)
        assert onto_source.yaw_diff_deg == pytest.approx(0.0)

        data = json.loads((tmp_path / "place_verify" / "session" / "samples.json").read_text(encoding="utf-8"))
        assert data["samples"][0]["pick_angle_deg"] == pytest.approx(0.0)


class TestPersistence:
    @pytest.mark.asyncio
    async def test_disk_layout(self, tmp_path):
        """落盘结构：samples.json + report.txt + 每轮每方向复检 JPEG + 每轮源区抓取 JPEG（#261 实锤链）。"""
        session, _, _, _ = _make_session(tmp_path, rounds=2)
        await session.start()
        await session.run()
        report_path = await session.finalize()

        out = tmp_path / "place_verify" / "session"
        assert report_path == out / "report.txt"
        text = report_path.read_text(encoding="utf-8")
        assert "槽内放置（into_tray）: n=2" in text
        assert "空区放置（onto_source）: n=2" in text
        images = sorted(p.name for p in out.glob("r*.jpeg"))
        assert images == [
            "r01_into_tray.jpeg",
            "r01_onto_source.jpeg",
            "r01_pick_source.jpeg",
            "r02_into_tray.jpeg",
            "r02_onto_source.jpeg",
            "r02_pick_source.jpeg",
        ]

        data = json.loads((out / "samples.json").read_text(encoding="utf-8"))
        assert data["block_color"] == "RED" and data["tray_color"] == "BLUE"
        assert data["place_anchor_z_mm"] == pytest.approx(BLOCK_TOP_ANCHOR_Z * 1000.0)
        assert data["source_original"] == {
            "x_mm": 50.0,
            "y_mm": 30.0,
            "z_mm": SOURCE_ANCHOR_Z * 1000.0,
            "yaw_deg": 0.0,
        }
        assert len(data["samples"]) == 4
        sample = data["samples"][0]
        assert {"round_index", "direction", "commanded", "actual", "deviation", "image", "status"} <= set(sample)

    @pytest.mark.asyncio
    async def test_report_grouped_stats(self, tmp_path):
        """报告分组统计与纯计算一致：槽内均值模 5mm，空区均值向量 (√2 方向)。"""
        session, _, _, _ = _make_session(tmp_path, rounds=2)
        await session.start()
        await session.run()
        report_path = await session.finalize()

        text = report_path.read_text(encoding="utf-8")
        assert "均值向量: (3.000, 4.000) mm" in text  # into_tray
        assert "均值向量: (1.000, 1.000) mm" in text  # onto_source


class TestStartValidation:
    @pytest.mark.asyncio
    async def test_unknown_waypoint_raises(self, tmp_path):
        """点位未示教 → 显式报错（零兜底）。"""
        session, robot, _, _ = _make_session(tmp_path)
        robot.waypoint_pose = lambda name: None
        with pytest.raises(PlaceVerifySessionError, match="点位"):
            await session.start()

    @pytest.mark.asyncio
    async def test_missing_block_top_layer_raises(self, tmp_path):
        """槽内物块顶层缺失 → 放置高度不可得，显式报错（零跨用途回退）。"""
        image_dir = tmp_path / "images"
        image_dir.mkdir()
        vm = _CaptureVm(image_dir)
        backend = _StubBackend(image_dir, vm, _happy_handler, with_block_top=False)

        robot = _FakeRobot()
        motion = _FakeMotion(robot)
        session = PlaceVerifySessionService(
            robot=robot,
            backend=backend,
            motion=motion,
            block_color="RED",
            tray_color="BLUE",
            rounds=1,
            output_dir=tmp_path / "place_verify" / "session",
        )
        with pytest.raises(PlaceVerifySessionError, match="槽内物块顶层"):
            await session.start()
