# SPDX-License-Identifier: Apache-2.0
"""落槽测量（issue #310）：VisionService 高阶测量方法 + exclude_near 排除收编。

measure_placement 是生产放置确认与补偿学习共用的唯一落槽语义：
检测 → 统一双帧复核 → 最近点消歧 → 槽位容差判定 → 结构化结果。
"""

from __future__ import annotations

import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_RED, EN_YELLOW  # noqa: E402

from embodied_agent.vision.models import VisionObject  # noqa: E402
from embodied_agent.vision.opencv.backend import (  # noqa: E402
    PLANE_SLOT_BLOCK_TOP,
    OpenCVDetectBackend,
    OpenCVDetectionBatch,
)
from embodied_agent.vision.service import VisionService  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402

_POSE = RobotPose(x=0.0, y=0.0, z=0.2, qw=1.0)
_EXPECTED = (0.40, 0.20)


class _ScriptedMeasureBackend(OpenCVDetectBackend):
    """按脚本逐帧返回块检出（每帧 = 一次 detect_colors 调用）。

    slot_block_top 存档值可注入（None = 未标定窗口期，落槽测量走估高平面）。
    """

    def __init__(
        self,
        frames: list[list[VisionObject]],
        *,
        slot_block_top_touch_z: float | None = None,
        default_hit: VisionObject | None = None,
    ):
        self._frames = list(frames)
        self.calls = 0
        self.planes: list[str | None] = []
        self._slot_block_top_touch_z = slot_block_top_touch_z
        self._default_hit = default_hit  # 默认阈值回退命中候选（None = 回退无果）
        self.default_prior_calls = 0

    def slot_block_top_touch_z(self) -> float | None:
        return self._slot_block_top_touch_z

    async def detect_colors(self, colors, waypoint, capture_pose, *, plane=None):
        self.calls += 1
        self.planes.append(plane)
        objects = self._frames.pop(0) if self._frames else []
        return {
            color: OpenCVDetectionBatch(
                # detections 与 objects 一一对齐（issue #673 生产接缝：落槽测量携带最近点像素）
                objects=objects,
                detections=[{"center_u": 0.0, "center_v": 0.0} for _ in objects],
                image_path=f"/fake/frame{self.calls}.jpg",
                plane=plane,
            )
            for color in colors
        }

    async def detect_with_evidence(self, color, waypoint, capture_pose, *, plane=None):
        objects = self._frames.pop(0) if self._frames else []
        return OpenCVDetectionBatch(
            objects=objects,
            detections=[{"center_u": 0.0, "center_v": 0.0} for _ in objects],
            image_path="/fake/evidence.jpg",
            plane=plane,
        )

    async def detect_placement_default_prior(self, block_color, waypoint, capture_pose, *, plane_touch_z, image_path):
        self.default_prior_calls += 1
        if self._default_hit is None:
            return None
        return OpenCVDetectionBatch(
            objects=[self._default_hit],
            detections=[{"center_u": 0.0, "center_v": 0.0}],
            image_path=image_path,
            plane=PLANE_SLOT_BLOCK_TOP,
        )


def _service(backend) -> VisionService:
    return VisionService(None, backend)


class _LogRecorder:
    """AgentLogger 最小 fake：只记 (module, action, message) 三元组。"""

    def __init__(self):
        self.lines: list[tuple[str, str, str]] = []

    def log(self, module: str, action: str, message: str, level: str = "info") -> None:
        self.lines.append((module, action, message))


