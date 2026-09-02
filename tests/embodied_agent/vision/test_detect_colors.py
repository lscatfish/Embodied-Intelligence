# SPDX-License-Identifier: Apache-2.0
"""OpenCV 后端一图多色检测测试（issue #208）：detect_colors 一次拍照、同帧多色。

站位外循环建图的视觉层支撑：每站位只 CAPTURE 一次，同一张图逐色检测，
各色结果与逐色 detect_with_evidence 等价。
"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import build_backend, consistent_detection, flange_pose  # noqa: E402
from color_testkit import EN_RED, ZH_BLUE, ZH_GREEN, ZH_RED  # noqa: E402

from embodied_agent.vision.capture import VmFrameSource  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402


class _CountingVm:
    """CAPTURE 计数 mock：一图多色的核心断言对象（每站位只拍一张）。

    返回目录内绝对路径（与生产 VmClient._latest_image 一致）：_capture_once
    消费返回值后不再自行 glob，fake 须给出与落盘一致的路径（#1026）。
    """

    def __init__(self, image_dir):
        self.capture_count = 0
        self._image_path = str(Path(image_dir) / "00_20260802120000000.jpeg")

    async def capture_task_card(self):
        self.capture_count += 1
        return self._image_path


class _NoSaveVm:
    """CAPTURE 回执成功但图片未落盘（#1026）：返回空串，模拟等新图超时。"""

    async def capture_task_card(self):
        return ""


class _StubDetectBackend(OpenCVDetectBackend):
    """本地像素检测打桩（不读真图）：按色返回固定候选，不锁定像素检测内部。

    候选像素经 camera_model_testkit.consistent_detection 从合成模型自洽生成
    （30mm 方块投影），后端逐检测估高/解算全链路可跑真实数学。
    多色路径打桩在 detect_multi_sync（一次 imread 的多色入口，issue #1028）；
    单色路径 detect_sync 同步打桩（逐色对比用例用）。
    """

    def __init__(self, image_dir, vm):
        store, _backend, _archives = build_backend(image_dir)
        super().__init__(store, stored=store.load(), image_dir=str(image_dir), frame_source=VmFrameSource(vm))
        self.detect_calls: list[tuple[str, str]] = []  # (image_path, color)
        self.multi_sync_calls = 0  # 一次 imread 的多色入口调用计数（旧逐色路径 = 每色 1 次 imread）
        # 块造在台面平面（issue #1332：方块 XY 用台面存档解算，z = 解算平面）
        self._det = consistent_detection((0.366, -0.244), plane_touch_z=0.09)

    def _fixed_detections(self, color):
        from robot_protocol.colors import to_en

        return [self._det] if to_en(color) == EN_RED else []

    def detect_sync(self, path, color, waypoint=None):
        self.detect_calls.append((path, color))
        return self._fixed_detections(color)

    def detect_multi_sync(self, path, colors, waypoint=None):
        self.multi_sync_calls += 1
        result = {}
        for color in colors:
            self.detect_calls.append((path, color))
            result[color] = (self._fixed_detections(color), "default")
        return result


class TestDetectColorsOneShotMultiColor:
    @pytest.mark.asyncio
    async def test_one_capture_shared_image_per_station(self, tmp_path):
        """一次拍照、同帧多色：CAPTURE 只调一次、多色入口只调一次（一次 imread），各色共用同一图像路径。"""
        (tmp_path / "00_20260802120000000.jpeg").write_bytes(b"\xff\xd8\xff")  # 伪 jpeg（检测已打桩不读内容）
        vm = _CountingVm(tmp_path)
        backend = _StubDetectBackend(tmp_path, vm)
        pose = flange_pose()

        batches = await backend.detect_colors([ZH_RED, ZH_GREEN, ZH_BLUE], SOURCE_AREA_OBS, pose)

        assert vm.capture_count == 1  # 每站位只拍一张（旧逐色路径为每色一次）
        assert backend.multi_sync_calls == 1  # 一次 imread 的多色入口（旧逐色路径每色 1 次 imread+预处理）
        assert [path for path, _ in backend.detect_calls] == [str(tmp_path / "00_20260802120000000.jpeg")] * 3
        assert set(batches) == {ZH_RED, ZH_GREEN, ZH_BLUE}
        # 各色批次共用同一张图
        assert {b.image_path for b in batches.values()} == {str(tmp_path / "00_20260802120000000.jpeg")}

    @pytest.mark.asyncio
    async def test_capture_no_new_image_raises(self, tmp_path):
        """_capture_once 消费返回值：回执成功不落盘 → 空串 → 上抛 FileNotFoundError。

        目录已有旧图也不静默取旧图（否则旧帧解算过期坐标），失败沿既有链路浮出。
        """
        (tmp_path / "00_20260802120000000.jpeg").write_bytes(b"\xff\xd8\xff")  # 旧图仍在目录
        backend = _StubDetectBackend(tmp_path, _NoSaveVm())
        with pytest.raises(FileNotFoundError):
            await backend.detect_with_evidence(ZH_RED, SOURCE_AREA_OBS, flange_pose())

    @pytest.mark.asyncio
    async def test_per_color_results_equivalent_to_single_detect(self, tmp_path):
        """同色结果与逐色 detect_with_evidence 等价（同模型同解算，仅拍照次数不同）。"""
        (tmp_path / "00_20260802120000000.jpeg").write_bytes(b"\xff\xd8\xff")
        vm = _CountingVm(tmp_path)
        backend = _StubDetectBackend(tmp_path, vm)
        pose = flange_pose()

        multi = await backend.detect_colors([ZH_RED], SOURCE_AREA_OBS, pose)
        single = await backend.detect_with_evidence(ZH_RED, SOURCE_AREA_OBS, pose)

        assert vm.capture_count == 2  # multi 1 次 + single 1 次
        multi_obj, single_obj = multi[ZH_RED].objects[0], single.objects[0]
        assert multi_obj.x == pytest.approx(single_obj.x)
        assert multi_obj.y == pytest.approx(single_obj.y)
        assert multi_obj.z == pytest.approx(single_obj.z)
        # 与合成模型自洽：解算结果 = 方块真实世界位置（0.366, -0.244)m
        assert multi_obj.x == pytest.approx(0.366, abs=1e-4)
        assert multi_obj.y == pytest.approx(-0.244, abs=1e-4)
        # z = 台面解算平面接触高度（方块类 XY 用台面存档，z 非块高，issue #1332）
        assert multi_obj.z == pytest.approx(0.09, abs=1e-4)
