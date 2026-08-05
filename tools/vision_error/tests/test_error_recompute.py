"""视觉误差离线重算测试（issue #255，issue #257 迁 tools/vision_error/）：同一构造图像 + 两种注入算法 → A/B 对比报告。

算法注入点验收：解算算法可插拔，对存盘样本 + 原图重新解算，产出结构化
对比结果与对比报告文件。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from error_recompute import (  # noqa: E402
    ErrorRecomputeService,
    ProductionSolveAlgorithm,
)

from embodied_agent.calibration.homography_catalog import (  # noqa: E402
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.robot.pose import RobotPose  # noqa: E402
from embodied_agent.vision.opencv.homography import HomographyModel  # noqa: E402

OBS_POSE = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)


def _det(u: float, v: float) -> dict:
    return {
        "center_u": u,
        "center_v": v,
        "angle_deg": 0.0,
        "area": 400.0,
        "corners_px": [(u - 10, v - 10), (u + 10, v - 10), (u + 10, v + 10), (u - 10, v + 10)],
    }


class _AlgoA:
    """算法 A：固定检出像素 (200,100)，复现存盘样本口径。"""

    name = "algo_a"

    def detect(self, image, color, waypoint):
        return [_det(200.0, 100.0)]


class _AlgoB:
    """算法 B：按图像亮度切换检出像素（亮图偏 20px），且 GREEN 恒掉色。"""

    name = "algo_b"

    def detect(self, image, color, waypoint):
        if color == "GREEN":
            return []
        return [_det(200.0, 100.0) if image.mean() < 128 else _det(220.0, 100.0)]


class _AlgoC:
    """算法 C：RED 仅暗图（站位 0）检出、亮图掉色；GREEN 两站恒检出。"""

    name = "algo_c"

    def detect(self, image, color, waypoint):
        if color == "RED":
            return [_det(200.0, 100.0)] if image.mean() < 128 else []
        return [_det(400.0, 300.0)]


def _make_session_dir(tmp_path):
    """构造存盘会话：2 站位（±25mm 偏移）× RED/GREEN 两色。

    存盘样本口径 = 算法 A（像素 200,100）：站位 0 世界 (75,25)，站位 1 (125,75)。
    """
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    # 站位 0 暗图、站位 1 亮图（算法 B 借此区分站位）
    cv2.imwrite(str(session_dir / "station_000.jpeg"), np.zeros((96, 128, 3), np.uint8))
    cv2.imwrite(str(session_dir / "station_001.jpeg"), np.full((96, 128, 3), 255, np.uint8))

    def _pose(dx):
        return {k: float(v) for k, v in vars(OBS_POSE).items()} | {"x": OBS_POSE.x + dx, "y": OBS_POSE.y + dx}

    stations = []
    samples = []
    for index, dx in enumerate((-0.025, 0.025)):
        stations.append(
            {
                "index": index,
                "label": f"grid-{index}",
                "kind": "grid",
                "offset_mm": [dx * 1000, dx * 1000],
                "pose": _pose(dx),
                "image": f"station_{index:03d}.jpeg",
                "status": "captured",
                "reject_reason": None,
            }
        )
        for color, (u, v) in (("RED", (200.0, 100.0)), ("GREEN", (400.0, 300.0))):
            samples.append(
                {
                    "color": color,
                    "station_index": index,
                    "station_label": f"grid-{index}",
                    "pixel_u": u,
                    "pixel_v": v,
                    "world_x_mm": u * 0.5 + dx * 1000,
                    "world_y_mm": v * 0.5 + dx * 1000,
                    "image": f"station_{index:03d}.jpeg",
                    "pose": _pose(dx),
                }
            )
    payload = {
        "version": 1,
        "waypoint": "source_area_obs",
        "layer": "default",
        "shape": "grid3x3",
        "step_mm": 25.0,
        "started_at": "2026-08-05T12:00:00",
        "image_width": 128,
        "image_height": 96,
        "dz_tolerance_mm": 1.0,
        "rotation_tolerance_deg": 0.2,
        "calibration_pose": {k: float(v) for k, v in vars(OBS_POSE).items()},
        "stations": stations,
        "samples": samples,
        "missing": [],
    }
    (session_dir / "samples.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    catalog_dir = tmp_path / "homography"
    model = HomographyModel()
    model._matrix = np.array([[0.5, 0, 0], [0, 0.5, 0], [0, 0, 1]], dtype=np.float64)
    catalog = HomographyCatalog(catalog_dir)
    catalog.publish(
        LayerDraft(LayerRef(LayerScope("source_area_obs"), "default"), model, anchor_z=0.0, calibration_pose=OBS_POSE)
    )
    return session_dir, catalog


class TestOfflineRecompute:
    @pytest.mark.asyncio
    async def test_ab_comparison_structure(self, tmp_path):
        """同一存盘会话 + 两种注入算法：各自出报告 + 对比报告结构正确。"""
        session_dir, catalog = _make_session_dir(tmp_path)
        service = ErrorRecomputeService(catalog=catalog)

        result = await service.recompute(session_dir, [_AlgoA(), _AlgoB()])

        # 算法 A 复现存盘口径：与存盘样本统计一致（两站世界 (75,25)/(125,75) → 偏差 25√2mm）
        stored_red = result.stored_report.color("RED")
        algo_a_red = result.algorithm_reports["algo_a"].color("RED")
        assert stored_red.max_dev_mm == pytest.approx(25.0 * 2**0.5)
        assert algo_a_red.max_dev_mm == pytest.approx(stored_red.max_dev_mm)
        assert algo_a_red.mean_x_mm == pytest.approx(stored_red.mean_x_mm)

        # 算法 B 亮图偏移 20px：站位 1 世界 (135,75) → 偏差 hypot(30,25)，与 A 拉开
        algo_b_red = result.algorithm_reports["algo_b"].color("RED")
        assert algo_b_red.max_dev_mm == pytest.approx((30.0**2 + 25.0**2) ** 0.5)
        assert algo_b_red.mean_x_mm == pytest.approx(105.0)

        # 算法 B 的 GREEN 全程掉色 → 缺失事件 + 样本不足警示
        algo_b_green = result.algorithm_reports["algo_b"].color("GREEN")
        assert algo_b_green.sample_count == 0
        assert algo_b_green.missing_stations == (0, 1)
        assert algo_b_green.warnings

    @pytest.mark.asyncio
    async def test_report_files_on_disk(self, tmp_path):
        """落盘：每算法一份 report_<算法>.txt + report_compare.txt 对比报告。"""
        session_dir, catalog = _make_session_dir(tmp_path)
        service = ErrorRecomputeService(catalog=catalog)

        result = await service.recompute(session_dir, [_AlgoA(), _AlgoB()])

        assert result.compare_path == session_dir / "report_compare.txt"
        text = result.compare_path.read_text(encoding="utf-8")
        assert "stored" in text and "algo_a" in text and "algo_b" in text
        assert "RED" in text and "GREEN" in text
        for name in ("algo_a", "algo_b"):
            algo_report = (session_dir / f"report_{name}.txt").read_text(encoding="utf-8")
            assert "视觉误差" in algo_report

    @pytest.mark.asyncio
    async def test_default_algorithm_is_production(self):
        """默认注入算法 = 当前生产算法（minAreaRect 检测管线）。"""
        algo = ProductionSolveAlgorithm()
        assert algo.name == "minarect"

    @pytest.mark.asyncio
    async def test_missing_session_dir_raises(self, tmp_path):
        """会话目录/samples.json 缺失 → 显式报错（零兜底）。"""
        from error_recompute import RecomputeError

        service = ErrorRecomputeService(catalog=HomographyCatalog(tmp_path / "homography"))
        with pytest.raises(RecomputeError):
            await service.recompute(tmp_path / "nonexistent", [_AlgoA()])

    @pytest.mark.asyncio
    async def test_uncalibrated_waypoint_raises_recompute_error(self, tmp_path):
        """目录层领域错误仍包装为 RecomputeError（except 收窄后不回退；编程错误不上包）。"""
        from error_recompute import RecomputeError

        session_dir, catalog = _make_session_dir(tmp_path)
        payload_path = session_dir / "samples.json"
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        payload["waypoint"] = "nowhere_obs"
        payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        with pytest.raises(RecomputeError):
            await ErrorRecomputeService(catalog=catalog).recompute(session_dir, [_AlgoA()])

    @pytest.mark.asyncio
    async def test_algorithm_missing_event_has_expected_pixel(self, tmp_path):
        """算法路径掉色也含预期像素：该算法本轮该色世界均值 → 减站位位移 → 单应逆映射。

        RED 站位 0（暗图）像素(200,100) → 世界(75,25)；站位 1（亮图，偏移 +25,+25mm）
        掉色 → 预期平面(50,0) → 像素(100,0)。
        """
        session_dir, catalog = _make_session_dir(tmp_path)
        service = ErrorRecomputeService(catalog=catalog)

        result = await service.recompute(session_dir, [_AlgoC()])

        text = result.algorithm_reports["algo_c"].render_text()
        assert "预期像素=(100.0,0.0)" in text

    @pytest.mark.asyncio
    async def test_stored_missing_expected_pixel_roundtrip(self, tmp_path):
        """存盘缺失事件的预期像素原样进入存盘基准报告。"""
        session_dir, catalog = _make_session_dir(tmp_path)
        payload_path = session_dir / "samples.json"
        payload = json.loads(payload_path.read_text(encoding="utf-8"))
        payload["missing"].append(
            {
                "color": "RED",
                "station_index": 2,
                "station_label": "manual-0",
                "expected_u": 150.0,
                "expected_v": 100.0,
                "image": "station_000.jpeg",
            }
        )
        payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

        result = await ErrorRecomputeService(catalog=catalog).recompute(session_dir, [_AlgoA()])

        assert "预期像素=(150.0,100.0)" in result.stored_report.render_text()