class TestMeasurePlacement:
    @pytest.mark.asyncio
    async def test_within_tolerance_returns_measurement(self):
        obj = VisionObject(x=0.405, y=0.198, z=0.06, angle=12.5)
        backend = _ScriptedMeasureBackend([[obj]])
        result = await _service(backend).measure_placement(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
        )
        assert result.failure is None
        assert result.measured is obj
        assert result.distance_m == pytest.approx(((0.005) ** 2 + (0.002) ** 2) ** 0.5)
        assert result.image_path == "/fake/frame1.jpg"
        assert backend.calls == 1  # 首帧即检出，不多拍
        # 平面档案缺省（模块 2 未标定窗口期）：落槽测量降级回逐检测估高（#590）
        assert backend.planes == [None]

    @pytest.mark.asyncio
    async def test_archives_present_solves_on_slot_block_top_plane(self):
        """落槽块顶已知平面（2026-09-25 红块事故修复）：存档齐备时解算平面不再是
        逐检测估高——掩码面积亏蚀只脏 z，xy 不吃偏轴视差。"""
        obj = VisionObject(x=0.405, y=0.198, z=0.41, angle=12.5)
        backend = _ScriptedMeasureBackend([[obj]], slot_block_top_touch_z=0.41)
        result = await _service(backend).measure_placement(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
        )
        assert result.failure is None
        assert backend.planes == [PLANE_SLOT_BLOCK_TOP]

    @pytest.mark.asyncio
    async def test_nearest_of_multiple_candidates(self):
        far = VisionObject(x=0.40, y=0.35, z=0.06, angle=0.0)
        near = VisionObject(x=0.401, y=0.20, z=0.06, angle=1.0)
        backend = _ScriptedMeasureBackend([[far, near]])
        result = await _service(backend).measure_placement(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
        )
        assert result.failure is None
        assert result.measured is near

    @pytest.mark.asyncio
    async def test_out_of_tolerance(self):
        obj = VisionObject(x=0.45, y=0.20, z=0.06, angle=0.0)  # 距期望 50mm > 20mm
        backend = _ScriptedMeasureBackend([[obj]])
        result = await _service(backend).measure_placement(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
        )
        assert result.failure == "out_of_tolerance"
        assert result.measured is obj
        assert result.distance_m == pytest.approx(0.05)
        assert result.image_path == "/fake/frame1.jpg"

    @pytest.mark.asyncio
    async def test_out_of_tolerance_logs_four_values(self):
        """复检失败四值结构化日志（issue #1889）：expected/measured/distance/容差一行可读。"""
        obj = VisionObject(x=0.45, y=0.20, z=0.06, angle=0.0)
        backend = _ScriptedMeasureBackend([[obj]])
        recorder = _LogRecorder()
        await VisionService(None, backend, logger=recorder).measure_placement(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
        )
        # @logged 装饰器另有 调用/完成 行，按 action 取四值行
        recheck_lines = [line for line in recorder.lines if line[1] == "recheck_failed"]
        assert len(recheck_lines) == 1
        _module, _action, message = recheck_lines[0]
        assert "expected (400.0,200.0)mm" in message
        assert "measured (450.0,200.0)mm" in message
        assert "distance 50.0mm" in message
        assert "容差门 20mm" in message

    @pytest.mark.asyncio
    async def test_double_frame_recovers_single_frame_miss(self):
        obj = VisionObject(x=0.40, y=0.20, z=0.06, angle=0.0)
        backend = _ScriptedMeasureBackend([[], [obj]])
        result = await _service(backend).measure_placement(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
        )
        assert result.failure is None
        assert result.measured is obj
        assert backend.calls == 2

    @pytest.mark.asyncio
    async def test_empty_profile_recovers_via_default_prior(self):
        """空检出 → 默认阈值回退命中（唯一候选）→ 复检通过（2026-09-27 紫块事故族）。

        档案贴边空检出不再直接 not_detected：同帧默认范围再认一次，唯一候选
        采纳、留 default_prior_fallback 痕。"""
        obj = VisionObject(x=0.402, y=0.199, z=0.06, angle=1.0)
        backend = _ScriptedMeasureBackend([[]], slot_block_top_touch_z=0.06, default_hit=obj)
        recorder = _LogRecorder()
        result = await VisionService(None, backend, logger=recorder).measure_placement(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
        )
        assert result.failure is None
        assert result.measured is obj
        assert backend.default_prior_calls == 1
        assert backend.calls == 1  # 同帧复检，不重拍
        assert any(action == "default_prior_fallback" for _m, action, _msg in recorder.lines)

    @pytest.mark.asyncio
    async def test_both_frames_empty_is_not_detected(self):
        backend = _ScriptedMeasureBackend([[], []])
        result = await _service(backend).measure_placement(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
        )
        assert result.failure == "not_detected"
        assert result.measured is None
        assert result.image_path == "/fake/frame2.jpg"  # 末帧留作证据
        assert backend.calls == 2

    @pytest.mark.asyncio
    async def test_requires_opencv_backend(self):
        class _VmOnlyBackend:
            async def detect(self, *args, **kwargs):
                return []

            def reload(self):
                pass

            def remove(self):
                pass

        with pytest.raises(RuntimeError, match="OpenCV"):
            await _service(_VmOnlyBackend()).measure_placement(
                EN_RED, _POSE, waypoint=TARGET_AREA_OBS, expected_xy=_EXPECTED
            )


