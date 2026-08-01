"""批次②：多层标定（层存取/迁移/默认层/热更新/错误三分/会话恢复/409/Z 微调）。"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.vision.opencv.backend import CalibrationNotReadyError, OpenCVDetectBackend
from embodied_agent.vision.opencv.homography import DEFAULT_LAYER, HomographyModel

cv2 = pytest.importorskip("cv2")


def _make_model(waypoint: str = "obs", layer: str = DEFAULT_LAYER, anchor_z: float = 0.1) -> HomographyModel:
    """构造带简单缩放矩阵的模型（1px = 0.1mm）。"""
    model = HomographyModel(waypoint=waypoint, layer=layer, anchor_z=anchor_z)
    model._matrix = np.array([[0.1, 0, 0], [0, 0.1, 0], [0, 0, 1]], dtype=np.float64)
    model._reproj_error = 0.5
    return model


class TestLayerStorage:
    """目录制多层存取 + 旧格式迁移。"""

    def test_save_and_list_multiple_layers(self, tmp_path):
        _make_model(layer="high", anchor_z=0.45).save(tmp_path)
        _make_model(layer="low", anchor_z=0.30).save(tmp_path)

        models = HomographyModel.list_layers("obs", tmp_path)
        assert [m.layer for m in models] == ["high", "low"]  # 按层名排序
        assert models[0].anchor_z == 0.45
        assert models[1].is_calibrated

    def test_legacy_file_migrated_to_default_layer(self, tmp_path):
        """旧格式 {waypoint}.json → {waypoint}/default.json（幂等）。

        旧 json 的 height 键（anchor_z 更名前，issue #125）加载时回退兼容。
        """
        legacy = tmp_path / "obs.json"
        legacy.write_text(json.dumps({"waypoint": "obs", "height": 0.2, "matrix": np.eye(3).tolist()}))

        migrated = HomographyModel.migrate_legacy(tmp_path)

        assert migrated == ["obs"]
        assert not legacy.exists()
        assert (tmp_path / "obs" / f"{DEFAULT_LAYER}.json").exists()
        # 迁移后可正常加载
        model = HomographyModel(waypoint="obs", layer=DEFAULT_LAYER)
        assert model.load(tmp_path)
        assert model.anchor_z == 0.2

    def test_default_layer_marker_and_fallback(self, tmp_path):
        _make_model(layer="a").save(tmp_path)
        _make_model(layer="b").save(tmp_path)
        # 无标记时取层名排序第一个
        assert HomographyModel.default_layer_name("obs", tmp_path) == "a"
        HomographyModel.set_default_layer("obs", "b", tmp_path)
        assert HomographyModel.default_layer_name("obs", tmp_path) == "b"

    def test_delete_default_layer_repoints_to_remaining(self, tmp_path):
        _make_model(layer="a").save(tmp_path)
        _make_model(layer="b").save(tmp_path)
        HomographyModel.set_default_layer("obs", "a", tmp_path)

        assert HomographyModel.delete_layer("obs", "a", tmp_path)
        assert HomographyModel.default_layer_name("obs", tmp_path) == "b"
        assert not (tmp_path / "obs" / "a.json").exists()

    def test_set_default_missing_layer_raises(self, tmp_path):
        with pytest.raises(LookupError):
            HomographyModel.set_default_layer("obs", "ghost", tmp_path)

    def test_calibrate_stamps_calibrated_at(self, tmp_path):
        """calibrate 成功即打 ISO 时间戳，save 落盘、load 往返保留（issue #130）。"""
        model = HomographyModel(waypoint="obs")
        pairs = [
            ((0.0, 0.0), (0.0, 0.0)),
            ((100.0, 0.0), (10.0, 0.0)),
            ((0.0, 100.0), (0.0, 10.0)),
            ((100.0, 100.0), (10.0, 10.0)),
            ((50.0, 50.0), (5.0, 5.0)),
        ]
        model.calibrate(pairs)

        assert model.calibrated_at  # 非空 ISO 字符串
        model.save(tmp_path)
        data = json.loads((tmp_path / "obs" / f"{DEFAULT_LAYER}.json").read_text(encoding="utf-8"))
        assert data["calibrated_at"] == model.calibrated_at

        loaded = HomographyModel(waypoint="obs")
        assert loaded.load(tmp_path)
        assert loaded.calibrated_at == model.calibrated_at


