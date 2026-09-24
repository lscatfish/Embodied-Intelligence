# SPDX-License-Identifier: Apache-2.0
"""PlaneCalibrationService 测量输入制直测（#1878）。

块高 H/槽高 S 人工测量输入 → 盘面 = anchor − H、台面 = 盘面 − S，一步写平面存档；
下游 surface_geometry 自推导块高 = anchor − 盘面 = H 严格成立。触摸会话
（slot/table 两步 + collector + jog）已随测量输入制退役（测试同生共死）。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

# tests/vision 目录入 sys.path（camera_model_testkit 共享符号）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

from camera_model_testkit import ANCHOR_TOUCH, synthetic_model  # noqa: E402

from embodied_agent.calibration.plane.errors import PlaneCalibrationError  # noqa: E402
from embodied_agent.calibration.plane.service import MIN_TRAY_HEIGHT_MM, PlaneCalibrationService  # noqa: E402
from embodied_agent.camera.store import CameraModelStore  # noqa: E402

# 场景几何：块高 30mm；盘面相对台面 +240mm（锚定台面口径 2026-09-25：标定块摆在
# 工作台台面上，台面 = anchor − 块高、盘面 = 台面 + 槽高）
BLOCK_HEIGHT_MM = 30.0
SLOT_HEIGHT_MM = 240.0


def _service(tmp_path) -> tuple[PlaneCalibrationService, CameraModelStore]:
    store = CameraModelStore(tmp_path / "camera_model.json")
    return PlaneCalibrationService(camera_model_store=store), store


@pytest.mark.asyncio
async def test_publish_requires_published_model(tmp_path):
    service, store = _service(tmp_path)
    with pytest.raises(PlaneCalibrationError, match="请先完成相机模型标定"):
        await service.publish(block_height_mm=BLOCK_HEIGHT_MM, slot_height_mm=SLOT_HEIGHT_MM)


@pytest.mark.asyncio
async def test_publish_computes_archives_from_anchor(tmp_path):
    """台面 = anchor − 块高、盘面 = 台面 + 槽高（锚定台面口径）；存档落盘且指纹可读。"""
    service, store = _service(tmp_path)
    store.publish(synthetic_model(), plane_archives=None)
    result = await service.publish(block_height_mm=BLOCK_HEIGHT_MM, slot_height_mm=SLOT_HEIGHT_MM)
    assert result["published"] is True
    assert result["warnings"] == []
    assert result["table_touch_z"] == pytest.approx(ANCHOR_TOUCH - 0.03, abs=1e-12)
    assert result["slot_floor_touch_z"] == pytest.approx(ANCHOR_TOUCH - 0.03 + SLOT_HEIGHT_MM / 1000.0, abs=1e-9)
    assert result["block_height_m"] == pytest.approx(0.03, abs=1e-12)
    stored = store.load()
    assert stored is not None and stored.plane_archives is not None
    assert stored.plane_archives.table_touch_z == pytest.approx(ANCHOR_TOUCH - 0.03, abs=1e-12)
    assert stored.plane_archives.slot_floor_touch_z == pytest.approx(
        ANCHOR_TOUCH - 0.03 + SLOT_HEIGHT_MM / 1000.0, abs=1e-9
    )


@pytest.mark.asyncio
async def test_publish_small_slot_height_warns_not_blocks(tmp_path):
    """槽高低于阈值只警告不阻断（沿旧触摸链 sanity「盘面须明显高于台面」语义）。"""
    service, store = _service(tmp_path)
    store.publish(synthetic_model(), plane_archives=None)
    result = await service.publish(block_height_mm=BLOCK_HEIGHT_MM, slot_height_mm=2.0)
    assert result["published"] is True
    assert len(result["warnings"]) == 1
    assert f"{MIN_TRAY_HEIGHT_MM:.0f}mm" in result["warnings"][0]
    assert store.load().plane_archives is not None


@pytest.mark.asyncio
async def test_publish_rejects_nonpositive_block_height(tmp_path):
    service, store = _service(tmp_path)
    store.publish(synthetic_model(), plane_archives=None)
    for bad in (0.0, -30.0, float("nan")):
        with pytest.raises(PlaneCalibrationError) as exc_info:
            await service.publish(block_height_mm=bad, slot_height_mm=SLOT_HEIGHT_MM)
        assert exc_info.value.status_code == 400
    assert store.load().plane_archives is None  # 拒绝路径不写存档


@pytest.mark.asyncio
async def test_publish_overwrites_existing_archives(tmp_path):
    """重复发布覆盖旧档（测量纠错入口），指纹随内容变化。"""
    service, store = _service(tmp_path)
    store.publish(synthetic_model(), plane_archives=None)
    first = await service.publish(block_height_mm=BLOCK_HEIGHT_MM, slot_height_mm=SLOT_HEIGHT_MM)
    second = await service.publish(block_height_mm=BLOCK_HEIGHT_MM, slot_height_mm=SLOT_HEIGHT_MM + 1.0)
    assert second["published"] is True
    # 锚定台面口径：槽高变化只抬盘面（台面 = anchor − 块高不受槽高影响）
    assert second["table_touch_z"] == pytest.approx(first["table_touch_z"], abs=1e-12)
    assert second["slot_floor_touch_z"] == pytest.approx(first["slot_floor_touch_z"] + 0.001, abs=1e-12)
    stored = store.load()
    assert stored is not None
    assert stored.plane_archives is not None
    assert stored.plane_archives.table_touch_z == pytest.approx(second["table_touch_z"], abs=1e-12)


def test_module_contract_no_touch_session_surface():
    """同生共死：触摸会话面（序列/collector/jog/会话视图）不再从 plane 域导出。"""
    import embodied_agent.calibration.plane as plane_pkg

    exported = set(plane_pkg.__all__)
    assert "PlaneCalibrationService" in exported
    for gone in ("PLANE_SEQUENCE", "PlaneCalibrationSession"):
        assert gone not in exported
    service = plane_pkg.PlaneCalibrationService(camera_model_store=CameraModelStore(Path("unused.json")))
    for gone in ("start", "confirm_step", "prepare_step", "skip_step", "jog", "cancel", "session_view"):
        assert not hasattr(service, gone), f"触摸会话方法 {gone} 应已退役"
    assert asyncio.iscoroutinefunction(service.publish)
