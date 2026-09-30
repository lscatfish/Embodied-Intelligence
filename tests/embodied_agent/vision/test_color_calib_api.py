# SPDX-License-Identifier: Apache-2.0
"""颜色标定 REST API：拍照取候选 → 提交采样 → 查档案 → 删样本 完整链路（TestClient 进程内）。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from color_testkit import EN_BLUE, EN_GREEN, EN_PURPLE, EN_RED, ZH_RED  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS  # noqa: E402


@pytest.fixture
def color_app(tmp_path):
    """构建带颜色标定路由的测试应用：真实 backend + 真实档案存储（tmp_path），拍照 mock。"""
    from embodied_agent.camera.store import CameraModelStore
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
    from embodied_agent.vision.opencv.color_profile import ColorProfileStore
    from embodied_agent.vision.opencv.detection_service import DetectionService

    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"

    # 测试图：灰底 + 红块（中）+ 蓝块（右下）+ 青块（左下）+ 棕块（右上，#1812 新色）
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    cv2.rectangle(img, (290, 210), (350, 270), (0, 0, 220), -1)  # 红
    cv2.rectangle(img, (490, 360), (550, 420), (200, 90, 37), -1)  # 蓝（HSV≈112，2026-09-27 实机蓝窗内）
    cv2.rectangle(img, (60, 400), (120, 460), (255, 255, 0), -1)  # 青 BGR(255,255,0)→H90
    # 棕 48×48px（BGR(42,42,165)→H0/S190/V165）：色相与 RED 同族会同时命中 RED/BROWN
    # 阈值、被标为 RED 猜测——尺寸改小模拟 28mm 尺寸差，让面积断言可区分真红块与棕块
    cv2.rectangle(img, (140, 66), (188, 114), (42, 42, 165), -1)
    cv2.imwrite(str(img_dir / "00_test.jpeg"), img)

    gui = MagicMock()
    gui.waypoints.get = MagicMock(
        side_effect=lambda name: MagicMock(x=0.3, y=0.1, z=0.15) if name in {SOURCE_AREA_OBS, TARGET_AREA_OBS} else None
    )

    # vision fake 只保留 VisionService 真实公开接口：采样/删样本的热更新走
    # detection.color_profiles.reload（真实存储），不再经 vision。
    ctx = SimpleNamespace(
        vision=SimpleNamespace(
            capture_task_card=AsyncMock(return_value=str(img_dir / "00_test.jpeg")),
            color_calibration_available=MagicMock(return_value=True),
            # 成像基准（#1926 需求 A）：默认自动档、可标定，测试内改写
            imaging_basis_available=MagicMock(return_value=True),
            imaging_basis=MagicMock(return_value=None),
            calibrate_imaging_basis=AsyncMock(
                return_value={
                    "exposure_us": 8000.0,
                    "gain_db": 3.5,
                    "white_balance": {"Red": 1500, "Green": 1024, "Blue": 1800},
                    "captured_at": "2026-09-24T22:30:00",
                }
            ),
            clear_imaging_basis=AsyncMock(return_value=True),
        )
    )
    gui.get_context = MagicMock(return_value=ctx)
    detection = DetectionService(color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"))

    router = create_router(
        gui,
        cfg,
        calibration=None,
        camera_model_store=CameraModelStore(tmp_path / "camera_model.json"),
        image_dir=str(img_dir),
        detection=detection,
    )

    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router)
    app.state.ctx = ctx
    return TestClient(app), tmp_path


class TestColorCapture:
    def test_capture_returns_candidates(self, color_app):
        client, _ = color_app
        resp = client.post("/api/calibration/color/capture", json={"waypoint": SOURCE_AREA_OBS})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["image_filename"] == "00_test.jpeg"
        assert data["color_profile"] == "default"  # 未标定
        guessed = {c["guessed_color"] for c in data["candidates"]}
        assert EN_RED in guessed and EN_BLUE in guessed

    def test_capture_unknown_waypoint_rejected(self, color_app):
        client, _ = color_app
        resp = client.post("/api/calibration/color/capture", json={"waypoint": "nope"})
        assert resp.status_code == 400

    def test_capture_rejects_when_actual_backend_is_not_opencv(self, color_app):
        """配置已切换但尚未重启接线时，仍按实际 adapter 拒绝颜色标定。"""
        client, _ = color_app
        client.app.state.ctx.vision.color_calibration_available.return_value = False

        resp = client.post("/api/calibration/color/capture", json={"waypoint": SOURCE_AREA_OBS})

        assert resp.status_code == 400
        assert resp.json()["detail"] == "仅 OpenCV 视觉模式支持颜色标定"


class TestColorSampleFlow:
    def test_full_flow(self, color_app):
        client, _ = color_app

        # 1. 拍照取候选
        resp = client.post("/api/calibration/color/capture", json={"waypoint": SOURCE_AREA_OBS})
        candidates = resp.json()["candidates"]
        # 棕块与 RED 同族会被六色先入标为 RED 猜测（fixture 内两个 RED 候选），
        # 按中心坐标定位画面中央的真红块（#1812 评审修复，防静默采错棕块）
        red = next(
            c
            for c in candidates
            if c["guessed_color"] == EN_RED and abs(c["center_u"] - 320) < 60 and abs(c["center_v"] - 240) < 60
        )

        # 2. 用候选框提交采样（中文色名也要支持）
        resp = client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": ZH_RED,
                "image_filename": "00_test.jpeg",
                "corners_px": red["corners_px"],
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["count"] == 1
        assert data["sample"]["area"] == pytest.approx(3600, rel=0.15)
        # 评审加固：样本中位 HSV 属红色系（H≈0），排除把棕块像素静默存成 RED 档案。
        # 跨零红（H 0 与 179 是同一色、在 OpenCV 色环上相邻）环形中位可落在任一端，
        # 故按环形距离断言——JPEG 往返会让落在两端的像素占比翻转
        h = data["sample"]["median_hsv"][0]
        assert min(h, 180 - h) < 12

        # 3. 查档案：RED 1 个样本，其余 0
        resp = client.get(f"/api/calibration/color/profile/{SOURCE_AREA_OBS}")
        assert resp.status_code == 200
        profile = resp.json()
        assert profile["color_profile"] == "calibrated"
        assert profile["colors"][EN_RED]["count"] == 1
        assert profile["colors"][EN_BLUE]["count"] == 0

        # 4. 再拍照：该观察位已有档案 → calibrated，且红色仍检出
        resp = client.post("/api/calibration/color/capture", json={"waypoint": SOURCE_AREA_OBS})
        assert resp.json()["color_profile"] == "calibrated"

        # 5. 手动矩形采样蓝色（拖框兜底路径）
        resp = client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": EN_BLUE,
                "image_filename": "00_test.jpeg",
                "rect": [486, 356, 68, 68],
            },
        )
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

        # 6. 删样本：删错索引 404，删对后回到 0
        resp = client.request(
            "DELETE", "/api/calibration/color/sample", json={"waypoint": SOURCE_AREA_OBS, "color": EN_BLUE, "index": 5}
        )
        assert resp.status_code == 404
        resp = client.request(
            "DELETE", "/api/calibration/color/sample", json={"waypoint": SOURCE_AREA_OBS, "color": EN_BLUE, "index": 0}
        )
        assert resp.status_code == 200
        resp = client.get(f"/api/calibration/color/profile/{SOURCE_AREA_OBS}")
        assert resp.json()["colors"][EN_BLUE]["count"] == 0

    def test_sample_rejects_bad_input(self, color_app):
        client, _ = color_app
        base = {"waypoint": SOURCE_AREA_OBS, "image_filename": "00_test.jpeg"}
        # 非法颜色（#1812：PINK 已是合法九色，未知色用 BLACK）
        resp = client.post("/api/calibration/color/sample", json={**base, "color": "BLACK", "corners_px": [[1, 2]] * 4})
        assert resp.status_code == 400
        # corners 与 rect 都不给
        resp = client.post("/api/calibration/color/sample", json={**base, "color": EN_RED})
        assert resp.status_code == 400
        # 图像文件名防穿越
        resp = client.post(
            "/api/calibration/color/sample",
            json={**base, "color": EN_RED, "image_filename": "../../etc/passwd", "corners_px": [[1, 2]] * 4},
        )
        assert resp.status_code in (400, 404)

    def test_sample_low_saturation_warns_but_saves(self, color_app):
        """低饱和采样不再被拒绝（issue #141）：照常入库，响应带 warning 提示疑似框错。"""
        client, _ = color_app
        resp = client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": EN_GREEN,
                "image_filename": "00_test.jpeg",
                "rect": [40, 40, 80, 80],  # 纯灰背景区
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert "饱和度" in body["warning"]
        resp = client.get(f"/api/calibration/color/profile/{SOURCE_AREA_OBS}")
        assert resp.json()["colors"][EN_GREEN]["count"] == 1

    def test_sample_normal_saturation_no_warning(self, color_app):
        """正常饱和度采样：warning 为 None，不打搅用户。"""
        client, _ = color_app
        resp = client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": EN_BLUE,
                "image_filename": "00_test.jpeg",
                "rect": [486, 356, 68, 68],  # 蓝色块区（fixture 图右下角高饱和蓝块）
            },
        )
        assert resp.status_code == 200
        assert resp.json()["warning"] is None

    def test_profile_marks_low_saturation_samples(self, color_app):
        """健康标记：S 下限 < 10 的存量样本在档案查询中被打 low_saturation 标。"""
        client, tmp_path = color_app
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample

        store = ColorProfileStore(base_dir=tmp_path / "colors")
        store.add_sample(
            SOURCE_AREA_OBS,
            EN_GREEN,
            ColorSample(ranges=[{"H": (60, 80), "S": (100, 200), "V": (100, 200)}], area=5000),
        )
        store.add_sample(
            SOURCE_AREA_OBS, EN_GREEN, ColorSample(ranges=[{"H": (75, 100), "S": (0, 63), "V": (62, 175)}], area=4972)
        )
        # S 下限 24~26 的暗色样本是合法的（量化+边距的正常结果），高于阈值 10，不应被标记
        store.add_sample(
            SOURCE_AREA_OBS,
            EN_GREEN,
            ColorSample(ranges=[{"H": (60, 79), "S": (24, 105), "V": (48, 196)}], area=98854),
        )
        # S 下限 8~9 的样本低于阈值 10，应被打 low_saturation 标（与 24 的正常样本对照，钉住 10 阈值）
        store.add_sample(
            SOURCE_AREA_OBS,
            EN_GREEN,
            ColorSample(ranges=[{"H": (60, 79), "S": (9, 105), "V": (48, 196)}], area=98853),
        )

        resp = client.get(f"/api/calibration/color/profile/{SOURCE_AREA_OBS}")
        samples = resp.json()["colors"][EN_GREEN]["samples"]
        assert samples[0]["flags"] == []
        assert samples[1]["flags"] == ["low_saturation"]
        assert samples[2]["flags"] == []
        assert samples[3]["flags"] == ["low_saturation"]