class TestPurposeFolders:
    """用途文件夹隔离（issue #159）：用途 = 子文件夹，取该文件夹默认层，零跨用途回退。"""

    def test_purpose_layer_saved_into_subfolder(self, tmp_path):
        """带 purpose 的模型写入 {waypoint}/{purpose}/{layer}.json，并按作用域列举。"""
        _make_model(layer="a", anchor_z=0.20).save(tmp_path)  # 平铺（无用途作用域）
        floor = HomographyModel(waypoint="obs", layer="floor", anchor_z=0.20, purpose="tray_floor")
        floor._matrix = np.eye(3)
        floor.save(tmp_path)

        assert (tmp_path / "obs" / "tray_floor" / "floor.json").exists()
        models = HomographyModel.list_layers("obs", tmp_path, purpose="tray_floor")
        assert [m.layer for m in models] == ["floor"]
        assert models[0].purpose == "tray_floor"
        # 平铺作用域不受用途文件夹影响
        assert [m.layer for m in HomographyModel.list_layers("obs", tmp_path)] == ["a"]

    def test_purpose_layer_name_resolves_folder_default(self, tmp_path):
        floor = HomographyModel(waypoint="obs", layer="x", anchor_z=0.2, purpose="tray_floor")
        floor._matrix = np.eye(3)
        floor.save(tmp_path)

        assert HomographyModel.purpose_layer_name("obs", "tray_floor", tmp_path) == "x"
        # 文件夹为空的用途/未知用途/无文件夹的观察位 → None（调用方显式报错，零回退）
        assert HomographyModel.purpose_layer_name("obs", "tray_block_top", tmp_path) is None
        assert HomographyModel.purpose_layer_name("obs", "nonsense", tmp_path) is None
        assert HomographyModel.purpose_layer_name("ghost_wp", "tray_floor", tmp_path) is None

    def test_purpose_default_marker_per_folder(self, tmp_path):
        """默认层标记按用途文件夹分别记录（purpose_defaults），互不干扰。"""
        for purpose in ("tray_floor", "tray_block_top"):
            for layer in ("a", "b"):
                m = HomographyModel(waypoint="obs", layer=layer, anchor_z=0.2, purpose=purpose)
                m._matrix = np.eye(3)
                m.save(tmp_path)

        HomographyModel.set_default_layer("obs", "b", tmp_path, purpose="tray_floor")

        assert HomographyModel.purpose_layer_name("obs", "tray_floor", tmp_path) == "b"
        # 另一用途文件夹不受影响（无标记取层名排序第一个）
        assert HomographyModel.purpose_layer_name("obs", "tray_block_top", tmp_path) == "a"

    def test_flat_files_ignored_for_purpose_waypoint(self, tmp_path):
        """有用途观察位的平铺旧文件一律无视：不列举、无默认层、不参与用途解析。"""
        _make_model(waypoint="target_area_obs", layer="01", anchor_z=0.234).save(tmp_path)
        m = HomographyModel(waypoint="target_area_obs", layer="02", anchor_z=0.20, purpose="tray_floor")
        m._matrix = np.eye(3)
        m.save(tmp_path)

        assert HomographyModel.list_layers("target_area_obs", tmp_path) == []
        assert HomographyModel.default_layer_name("target_area_obs", tmp_path) is None
        assert HomographyModel.purpose_layer_name("target_area_obs", "tray_floor", tmp_path) == "02"
        assert HomographyModel.purpose_layer_name("target_area_obs", "tray_block_top", tmp_path) is None

    def test_delete_layer_scoped_and_removes_empty_folder(self, tmp_path):
        """删层按作用域定位；默认标记重指；用途文件夹删空时目录一并移除。"""
        for layer in ("a", "b"):
            m = HomographyModel(waypoint="obs", layer=layer, anchor_z=0.2, purpose="tray_floor")
            m._matrix = np.eye(3)
            m.save(tmp_path)
        HomographyModel.set_default_layer("obs", "a", tmp_path, purpose="tray_floor")

        assert HomographyModel.delete_layer("obs", "a", tmp_path, purpose="tray_floor")
        assert HomographyModel.purpose_layer_name("obs", "tray_floor", tmp_path) == "b"
        assert not (tmp_path / "obs" / "tray_floor" / "a.json").exists()
        assert (tmp_path / "obs" / "tray_floor").is_dir()  # 还有 b，文件夹保留

        assert HomographyModel.delete_layer("obs", "b", tmp_path, purpose="tray_floor")
        assert not (tmp_path / "obs" / "tray_floor").exists()  # 删空即移除
        # 作用域隔离：平铺的同名层不受影响
        _make_model(layer="a").save(tmp_path)
        assert HomographyModel.delete_layer("obs", "ghost", tmp_path, purpose="tray_floor") is False


