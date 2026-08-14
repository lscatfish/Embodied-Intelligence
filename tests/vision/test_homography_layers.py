"""批次②：多层标定（层存取/迁移/默认层/热更新/错误三分/会话恢复/409/Z 微调）。"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.homography_catalog import (
    DEFAULT_LAYER,
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.opencv.backend import CalibrationNotReadyError, OpenCVDetectBackend
from embodied_agent.vision.opencv.homography import HomographyModel

cv2 = pytest.importorskip("cv2")


def _make_model() -> HomographyModel:
    """构造带简单缩放矩阵的模型（1px = 0.1mm）。"""
    model = HomographyModel()
    model._matrix = np.array([[0.1, 0, 0], [0, 0.1, 0], [0, 0, 1]], dtype=np.float64)
    model._reproj_error = 0.5
    return model


def _publish_model(
    base_dir,
    waypoint: str = "obs",
    layer: str = DEFAULT_LAYER,
    anchor_z: float = 0.1,
    *,
    purpose: str | None = None,
):
    catalog = HomographyCatalog(base_dir)
    return catalog.publish(
        LayerDraft(
            ref=LayerRef(LayerScope(waypoint, purpose), layer),
            model=_make_model(),
            anchor_z=anchor_z,
            calibration_pose=RobotPose(z=0.15),
        )
    )


class TestBackendLayerResolution:
    """backend 只消费 Catalog 聚合快照；错误通过公开检测 interface 观察。"""

    @staticmethod
    def _publish(catalog, waypoint: str, layer: str, anchor_z: float, purpose: str | None = None):
        from embodied_agent.calibration.homography_catalog import LayerDraft, LayerRef, LayerScope

        model = HomographyModel()
        model._matrix = np.eye(3)
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope(waypoint, purpose), layer),
                model,
                anchor_z,
                calibration_pose=RobotPose(z=0.15),
            )
        )

    def test_purpose_layers_and_place_height_use_loaded_snapshot(self, tmp_path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog

        catalog = HomographyCatalog(tmp_path)
        self._publish(catalog, "target_area_obs", "floor", 0.20, "tray_floor")
        self._publish(catalog, "target_area_obs", "top", 0.24, "tray_block_top")
        backend = OpenCVDetectBackend.load_all(catalog, image_dir=str(tmp_path))

        assert backend.loaded_layer_count == 2
        assert backend.purpose_layer("target_area_obs", "tray_floor") == "floor"
        assert backend.purpose_layer("target_area_obs", "tray_block_top") == "top"
        assert backend.place_anchor_z("target_area_obs") == 0.24

    def test_place_height_never_falls_back_to_floor(self, tmp_path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog

        catalog = HomographyCatalog(tmp_path)
        self._publish(catalog, "target_area_obs", "floor", 0.20, "tray_floor")
        backend = OpenCVDetectBackend.load_all(catalog, image_dir=str(tmp_path))

        assert backend.purpose_layer("target_area_obs", "tray_floor") == "floor"
        assert backend.place_anchor_z("target_area_obs") is None

    @pytest.mark.asyncio
    async def test_uncalibrated_error_is_observable_through_detection(self, tmp_path):
        from embodied_agent.robot.pose import RobotPose

        backend = OpenCVDetectBackend(HomographyCatalog(tmp_path))
        with pytest.raises(CalibrationNotReadyError) as exc_info:
            await backend.detect("RED", "obs", RobotPose(), layer=None)
        assert exc_info.value.reason == "uncalibrated"

    @pytest.mark.asyncio
    async def test_explicit_missing_layer_error_is_observable_through_detection(self, tmp_path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog
        from embodied_agent.robot.pose import RobotPose

        catalog = HomographyCatalog(tmp_path)
        self._publish(catalog, "obs", "default", 0.20)
        backend = OpenCVDetectBackend.load_all(catalog, image_dir=str(tmp_path))
        with pytest.raises(CalibrationNotReadyError) as exc_info:
            await backend.detect("RED", "obs", RobotPose(), layer="ghost")
        assert exc_info.value.reason == "layer_not_found"

    @pytest.mark.asyncio
    async def test_purpose_waypoint_without_scope_remains_uncalibrated_error(self, tmp_path):
        """调试调用漏传用途时仍走既有未标定错误，不泄漏目录内部校验异常。"""
        from embodied_agent.robot.pose import RobotPose

        catalog = HomographyCatalog(tmp_path)
        self._publish(catalog, "target_area_obs", "floor", 0.20, purpose="tray_floor")
        backend = OpenCVDetectBackend.load_all(catalog, image_dir=str(tmp_path))

        with pytest.raises(CalibrationNotReadyError) as exc_info:
            await backend.detect("RED", "target_area_obs", RobotPose())

        assert exc_info.value.reason == "uncalibrated"

    def test_reload_picks_up_published_layer(self, tmp_path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog

        catalog = HomographyCatalog(tmp_path)
        self._publish(catalog, "obs", "default", 0.20)
        backend = OpenCVDetectBackend.load_all(catalog, image_dir=str(tmp_path))
        self._publish(catalog, "obs", "fine", 0.20)

        backend.reload("obs")

        assert backend.loaded_layer_count == 2

    def test_remove_drops_observation_snapshot(self, tmp_path):
        from embodied_agent.calibration.homography_catalog import HomographyCatalog

        catalog = HomographyCatalog(tmp_path)
        self._publish(catalog, "obs", "default", 0.20)
        backend = OpenCVDetectBackend.load_all(catalog, image_dir=str(tmp_path))

        backend.remove("obs")

        assert backend.loaded_layer_count == 0


# ─── 路由接缝 ───


@pytest.fixture
def calib_client(tmp_path):
    """带标定路由的 TestClient（mock gui/ctx/robot；含红色块图像供 sweep 检测）。"""
    from types import SimpleNamespace

    from embodied_agent.calibration.homography_catalog import CatalogChange, ChangeKind
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
    from embodied_agent.motion.configuration import MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.pose import RobotPose

    cfg = AppConfig(_env_file=None)
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    box = cv2.boxPoints(((320, 240), (60, 60), 0)).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    img_path = str(img_dir / "00_test.jpeg")
    cv2.imwrite(img_path, img)

    gui = MagicMock()
    pose = RobotPose(x=0.3, y=0.1, z=0.15)  # 真实值对象：sweep 网格 move_to 的 dataclasses.replace 依赖它
    gui.waypoints.get = MagicMock(return_value=pose)
    ctx = MagicMock()
    ctx.vision.capture_task_card = AsyncMock(return_value=img_path)
    gui.get_context = MagicMock(return_value=ctx)

    robot = MagicMock()
    robot.goto_waypoint = AsyncMock(return_value=True)
    # anchor 预备位：z 低于观察位 0.15（issue #190 anchor 校验要求明显降下，x/y 同观察位）
    robot.get_pose = AsyncMock(return_value=RobotPose(x=0.3, y=0.1, z=0.09))
    robot.move_to = AsyncMock()

    # 与生产 cli 组合根同构接线（issue #401）：路由层不挂变更回调，「写入即通知」
    # 由目录订阅者列表承担——vision 热更新 + placement_correction/compensation 刷新。
    mocks = SimpleNamespace(placement_correction=MagicMock(), placement_compensation=MagicMock())
    catalog = HomographyCatalog(tmp_path / "calib")

    def _reload_vision(change: CatalogChange) -> None:
        if change.kind is ChangeKind.REMOVE:
            ctx.vision.remove_calibration(change.waypoint)
        else:
            ctx.vision.reload_calibration(change.waypoint)

    catalog.add_subscriber(_reload_vision)
    catalog.add_subscriber(lambda _change: mocks.placement_correction.refresh_current_correction())
    catalog.add_subscriber(lambda _change: mocks.placement_compensation.refresh_state())

    router = create_router(
        gui,
        cfg,
        calibration=None,
        catalog=catalog,
        robot=robot,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot,
        ),
        image_dir=str(img_dir),
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), ctx, robot, tmp_path / "calib", mocks


class TestSessionRoutes:
    """会话：GET 恢复视图、409 + force、anchor/sweep 状态机。"""

    def test_session_inactive_when_empty(self, calib_client):
        client, *_ = calib_client
        assert client.get("/api/calibration/homography/session").json() == {"active": False}

    def test_session_view_after_start(self, calib_client):
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs", "layer_name": "粗层"})
        view = client.get("/api/calibration/homography/session").json()
        assert view["active"] is True
        assert view["phase"] == "anchor"
        assert view["waypoint"] == "obs"
        assert view["layer_name"] == "粗层"
        assert view["color"] == "RED"
        assert view["grid_step_mm"] == 40.0
        assert view["anchor"] is None
        assert len(view["records"]) == 9
        assert all(r["status"] == "pending" for r in view["records"])

    def test_start_does_not_move_robot(self, calib_client):
        """start 不移动机器人——用户已用示教器预对准（anchor 预备位）。"""
        client, _, robot, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        robot.goto_waypoint.assert_not_awaited()
        robot.move_to.assert_not_awaited()

    def test_start_conflict_409_then_force(self, calib_client):
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})

        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        assert resp.status_code == 409
        assert resp.json()["detail"]["session"]["active"] is True

        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "force": True})
        assert resp.status_code == 200

    def test_anchor_records_pose_and_enters_sweep(self, calib_client):
        """anchor：GETPOSE 记 F（含 anchor_z），臂自动回观察位，阶段切到 sweep。"""
        client, _, robot, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})

        resp = client.post("/api/calibration/homography/anchor")

        assert resp.status_code == 200
        data = resp.json()
        assert data["phase"] == "sweep"
        assert data["anchor"] == {"x": 0.3, "y": 0.1, "z": 0.09}
        # 标定移动走 calibration 挡位（默认 SLOW，issue #138）
        robot.goto_waypoint.assert_awaited_once_with("obs", "SLOW")

    def test_anchor_twice_rejected(self, calib_client):
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        assert client.post("/api/calibration/homography/anchor").status_code == 200
        resp = client.post("/api/calibration/homography/anchor")
        assert resp.status_code == 400

    def test_sweep_before_anchor_rejected(self, calib_client):
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        resp = client.post("/api/calibration/homography/sweep")
        assert resp.status_code == 400

    def test_sweep_moves_to_grid_and_synthesizes_world(self, calib_client):
        """sweep 点 0：臂移到观察位+网格偏移(-40mm,-40mm)；world = F + (P_obs − Pᵢ) 合成。"""
        client, _, robot, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        client.post("/api/calibration/homography/anchor")

        resp = client.post("/api/calibration/homography/sweep")

        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "confirmed"
        # 网格点 0 = 观察位 (-40mm, -40mm)
        target = robot.move_to.call_args.args[0]
        assert target.x == pytest.approx(0.3 - 0.04)
        assert target.y == pytest.approx(0.1 - 0.04)
        assert target.z == pytest.approx(0.15)  # 同 Z 纯平移
        # mock 臂实测位姿 = (0.3, 0.1) → world = F + obs − Pᵢ = (0.3, 0.1) = (300, 100)mm
        assert data["world_xy"][0] == pytest.approx(300.0)
        assert data["world_xy"][1] == pytest.approx(100.0)
        assert data["pixel_xy"] is not None
        assert data["image_filename"] == "00_test.jpeg"

    def test_sweep_advances_to_review_after_nine(self, calib_client):
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        client.post("/api/calibration/homography/anchor")
        for _ in range(9):
            client.post("/api/calibration/homography/sweep")
        view = client.get("/api/calibration/homography/session").json()
        assert view["phase"] == "review"
        # 扫完后缺省调用被拒，须指定 index 重扫
        assert client.post("/api/calibration/homography/sweep").status_code == 400
        resp = client.post("/api/calibration/homography/sweep", json={"index": 4})
        assert resp.status_code == 200
        assert resp.json()["index"] == 4

    def test_exclude_requires_review_phase(self, calib_client):
        """剔除仅复核阶段可用：sweep 阶段调用返回 400。"""
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        client.post("/api/calibration/homography/anchor")
        client.post("/api/calibration/homography/sweep")
        assert client.post("/api/calibration/homography/exclude", json={"index": 0}).status_code == 400

    def test_exclude_marks_confirmed_point_skipped(self, calib_client):
        client, *_ = calib_client
        client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        client.post("/api/calibration/homography/anchor")
        for _ in range(9):
            client.post("/api/calibration/homography/sweep")

        resp = client.post("/api/calibration/homography/exclude", json={"index": 0})

        assert resp.status_code == 200
        view = client.get("/api/calibration/homography/session").json()
        assert view["records"][0]["status"] == "skipped"
        assert view["records"][0]["excluded"] is True
        assert view["records"][0]["fail_reason"] == "人工剔除（误识别）"
        # 已 skipped 的点再剔除报 400
        assert client.post("/api/calibration/homography/exclude", json={"index": 0}).status_code == 400
        # 重扫复位 excluded 标记
        assert client.post("/api/calibration/homography/sweep", json={"index": 0}).status_code == 200
        view = client.get("/api/calibration/homography/session").json()
        assert view["records"][0]["status"] == "confirmed"
        assert view["records"][0]["excluded"] is False


class TestLayerRoutes:
    """层 CRUD + 首层自动默认 + 误差警示上报。

    （finish 走 collect 的全链路热更新由 test_calibration_api.py 的 full flow 覆盖。）
    """

    def test_layers_empty(self, calib_client):
        client, *_ = calib_client
        resp = client.get("/api/calibration/homography/layers", params={"waypoint": "obs"})
        assert resp.status_code == 200
        # 分组响应（issue #159）：无用途观察位单个平铺组
        assert resp.json() == {
            "waypoint": "obs",
            "groups": [{"purpose": None, "purpose_label": None, "default_layer": None, "layers": []}],
        }

    def test_layers_list_and_default_flag(self, calib_client):
        client, _, _, calib_dir, *_ = calib_client
        _publish_model(calib_dir, "obs", "coarse", 0.45)
        _publish_model(calib_dir, "obs", "fine", 0.30)
        HomographyCatalog(calib_dir).choose_default(LayerRef(LayerScope("obs"), "fine"))

        data = client.get("/api/calibration/homography/layers", params={"waypoint": "obs"}).json()
        group = data["groups"][0]
        assert group["default_layer"] == "fine"
        by_name = {layer_info["layer"]: layer_info for layer_info in group["layers"]}
        assert by_name["fine"]["is_default"] is True
        assert by_name["coarse"]["is_default"] is False
        assert by_name["coarse"]["anchor_z"] == 0.45

    def test_layers_grouped_by_purpose_folder(self, calib_client):
        """有用途观察位（issue #159）：按用途文件夹分组返回，平铺旧文件不出现。"""
        client, _, _, calib_dir, *_ = calib_client
        flat_dir = calib_dir / "target_area_obs"
        flat_dir.mkdir(parents=True)
        (flat_dir / "legacy.json").write_text(
            json.dumps(
                {
                    "waypoint": "target_area_obs",
                    "layer": "legacy",
                    "purpose": None,
                    "anchor_z": 0.234,
                    "matrix": _make_model().matrix.tolist(),
                }
            ),
            encoding="utf-8",
        )
        for purpose, layer, z in (("tray_floor", "f1", 0.20), ("tray_block_top", "t1", 0.24)):
            _publish_model(calib_dir, "target_area_obs", layer, z, purpose=purpose)

        data = client.get("/api/calibration/homography/layers", params={"waypoint": "target_area_obs"}).json()
        assert [g["purpose"] for g in data["groups"]] == ["tray_floor", "tray_block_top"]
        assert data["groups"][0]["purpose_label"].startswith("托盘底板层")
        assert data["groups"][1]["purpose_label"].startswith("槽内物块层")
        assert [li["layer"] for li in data["groups"][0]["layers"]] == ["f1"]
        assert [li["layer"] for li in data["groups"][1]["layers"]] == ["t1"]
        # 每文件夹默认层独立标记（单层即默认）
        assert data["groups"][0]["default_layer"] == "f1"
        assert data["groups"][1]["default_layer"] == "t1"

    def test_set_default_layer_with_purpose_scope(self, calib_client):
        client, ctx, _, calib_dir, *_ = calib_client
        for layer in ("a", "b"):
            _publish_model(calib_dir, "target_area_obs", layer, 0.2, purpose="tray_floor")

        resp = client.post(
            "/api/calibration/homography/layers/default",
            json={"waypoint": "target_area_obs", "layer": "b", "purpose": "tray_floor"},
        )

        assert resp.status_code == 200
        assert HomographyCatalog(calib_dir).inspect("target_area_obs").scope("tray_floor").default.ref.name == "b"
        ctx.vision.reload_calibration.assert_called_with("target_area_obs")

    def test_delete_layer_with_purpose_scope(self, calib_client):
        client, ctx, _, calib_dir, *_ = calib_client
        _publish_model(calib_dir, "target_area_obs", "a", 0.2, purpose="tray_floor")

        resp = client.delete("/api/calibration/homography/layers/target_area_obs/a?purpose=tray_floor")

        assert resp.status_code == 200
        assert not (calib_dir / "target_area_obs" / "tray_floor" / "a.json").exists()
        ctx.vision.reload_calibration.assert_called_with("target_area_obs")

    def test_set_default_layer_reloads_backend(self, calib_client):
        client, ctx, _, calib_dir, *_ = calib_client
        _publish_model(calib_dir, "obs", "a")
        _publish_model(calib_dir, "obs", "b")

        resp = client.post("/api/calibration/homography/layers/default", json={"waypoint": "obs", "layer": "b"})

        assert resp.status_code == 200
        assert HomographyCatalog(calib_dir).inspect("obs").scope().default.ref.name == "b"
        ctx.vision.reload_calibration.assert_called_with("obs")

    def test_delete_layer_reloads_backend(self, calib_client):
        client, ctx, _, calib_dir, *_ = calib_client
        _publish_model(calib_dir, "obs", "a")

        resp = client.delete("/api/calibration/homography/layers/obs/a")

        assert resp.status_code == 200
        assert not (calib_dir / "obs" / "a.json").exists()
        ctx.vision.reload_calibration.assert_called_with("obs")

    def test_delete_missing_layer_404(self, calib_client):
        client, *_ = calib_client
        assert client.delete("/api/calibration/homography/layers/obs/ghost").status_code == 404

    def test_layer_changes_refresh_placement_compensation(self, calib_client):
        """漏刷修复（issue #401）：标定层变更经目录订阅同时刷新 correction 与 compensation。

        此前 homography 变更只刷 placement_correction，compensation 侧靠指纹门控静默失效；
        本用例锁定 ADR 0013 指纹失效链的补偿刷新一环。
        """
        client, _, _, calib_dir, mocks = calib_client
        _publish_model(calib_dir, "obs", "a")
        _publish_model(calib_dir, "obs", "b")

        resp = client.post("/api/calibration/homography/layers/default", json={"waypoint": "obs", "layer": "b"})
        assert resp.status_code == 200
        mocks.placement_correction.refresh_current_correction.assert_called()
        mocks.placement_compensation.refresh_state.assert_called()

        mocks.placement_correction.refresh_current_correction.reset_mock()
        mocks.placement_compensation.refresh_state.reset_mock()

        resp = client.delete("/api/calibration/homography/layers/obs/a")
        assert resp.status_code == 200
        mocks.placement_correction.refresh_current_correction.assert_called()
        mocks.placement_compensation.refresh_state.assert_called()

    def test_status_reports_layer_overview(self, calib_client):
        client, _, _, calib_dir, *_ = calib_client
        model = _make_model()
        model._reproj_error = 5.0  # 超警示阈值
        HomographyCatalog(calib_dir).publish(
            LayerDraft(
                LayerRef(LayerScope("source_area_obs"), "default"),
                model,
                0.1,
                calibration_pose=RobotPose(z=0.15),
            )
        )

        data = client.get("/api/calibration/homography/status").json()
        zone = data["source_area_obs"]
        assert zone["calibrated"] is False  # 告警层可保存，但不自动晋升默认层
        assert zone["layer_count"] == 1
        assert zone["error_excessive"] is True  # 但 UI 应标红
        assert data["scene_obs"]["calibrated"] is False  # 4 区全部出现在状态里

    def test_status_reports_purpose_scopes(self, calib_client):
        """有用途观察位（issue #159）：按用途文件夹分别汇报；全部用途有层才算 calibrated。"""
        client, _, _, calib_dir, *_ = calib_client
        _publish_model(calib_dir, "target_area_obs", "t1", 0.24, purpose="tray_block_top")

        data = client.get("/api/calibration/homography/status").json()
        zone = data["target_area_obs"]
        assert zone["calibrated"] is False  # tray_floor 未标 → 整体未就绪
        assert zone["purposes"]["tray_block_top"]["calibrated"] is True
        assert zone["purposes"]["tray_block_top"]["default_layer"] == "t1"
        assert zone["purposes"]["tray_floor"]["calibrated"] is False