class TestUserAssertionSampling:
    """用户断言制入库（#1871）：废除 #1864 默认域跨色拦截——申什么色就存什么色，
    串色防护由检出端跨色仲裁承担（test_color_arbitration.py 锁定）。"""

    _BLUE_RECT = [486, 356, 68, 68]  # fixture 图右下蓝块（BGR(200,90,37) → H≈112，落 BLUE 默认域）

    def test_sample_declared_color_saved(self, color_app):
        """蓝块框成蓝色：照常入库。"""
        client, _ = color_app
        resp = client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": EN_BLUE,
                "image_filename": "00_test.jpeg",
                "rect": self._BLUE_RECT,
            },
        )
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

    def test_blue_pixels_declared_purple_saved(self, color_app):
        """蓝块框成紫色（1864 现场污染形态）：不再 400——现场颜色以用户断言为准，
        默认域不代表现场（真机粉 V=168 曾被 PINK 域下限 180 拒之门外）。"""
        client, _ = color_app
        resp = client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": "紫",
                "image_filename": "00_test.jpeg",
                "rect": self._BLUE_RECT,
            },
        )
        assert resp.status_code == 200
        assert resp.json()["color"] == "PURPLE"

        profile = client.get(f"/api/calibration/color/profile/{SOURCE_AREA_OBS}").json()
        assert profile["colors"][EN_PURPLE]["count"] == 1