class TestBackendLayerResolution:
    """backend 多层解析 + reload/remove 热更新 + 错误三分。"""

    def test_resolve_default_layer(self):
        model = _make_model()
        backend = OpenCVDetectBackend(models={"obs@default": model}, defaults={"obs": "default"})
        assert backend._resolve_model("obs", None) is model

    def test_resolve_explicit_layer(self):
        m_default, m_fine = _make_model(layer="default"), _make_model(layer="fine")
        backend = OpenCVDetectBackend(
            models={"obs@default": m_default, "obs@fine": m_fine}, defaults={"obs": "default"}
        )
        assert backend._resolve_model("obs", "fine") is m_fine

    def test_uncalibrated_when_no_layers(self):
        backend = OpenCVDetectBackend()
        with pytest.raises(CalibrationNotReadyError) as exc_info:
            backend._resolve_model("obs", None)
        assert exc_info.value.reason == "uncalibrated"

    def test_layer_not_found_when_explicit_missing(self):
        backend = OpenCVDetectBackend(models={"obs@default": _make_model()}, defaults={"obs": "default"})
        with pytest.raises(CalibrationNotReadyError) as exc_info:
            backend._resolve_model("obs", "ghost")
        assert exc_info.value.reason == "layer_not_found"

    def test_purpose_layer_resolution(self, tmp_path):
        """用途层解析（issue #159）：文件夹默认层且已加载才生效；place_anchor_z 取槽内物块层。"""
        floor = HomographyModel(waypoint="obs", layer="floor", anchor_z=0.20, purpose="tray_floor")
        floor._matrix = np.eye(3)
        floor.save(tmp_path)
        top = HomographyModel(waypoint="obs", layer="top", anchor_z=0.24, purpose="tray_block_top")
        top._matrix = np.eye(3)
        top.save(tmp_path)
        backend = OpenCVDetectBackend(
            models={"obs@tray_floor:floor": floor, "obs@tray_block_top:top": top},
            defaults={"obs#tray_floor": "floor", "obs#tray_block_top": "top"},
            base_dir=tmp_path,
        )
        assert backend.purpose_layer("obs", "tray_floor") == "floor"
        assert backend.purpose_layer("obs", "tray_block_top") == "top"
        assert backend.place_anchor_z("obs") == 0.24

    def test_purpose_folder_empty_returns_none(self, tmp_path):
        """用途文件夹为空：purpose_layer 与 place_anchor_z 都返回 None（业务层报错，零跨用途回退）。"""
        backend = OpenCVDetectBackend(
            models={"obs@default": _make_model(anchor_z=0.23)}, defaults={"obs": "default"}, base_dir=tmp_path
        )
        assert backend.purpose_layer("obs", "tray_floor") is None
        assert backend.place_anchor_z("obs") is None

    def test_place_anchor_z_none_when_no_layers(self, tmp_path):
        """无任何已加载层：place_anchor_z 返回 None（业务层报错）。"""
        backend = OpenCVDetectBackend(base_dir=tmp_path)
        assert backend.place_anchor_z("obs") is None

    def test_purpose_folder_has_layer_but_not_loaded(self, tmp_path):
        """文件夹有层但后端未加载 → 不生效（标定写盘后需 reload 热更新）。"""
        floor = HomographyModel(waypoint="obs", layer="floor", anchor_z=0.20, purpose="tray_floor")
        floor._matrix = np.eye(3)
        floor.save(tmp_path)
        backend = OpenCVDetectBackend(
            models={"obs@default": _make_model()}, defaults={"obs": "default"}, base_dir=tmp_path
        )
        assert backend.purpose_layer("obs", "tray_floor") is None

    def test_place_anchor_z_no_fallback_when_only_floor_calibrated(self, tmp_path):
        """混合态（只标了底板层）：place_anchor_z 返回 None——不回退默认层/检测层（issue #159 零回退）。

        沿用默认层或底板层的 anchor_z 都会让 place 的 press 点用错高度
        （#125 撞机同类风险），缺层必须显式失败。
        """
        floor = HomographyModel(waypoint="obs", layer="floor", anchor_z=0.20, purpose="tray_floor")
        floor._matrix = np.eye(3)
        floor.save(tmp_path)
        backend = OpenCVDetectBackend(
            models={"obs@default": _make_model(anchor_z=0.23), "obs@tray_floor:floor": floor},
            defaults={"obs": "default", "obs#tray_floor": "floor"},
            base_dir=tmp_path,
        )
        assert backend.purpose_layer("obs", "tray_floor") == "floor"
        assert backend.place_anchor_z("obs") is None

    def test_resolve_model_with_purpose_scope(self, tmp_path):
        """_resolve_model 按（观察位, 用途, 层）解析；作用域缺层时报错带 purpose。"""
        floor = _make_model(layer="floor", anchor_z=0.20)
        backend = OpenCVDetectBackend(
            models={"obs@tray_floor:floor": floor}, defaults={"obs#tray_floor": "floor"}, base_dir=tmp_path
        )
        assert backend._resolve_model("obs", None, "tray_floor") is floor
        with pytest.raises(CalibrationNotReadyError) as exc_info:
            backend._resolve_model("obs", None, "tray_block_top")
        assert exc_info.value.reason == "uncalibrated"
        assert exc_info.value.purpose == "tray_block_top"

    def test_load_all_scans_directory(self, tmp_path):
        _make_model("obs_a", "default").save(tmp_path)
        _make_model("obs_a", "fine").save(tmp_path)
        _make_model("obs_b", "default").save(tmp_path)

        backend = OpenCVDetectBackend.load_all(base_dir=tmp_path, image_dir=str(tmp_path))

        assert backend.loaded_layer_count == 3
        assert backend._resolve_model("obs_a", "fine").layer == "fine"
        assert backend._resolve_model("obs_b", None).layer == "default"

    def test_reload_picks_up_new_layer(self, tmp_path):
        _make_model("obs", "default").save(tmp_path)
        backend = OpenCVDetectBackend.load_all(base_dir=tmp_path, image_dir=str(tmp_path))
        assert backend.loaded_layer_count == 1

        _make_model("obs", "fine").save(tmp_path)
        backend.reload("obs")

        assert backend.loaded_layer_count == 2
        assert backend._resolve_model("obs", "fine").layer == "fine"

    def test_remove_drops_all_layers(self, tmp_path):
        _make_model("obs", "default").save(tmp_path)
        backend = OpenCVDetectBackend.load_all(base_dir=tmp_path, image_dir=str(tmp_path))
        backend.remove("obs")
        assert backend.loaded_layer_count == 0
        with pytest.raises(CalibrationNotReadyError):
            backend._resolve_model("obs", None)


