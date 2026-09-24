# SPDX-License-Identifier: Apache-2.0
"""VisionService 抓放目标组装（issue #637 收口件）：高度语义单点的行为矩阵。

build_pick_target / build_place_target / block_top_touch_z 是全仓抓放高度组装
唯一实现（生产装配步 / 补偿学习 / 放置校正教学 / 归中双拍共用）。本文件经
VisionService 公开接口锁分支矩阵：OpenCV+有存档按全触摸链（#590/#660）组装、
存档缺省 / VM 后端 / press_m=None 时原 z 不动。期望值由 testkit 存档常数独立
手算（oracle），不复制生产公式。
"""

from __future__ import annotations

import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import ANCHOR_TOUCH, build_backend, flange_pose, synthetic_model  # noqa: E402

from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.vision.models import BlockObject, TrayObject  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.service import VisionService  # noqa: E402

_CAPTURE = flange_pose()
_BLOCK_Z = 0.048  # 检测输出的基础 z（逐帧估高口径，不进指令 z）
_TRAY_Z = 0.062  # 槽底接触高度（检测原样）
_PRESS_M = 0.004  # 下压量（config grip_press_m 默认同量级）


class _VmStubBackend:
    """VM 形态后端：非 OpenCVDetectBackend 实例，服务视为无存档能力。"""


def _make_block() -> BlockObject:
    return BlockObject(x=0.31, y=-0.12, z=_BLOCK_Z, angle=12.5, capture_pose=_CAPTURE, color="红")


def _make_tray() -> TrayObject:
    return TrayObject(x=0.42, y=0.21, z=_TRAY_Z, angle=-3.0, capture_pose=_CAPTURE, color="黄")


def _opencv_service(tmp_path, *, with_archives: bool) -> tuple[VisionService, float, float]:
    """构造真实 store+OpenCV 后端的 VisionService，返回 (服务, 台面触摸, 块高)。

    块高 = anchor 块顶触摸 − 台面触摸（#660 差分口径，锚定台面 2026-09-25，
    backend 读取点同式），此处按存档常数手算作为独立 oracle。
    """
    if with_archives:
        _store, backend, archives = build_backend(tmp_path)
        table_touch = archives.table_touch_z
        block_height = ANCHOR_TOUCH - archives.table_touch_z  # 锚定台面差分口径（2026-09-25）
    else:
        store = CameraModelStore(tmp_path / "bare.json")
        store.publish(synthetic_model(), plane_archives=None)  # 模块 1 已发布、模块 2 未标定
        backend = OpenCVDetectBackend.load_all(store)
        table_touch, block_height = None, None
    return VisionService(vm=None, backend=backend), table_touch, block_height


class TestBuildPickTarget:
    def test_with_archives_assembles_touch_chain(self, tmp_path):
        """有存档：pick.z = 台面触摸 + 块高 − 下压量；XY/角度/拍照位姿透传。"""
        vision, table_touch, block_height = _opencv_service(tmp_path, with_archives=True)
        assert table_touch is not None and block_height is not None

        target = vision.build_pick_target(_make_block(), press_m=_PRESS_M)

        assert target.z == pytest.approx(table_touch + block_height - _PRESS_M, abs=1e-12)
        assert target.x == pytest.approx(0.31)
        assert target.y == pytest.approx(-0.12)
        assert target.angle_deg == pytest.approx(12.5)
        assert target.capture_pose is _CAPTURE

    @pytest.mark.parametrize("with_archives", [False, True])
    def test_press_none_keeps_z(self, tmp_path, with_archives):
        """press_m=None（config 缺省不下压）：即便存档齐备也原 z 不动。"""
        vision, _t, _b = _opencv_service(tmp_path, with_archives=with_archives)

        target = vision.build_pick_target(_make_block(), press_m=None)

        assert target.z == pytest.approx(_BLOCK_Z)

    def test_without_archives_keeps_z(self, tmp_path):
        """存档缺省（模块 2 未标定）：原 z 不动。"""
        vision, table_touch, block_height = _opencv_service(tmp_path, with_archives=False)
        assert table_touch is None and block_height is None

        target = vision.build_pick_target(_make_block(), press_m=_PRESS_M)

        assert target.z == pytest.approx(_BLOCK_Z)

    def test_vm_backend_keeps_z(self):
        """VM 后端（无存档能力）：原 z 不动。"""
        vision = VisionService(vm=None, backend=_VmStubBackend())

        target = vision.build_pick_target(_make_block(), press_m=_PRESS_M)

        assert target.z == pytest.approx(_BLOCK_Z)


class TestBuildPlaceTarget:
    def test_with_archives_lifts_by_block_height(self, tmp_path):
        """有存档：place.z = 槽底(tray.z) + 块高；XY/角度/拍照位姿透传。"""
        vision, _table_touch, block_height = _opencv_service(tmp_path, with_archives=True)
        assert block_height is not None

        target = vision.build_place_target(_make_tray())

        assert target.z == pytest.approx(_TRAY_Z + block_height, abs=1e-12)
        assert target.x == pytest.approx(0.42)
        assert target.y == pytest.approx(0.21)
        assert target.angle_deg == pytest.approx(-3.0)
        assert target.capture_pose is _CAPTURE

    def test_with_archives_press_subtracts(self, tmp_path):
        """有存档 + 放置下压：place.z = 槽底 + 块高 − 下压量（吸盘收缩吸收锚定/持块口径差）。"""
        vision, _table_touch, block_height = _opencv_service(tmp_path, with_archives=True)
        assert block_height is not None

        target = vision.build_place_target(_make_tray(), press_m=_PRESS_M)

        assert target.z == pytest.approx(_TRAY_Z + block_height - _PRESS_M, abs=1e-12)

    def test_press_none_keeps_z(self, tmp_path):
        """press_m=None（config 未传）：不缺省压深，块高组装照常（既有默认行为不变）。"""
        vision, _t, block_height = _opencv_service(tmp_path, with_archives=True)
        assert block_height is not None

        target = vision.build_place_target(_make_tray(), press_m=None)

        assert target.z == pytest.approx(_TRAY_Z + block_height, abs=1e-12)

    def test_without_archives_keeps_z(self, tmp_path):
        """存档缺省：原 z 不动。"""
        vision, _t, block_height = _opencv_service(tmp_path, with_archives=False)
        assert block_height is None

        target = vision.build_place_target(_make_tray())

        assert target.z == pytest.approx(_TRAY_Z)

    def test_vm_backend_keeps_z(self):
        """VM 后端：原 z 不动。"""
        vision = VisionService(vm=None, backend=_VmStubBackend())

        target = vision.build_place_target(_make_tray())

        assert target.z == pytest.approx(_TRAY_Z)


class TestBlockTopTouchZ:
    def test_with_archives_returns_sum(self, tmp_path):
        """齐备：台面触摸 + 块高（归中双拍平面口径）。"""
        vision, table_touch, block_height = _opencv_service(tmp_path, with_archives=True)

        assert vision.block_top_touch_z() == pytest.approx(table_touch + block_height, abs=1e-12)

    def test_without_archives_returns_none(self, tmp_path):
        vision, _t, _b = _opencv_service(tmp_path, with_archives=False)

        assert vision.block_top_touch_z() is None

    def test_vm_backend_returns_none(self):
        vision = VisionService(vm=None, backend=_VmStubBackend())

        assert vision.block_top_touch_z() is None