class TestColorCatalog:
    """GET /api/calibration/color/catalog（#1812）：九色有序目录，前端唯一消费源。"""

    def test_catalog_returns_nine_ordered_colors(self, color_app):
        client, _ = color_app
        resp = client.get("/api/calibration/color/catalog")
        assert resp.status_code == 200
        colors = resp.json()["colors"]
        assert [c["en"] for c in colors] == [
            "RED",
            "ORANGE",
            "YELLOW",
            "GREEN",
            "BLUE",
            "PURPLE",
            "CYAN",
            "PINK",
            "BROWN",
        ]
        assert [c["zh"] for c in colors] == ["红", "橙", "黄", "绿", "蓝", "紫", "青", "粉", "棕"]

    def test_catalog_hex_edge_and_tray_allowed(self, color_app):
        """裁决 display_hex 定稿；规格派生自 block_specs；青/粉/棕 tray_allowed=false。"""
        client, _ = color_app
        by_en = {c["en"]: c for c in client.get("/api/calibration/color/catalog").json()["colors"]}
        assert by_en["RED"]["display_hex"] == "#ef4444"
        assert by_en["CYAN"]["display_hex"] == "#06b6d4"
        assert by_en["PINK"]["display_hex"] == "#ec4899"
        assert by_en["BROWN"]["display_hex"] == "#92400e"
        assert by_en["RED"]["block_edge_mm"] == 30.0
        assert by_en["CYAN"]["block_edge_mm"] == 28.0
        assert by_en["BROWN"]["block_edge_mm"] == 28.0
        for en in ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE"):
            assert by_en[en]["tray_allowed"] is True
        for en in ("CYAN", "PINK", "BROWN"):
            assert by_en[en]["tray_allowed"] is False