class TestConfirmPlacedOnMeasurement:
    """生产放置确认收编到测量方法上（bool 语义不变）。"""

    @pytest.mark.asyncio
    async def test_in_slot_confirms(self):
        obj = VisionObject(x=0.401, y=0.20, z=0.06, angle=0.0)
        backend = _ScriptedMeasureBackend([[obj]])
        ok = await _service(backend).confirm_placed(
            EN_YELLOW, _POSE, waypoint=TARGET_AREA_OBS, block_color=EN_RED, expected_xy=_EXPECTED
        )
        assert ok is True

    @pytest.mark.asyncio
    async def test_out_of_slot_fails(self):
        obj = VisionObject(x=0.50, y=0.20, z=0.06, angle=0.0)
        backend = _ScriptedMeasureBackend([[obj]])
        ok = await _service(backend).confirm_placed(
            EN_YELLOW, _POSE, waypoint=TARGET_AREA_OBS, block_color=EN_RED, expected_xy=_EXPECTED
        )
        assert ok is False

    @pytest.mark.asyncio
    async def test_both_frames_empty_fails(self):
        backend = _ScriptedMeasureBackend([[], []])
        ok = await _service(backend).confirm_placed(
            EN_YELLOW, _POSE, waypoint=TARGET_AREA_OBS, block_color=EN_RED, expected_xy=_EXPECTED
        )
        assert ok is False
        assert backend.calls == 2


class TestExcludeNear:
    """exclude_near：排除集完全由调用方传入，走同一条就近排除（issue #310/#311）。"""

    @pytest.mark.asyncio
    async def test_exclude_near_marks_candidate_excluded(self):
        near = VisionObject(x=0.10, y=0.10, z=0.0, angle=0.0)
        far = VisionObject(x=0.40, y=0.40, z=0.0, angle=0.0)
        backend = _ScriptedMeasureBackend([[near, far]])
        svc = _service(backend)
        result = await svc.find_tray_detailed(EN_RED, _POSE, waypoint=TARGET_AREA_OBS, exclude_near=[(0.10, 0.10)])
        # 证据路径把 VisionObject 包装为 TrayObject，按坐标断言
        excluded = [c for c in result.candidates if c.excluded]
        assert len(excluded) == 1
        assert excluded[0].obj.x == pytest.approx(0.10)
        assert excluded[0].reason == "near_placed_object"
        assert result.selected.x == pytest.approx(0.40)

    @pytest.mark.asyncio
    async def test_exclude_near_combines_all_caller_points(self):
        near_world = VisionObject(x=0.10, y=0.10, z=0.0, angle=0.0)
        near_caller = VisionObject(x=0.20, y=0.20, z=0.0, angle=0.0)
        far = VisionObject(x=0.40, y=0.40, z=0.0, angle=0.0)
        backend = _ScriptedMeasureBackend([[near_world, near_caller, far]])
        svc = _service(backend)
        # 已放置位置 (0.10, 0.10) 与调用方额外排除点 (0.20, 0.20) 由调用方合并传入
        # （issue #311：视觉不再内部合并 world.placed_positions）
        result = await svc.find_tray_detailed(
            EN_RED, _POSE, waypoint=TARGET_AREA_OBS, exclude_near=[(0.10, 0.10), (0.20, 0.20)]
        )
        assert result.selected.x == pytest.approx(0.40)
        assert sum(1 for c in result.candidates if c.excluded) == 2
