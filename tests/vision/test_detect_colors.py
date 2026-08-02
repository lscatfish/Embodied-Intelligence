"""OpenCV 后端一图多色检测测试（issue #208）：detect_colors 一次拍照、同帧多色。

站位外循环建图的视觉层支撑：每站位只 CAPTURE 一次，同一张图逐色检测，
各色结果与逐色 detect_with_evidence 等价。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.calibration.homography_catalog import (  # noqa: E402
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.robot.pose import RobotPose  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.opencv.homography import HomographyModel  # noqa: E402


class _CountingVm:
    """CAPTURE 计数 mock：一图多色的核心断言对象（每站位只拍一张）。"""

    def __init__(self):
        self.capture_count = 0

    async def capture_task_card(self):
        self.capture_count += 1
        return "00_20260802120000000.jpeg"


class _StubDetectBackend(OpenCVDetectBackend):
    """本地像素检测打桩（不读真图）：记录每次检测用的图像路径，按色返回固定候选。"""

    def __init__(self, image_dir, vm):
        model = HomographyModel()
        model._matrix = np.array([[0.5, 0, 0], [0, 0.5, 0], [0, 0, 1]], dtype=np.float64)  # pixel * 0.5 = mm
        model._reproj_error = 0.5
        catalog = HomographyCatalog(image_dir / "homography")
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope("source_area_obs"), "default"),
                model,
                anchor_z=0.0,
                calibration_pose=RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0),
            )
        )
        super().__init__(
            calibrations=catalog.inventory(),
            image_dir=str(image_dir),
            vm_client=vm,
            catalog=catalog,
        )
        self.detect_calls: list[tuple[str, str]] = []  # (image_path, color)

    def _detect_sync(self, path, color, waypoint=None):
        from embodied_agent.vision.colors import to_en

        self.detect_calls.append((path, color))
        if to_en(color) != "RED":
            return []
        return [
            {
                "center_u": 200.0,
                "center_v": 100.0,
                "corners_px": [(190.0, 90.0), (210.0, 90.0), (210.0, 110.0), (190.0, 110.0)],
            }
        ]


class TestDetectColorsOneShotMultiColor:
    @pytest.mark.asyncio
    async def test_one_capture_shared_image_per_station(self, tmp_path):
        """一次拍照、同帧多色：CAPTURE 只调一次，各色检测共用同一图像路径。"""
        (tmp_path / "00_20260802120000000.jpeg").write_bytes(b"\xff\xd8\xff")  # 伪 jpeg（检测已打桩不读内容）
        vm = _CountingVm()
        backend = _StubDetectBackend(tmp_path, vm)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)

        batches = await backend.detect_colors(["红", "绿", "蓝"], "source_area_obs", pose)

        assert vm.capture_count == 1  # 旧逐色路径为每色一次（3 次）
        assert [path for path, _ in backend.detect_calls] == [str(tmp_path / "00_20260802120000000.jpeg")] * 3
        assert set(batches) == {"红", "绿", "蓝"}
        # 各色批次共用同一张图
        assert {b.image_path for b in batches.values()} == {str(tmp_path / "00_20260802120000000.jpeg")}

    @pytest.mark.asyncio
    async def test_per_color_results_equivalent_to_single_detect(self, tmp_path):
        """同色结果与逐色 detect_with_evidence 等价（同模型同解算，仅拍照次数不同）。"""
        (tmp_path / "00_20260802120000000.jpeg").write_bytes(b"\xff\xd8\xff")
        vm = _CountingVm()
        backend = _StubDetectBackend(tmp_path, vm)
        pose = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)

        multi = await backend.detect_colors(["红"], "source_area_obs", pose)
        single = await backend.detect_with_evidence("红", "source_area_obs", pose)

        assert vm.capture_count == 2  # multi 1 次 + single 1 次
        multi_obj, single_obj = multi["红"].objects[0], single.objects[0]
        assert multi_obj.x == pytest.approx(single_obj.x)
        assert multi_obj.y == pytest.approx(single_obj.y)
        assert multi_obj.z == pytest.approx(single_obj.z)
        # 像素 (200,100) → H → (100mm, 50mm) → (0.1m, 0.05m)
        assert multi_obj.x == pytest.approx(0.1)
        assert multi_obj.y == pytest.approx(0.05)