class TestNineColorSampling:
    """#1812：青/粉/棕可建档；profile 对九色分别返回 count/samples；不影响他色样本。"""

    def test_sample_cyan_and_profile_lists_nine(self, color_app):
        client, tmp_path = color_app
        # 先给 RED 建一个样本，验证新增色采样不破坏他色；棕块与 RED 同族会被六色
        # 先入标为 RED 猜测，按中心坐标定位画面中央的真红块（#1812 评审修复）
        candidates = client.post("/api/calibration/color/capture", json={"waypoint": SOURCE_AREA_OBS}).json()[
            "candidates"
        ]
        red = next(
            c
            for c in candidates
            if c["guessed_color"] == EN_RED and abs(c["center_u"] - 320) < 60 and abs(c["center_v"] - 240) < 60
        )
        client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": EN_RED,
                "image_filename": "00_test.jpeg",
                "corners_px": red["corners_px"],
            },
        )

        # 手动矩形采样青色块（矩形位置来自 fixture 图，不经默认 detector 先找）
        resp = client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": "青",
                "image_filename": "00_test.jpeg",
                "rect": [60, 400, 68, 68],
            },
        )
        assert resp.status_code == 200
        assert resp.json()["count"] == 1

        # 剖面返回九色：RED/CYAN 各 1，PINK 0（未建档视为无样本，不加迁移 shim）
        profile = client.get(f"/api/calibration/color/profile/{SOURCE_AREA_OBS}").json()
        assert profile["color_profile"] == "calibrated"
        assert sorted(profile["colors"]) == sorted(
            ["RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE", "CYAN", "PINK", "BROWN"]
        )
        assert profile["colors"]["RED"]["count"] == 1
        assert profile["colors"]["CYAN"]["count"] == 1
        assert profile["colors"]["PINK"]["count"] == 0

        # 中文别名「粉色」入参归一化后仍可采样；删除后该色回到 0。
        # 采样区取灰底：入库是用户断言制（#1871），任意区域都可存为任意色——
        # 别名归一化不再借跨色区域验证。
        resp = client.post(
            "/api/calibration/color/sample",
            json={
                "waypoint": SOURCE_AREA_OBS,
                "color": "粉色",
                "image_filename": "00_test.jpeg",
                "rect": [40, 40, 80, 80],
            },
        )
        assert resp.status_code == 200
        assert resp.json()["color"] == "PINK"
        assert (
            client.request(
                "DELETE",
                "/api/calibration/color/sample",
                json={"waypoint": SOURCE_AREA_OBS, "color": "PINK", "index": 0},
            ).status_code
            == 200
        )
        profile = client.get(f"/api/calibration/color/profile/{SOURCE_AREA_OBS}").json()
        assert profile["colors"]["PINK"]["count"] == 0
        assert profile["colors"]["CYAN"]["count"] == 1  # 删粉色不动青色
        assert profile["colors"]["RED"]["count"] == 1  # 不动既有色样本