# ─── 路由接缝 ───


@pytest.fixture
def calib_client(tmp_path):
    """带标定路由的 TestClient（mock gui/ctx/robot；含红色块图像供 sweep 检测）。"""
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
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

    router = create_router(
        gui, cfg, calibration=None, homography_dir=str(tmp_path / "calib"), robot=robot, image_dir=str(img_dir)
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), ctx, robot, tmp_path / "calib"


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
        client, _, robot, _ = calib_client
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
        client, _, robot, _ = calib_client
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
        client, _, robot, _ = calib_client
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
        client, _, _, calib_dir = calib_client
        _make_model("obs", "coarse", 0.45).save(calib_dir)
        _make_model("obs", "fine", 0.30).save(calib_dir)
        HomographyModel.set_default_layer("obs", "fine", calib_dir)

        data = client.get("/api/calibration/homography/layers", params={"waypoint": "obs"}).json()
        group = data["groups"][0]
        assert group["default_layer"] == "fine"
        by_name = {layer_info["layer"]: layer_info for layer_info in group["layers"]}
        assert by_name["fine"]["is_default"] is True
        assert by_name["coarse"]["is_default"] is False
        assert by_name["coarse"]["anchor_z"] == 0.45

    def test_layers_grouped_by_purpose_folder(self, calib_client):
        """有用途观察位（issue #159）：按用途文件夹分组返回，平铺旧文件不出现。"""
        client, _, _, calib_dir = calib_client
        _make_model("target_area_obs", "legacy", 0.234).save(calib_dir)  # 平铺旧文件：应被无视
        for purpose, layer, z in (("tray_floor", "f1", 0.20), ("tray_block_top", "t1", 0.24)):
            m = HomographyModel(waypoint="target_area_obs", layer=layer, anchor_z=z, purpose=purpose)
            m._matrix = np.eye(3)
            m.save(calib_dir)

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
        client, ctx, _, calib_dir = calib_client
        for layer in ("a", "b"):
            m = HomographyModel(waypoint="target_area_obs", layer=layer, anchor_z=0.2, purpose="tray_floor")
            m._matrix = np.eye(3)
            m.save(calib_dir)

        resp = client.post(
            "/api/calibration/homography/layers/default",
            json={"waypoint": "target_area_obs", "layer": "b", "purpose": "tray_floor"},
        )

        assert resp.status_code == 200
        assert HomographyModel.purpose_layer_name("target_area_obs", "tray_floor", calib_dir) == "b"
        ctx.vision.reload_calibration.assert_called_with("target_area_obs")

    def test_delete_layer_with_purpose_scope(self, calib_client):
        client, ctx, _, calib_dir = calib_client
        m = HomographyModel(waypoint="target_area_obs", layer="a", anchor_z=0.2, purpose="tray_floor")
        m._matrix = np.eye(3)
        m.save(calib_dir)

        resp = client.delete("/api/calibration/homography/layers/target_area_obs/a?purpose=tray_floor")

        assert resp.status_code == 200
        assert not (calib_dir / "target_area_obs" / "tray_floor" / "a.json").exists()
        ctx.vision.reload_calibration.assert_called_with("target_area_obs")

    def test_set_default_layer_reloads_backend(self, calib_client):
        client, ctx, _, calib_dir = calib_client
        _make_model("obs", "a").save(calib_dir)
        _make_model("obs", "b").save(calib_dir)

        resp = client.post("/api/calibration/homography/layers/default", json={"waypoint": "obs", "layer": "b"})

        assert resp.status_code == 200
        assert HomographyModel.default_layer_name("obs", calib_dir) == "b"
        ctx.vision.reload_calibration.assert_called_with("obs")

    def test_delete_layer_reloads_backend(self, calib_client):
        client, ctx, _, calib_dir = calib_client
        _make_model("obs", "a").save(calib_dir)

        resp = client.delete("/api/calibration/homography/layers/obs/a")

        assert resp.status_code == 200
        assert not (calib_dir / "obs" / "a.json").exists()
        ctx.vision.reload_calibration.assert_called_with("obs")

    def test_delete_missing_layer_404(self, calib_client):
        client, *_ = calib_client
        assert client.delete("/api/calibration/homography/layers/obs/ghost").status_code == 404

    def test_status_reports_layer_overview(self, calib_client):
        client, _, _, calib_dir = calib_client
        model = _make_model("source_area_obs", "default")
        model._reproj_error = 5.0  # 超警示阈值
        model.save(calib_dir)

        data = client.get("/api/calibration/homography/status").json()
        zone = data["source_area_obs"]
        assert zone["calibrated"] is True  # 新语义：误差大也算已标定
        assert zone["layer_count"] == 1
        assert zone["error_excessive"] is True  # 但 UI 应标红
        assert data["scene_obs"]["calibrated"] is False  # 4 区全部出现在状态里

    def test_status_reports_purpose_scopes(self, calib_client):
        """有用途观察位（issue #159）：按用途文件夹分别汇报；全部用途有层才算 calibrated。"""
        client, _, _, calib_dir = calib_client
        m = HomographyModel(waypoint="target_area_obs", layer="t1", anchor_z=0.24, purpose="tray_block_top")
        m._matrix = np.eye(3)
        m.save(calib_dir)

        data = client.get("/api/calibration/homography/status").json()
        zone = data["target_area_obs"]
        assert zone["calibrated"] is False  # tray_floor 未标 → 整体未就绪
        assert zone["purposes"]["tray_block_top"]["calibrated"] is True
        assert zone["purposes"]["tray_block_top"]["default_layer"] == "t1"
        assert zone["purposes"]["tray_floor"]["calibrated"] is False