class TestImagingBasis:
    """成像基准 REST（#1926 需求 A）：状态查询 / 标定并锁定 / 删除回自动档。"""

    def test_get_reports_auto_mode_when_no_basis(self, color_app):
        client, _ = color_app
        resp = client.get("/api/calibration/imaging-basis")
        assert resp.status_code == 200
        data = resp.json()
        assert data["mode"] == "auto"
        assert data["basis"] is None
        assert data["channels"] == ["Red", "Green", "Blue"]

    def test_get_reports_locked_with_basis(self, color_app):
        client, app_ctx = color_app
        client.app.state.ctx.vision.imaging_basis.return_value = {
            "exposure_us": 8000.0,
            "gain_db": 3.5,
            "white_balance": {"Red": 1500, "Green": 1024, "Blue": 1800},
            "captured_at": "2026-09-24T22:30:00",
        }
        data = client.get("/api/calibration/imaging-basis").json()
        assert data["mode"] == "locked"
        assert data["basis"]["white_balance"]["Green"] == 1024

    def test_calibrate_returns_locked_basis(self, color_app):
        client, _ = color_app
        resp = client.post("/api/calibration/imaging-basis/calibrate")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["mode"] == "locked"
        assert data["basis"]["exposure_us"] == 8000.0

    def test_calibrate_failure_surfaces_reason(self, color_app):
        """节点读不到必须把原因透出（标定页要看清是哪个节点失败），不能静默存残缺基准。"""
        client, _ = color_app
        client.app.state.ctx.vision.calibrate_imaging_basis.side_effect = RuntimeError("read_BalanceRatio_Red 失败")
        resp = client.post("/api/calibration/imaging-basis/calibrate")
        assert resp.status_code == 502
        assert "BalanceRatio" in resp.json()["detail"]

    def test_delete_returns_auto_mode(self, color_app):
        client, _ = color_app
        resp = client.delete("/api/calibration/imaging-basis")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "mode": "auto", "removed": True}

    def test_unsupported_capture_backend_rejected(self, color_app):
        """VM 采图后端无相机节点：明确 400，不假装支持。"""
        client, _ = color_app
        client.app.state.ctx.vision.imaging_basis_available.return_value = False
        assert client.get("/api/calibration/imaging-basis").status_code == 400
        assert client.post("/api/calibration/imaging-basis/calibrate").status_code == 400
