"""issue #128：N 点标定网格形状（GridShape 对象体系 + start shape 参数 + shapes 端点）。

多高度会话（#590）下形状语义泛化为「每档点数 × 档数」：游标/越界/收尾全部
按形状的 per-tier 点数推进，扫完 3 档全部点才进入 review。形状端点仍保留。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from fastapi import FastAPI  # noqa: E402  # cv2 importorskip 之后的延迟导入
from fastapi.testclient import TestClient  # noqa: E402

from embodied_agent.calibration.grid_shapes import GRID_SHAPES, resolve_shape, shapes_info  # noqa: E402


class TestGridShapes:
    """形状对象体系：注册表 + 逐形状几何正确性。"""

    def test_total_points_matches_offsets_length(self):
        step = 0.04
        for shape in GRID_SHAPES.values():
            offsets = shape.offsets(step, step)
            assert len(offsets) == shape.total_points
            assert len(set(offsets)) == shape.total_points  # 无重复点位

    def test_default_shape_is_grid3x3(self):
        shape = resolve_shape("grid3x3")
        assert shape.total_points == 9
        # 行优先 3×3，中心为观察位
        assert shape.offsets(0.04, 0.04)[4] == (0.0, 0.0)

    def test_ring8_excludes_center(self):
        shape = resolve_shape("ring8")
        offsets = shape.offsets(0.04, 0.04)
        assert shape.total_points == 8
        assert (0.0, 0.0) not in offsets
        assert (-0.04, -0.04) in offsets  # 其余 3×3 点位保留

    def test_cross5_is_center_plus_edge_midpoints(self):
        shape = resolve_shape("cross5")
        offsets = shape.offsets(0.04, 0.04)
        assert shape.total_points == 5
        assert (0.0, 0.0) in offsets
        assert (-0.04, -0.04) not in offsets  # 四角不在十字内
        assert (0.04, 0.0) in offsets and (0.0, 0.04) in offsets

    def test_grid4x4_half_integer_offsets(self):
        shape = resolve_shape("grid4x4")
        offsets = shape.offsets(0.04, 0.04)
        assert shape.total_points == 16
        # 相邻点间距 = step（与 3×3 同语义）→ 半整数倍偏移，不含 (0,0)
        assert (0.0, 0.0) not in offsets
        assert (-0.06, -0.06) in offsets and (0.06, 0.06) in offsets

    def test_rectangular_dual_step_offsets(self):
        """双步长（issue #670 期 2 可变长宽比）：X/Y 步长独立作用于 col/row。"""
        shape = resolve_shape("grid3x3")
        offsets = shape.offsets(0.04, 0.02)
        assert offsets[4] == (0.0, 0.0)  # 中心不变
        assert (0.04, 0.02) in offsets  # (+1, +1) 角点：X 用 0.04、Y 用 0.02
        assert (0.08, 0.0) not in offsets  # Y 不再跟随 X（旧单步长行为）

    def test_resolve_unknown_raises(self):
        with pytest.raises(LookupError, match="未知网格形状"):
            resolve_shape("nope")

    def test_shapes_info_lists_all(self):
        info = {s["name"]: s for s in shapes_info()}
        assert set(info) == {"grid3x3", "ring8", "cross5", "grid4x4"}
        assert info["ring8"]["total_points"] == 8
        assert all(s["label"] for s in info.values())


class TestParametricGrid:
    """参数化形状名 grid{cols}x{rows}（issue #670 期 2）：动态生成矩形网格。"""

    def test_grid5x3_resolves_points_and_layout(self):
        shape = resolve_shape("grid5x3")
        assert shape.name == "grid5x3"
        assert shape.total_points == 15
        offsets = shape.offsets(0.04, 0.02)
        assert len(offsets) == len(set(offsets)) == 15
        # 行优先、中心为基准：偶数列无零偏移列，奇数行有中心行
        assert (0.0, 0.0) in offsets  # 列 5（奇）行 3（奇）→ 有中心点
        assert (-0.08, -0.02) in offsets and (0.08, 0.02) in offsets  # 最远角

    def test_grid6x2_even_sides_have_no_center(self):
        shape = resolve_shape("grid6x2")
        assert shape.total_points == 12
        offsets = shape.offsets(0.04, 0.05)
        assert (0.0, 0.0) not in offsets  # 偶数边长：中心落在格点交界
        assert (-0.10, -0.025) in offsets  # 半整数偏移（与 grid4x4 同布局语义）

    def test_bounds_enforced(self):
        with pytest.raises(LookupError, match="2~6"):
            resolve_shape("grid7x3")
        with pytest.raises(LookupError, match="2~6"):
            resolve_shape("grid3x1")

    def test_named_shapes_still_resolve(self):
        """既有具名形状保留为等价特化（旧名回归）。"""
        assert resolve_shape("grid3x3").total_points == 9
        assert resolve_shape("grid4x4").total_points == 16


# ─── 路由接缝 ───


@pytest.fixture
def shape_app(tmp_path):
    """带标定路由的 TestClient（mock gui/ctx + 状态驱动 robot；结构同 test_calibration_api）。"""
    from unittest.mock import AsyncMock, MagicMock

    from embodied_agent.calibration.camera_model_store import CameraModelStore
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
    from embodied_agent.motion.configuration import MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from robot_protocol.pose import RobotPose

    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"

    img_dir = tmp_path / "images"
    img_dir.mkdir()
    cfg.image_dir = str(img_dir)  # 新流程 finish 从配置目录读扫点证据图确定分辨率

    gui = MagicMock()
    gui.waypoints = MagicMock()
    obs_pose = RobotPose(x=0.3, y=0.1, z=0.15)
    gui.waypoints.get = MagicMock(return_value=obs_pose)

    ctx = MagicMock()
    latest_image = {"path": None}

    async def fake_capture():
        return latest_image["path"]

    ctx.vision.capture_task_card = AsyncMock(side_effect=fake_capture)
    gui.get_context = MagicMock(return_value=ctx)
    gui._latest_image = latest_image

    # 状态驱动 robot：move_to 更新当前位姿，get_pose 读回（world 合成随点位变化，防退化）
    robot_state = {"pose": RobotPose(x=0.32, y=0.12, z=0.09)}  # anchor 预备位

    async def fake_move_to(pose, speed_gear=None):
        robot_state["pose"] = pose

    async def fake_get_pose():
        return robot_state["pose"]

    async def fake_goto(name, speed_gear=None):
        robot_state["pose"] = obs_pose
        return True

    robot = MagicMock()
    robot.get_pose = AsyncMock(side_effect=fake_get_pose)
    robot.move_to = AsyncMock(side_effect=fake_move_to)
    robot.goto_waypoint = AsyncMock(side_effect=fake_goto)

    router = create_router(
        gui,
        cfg,
        calibration=None,
        camera_model_store=CameraModelStore(tmp_path / "camera_model.json"),
        robot=robot,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot,
        ),
        image_dir=str(img_dir),
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), tmp_path, gui


def _write_block_image(img_dir, name, cx, cy):
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    box = cv2.boxPoints(((cx, cy), (60, 60), 0)).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    path = str(img_dir / name)
    cv2.imwrite(path, img)
    return path


def _start_anchor_sweep_all(client, gui, tmp_path, total):
    """anchor → 跳过杯尖双触（issue #658 可选相位）→ 按游标扫完全部点（每点不同像素位置），返回最后一次 sweep 响应。"""
    assert client.post("/api/calibration/homography/step/anchor/confirm").status_code == 200
    assert client.post("/api/calibration/homography/step/tip/skip").status_code == 200
    img_dir = tmp_path / "images"
    last = None
    for i in range(total):
        gui._latest_image["path"] = _write_block_image(
            img_dir, f"{i:02d}_pt.jpeg", 100 + (i % 4) * 140, 100 + ((i // 4) % 3) * 110
        )
        last = client.post("/api/calibration/homography/step/sweep/confirm")
        assert last.status_code == 200
    return last.json()


class TestShapeApi:
    """start shape 参数 + shapes 端点 + 多档形状全流程。"""

    def test_shapes_endpoint_lists_four(self, shape_app):
        client, *_ = shape_app
        resp = client.get("/api/calibration/homography/shapes")
        assert resp.status_code == 200
        by_name = {s["name"]: s for s in resp.json()["shapes"]}
        assert set(by_name) == {"grid3x3", "ring8", "cross5", "grid4x4"}
        assert by_name["grid4x4"]["total_points"] == 16

    def test_start_unknown_shape_400(self, shape_app):
        client, *_ = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "shape": "nope"})
        assert resp.status_code == 400
        assert "未知网格形状" in resp.json()["detail"]

    def test_start_default_shape_grid3x3(self, shape_app):
        client, *_ = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs"})
        assert resp.status_code == 200
        assert resp.json()["total_points"] == 27  # 3 档 × 9 点
        view = client.get("/api/calibration/homography/session").json()
        assert view["shape"] == "grid3x3"
        assert len(view["records"]) == 27

    def test_start_parametric_shape_with_dual_step(self, shape_app):
        """参数化形状 + 双步长（issue #670 期 2）：start 接受 grid5x3 与 grid_step_y_mm，
        会话视图同步。越界参数化名 400。"""
        client, *_ = shape_app
        resp = client.post(
            "/api/calibration/homography/start",
            json={"waypoint": "obs", "shape": "grid5x3", "grid_step_mm": 40.0, "grid_step_y_mm": 60.0},
        )
        assert resp.status_code == 200
        assert resp.json()["total_points"] == 45  # 3 档 × 15 点
        view = client.get("/api/calibration/homography/session").json()
        assert view["shape"] == "grid5x3"
        assert view["grid_step_y_mm"] == 60.0
        assert view["points_per_tier"] == 15
        # 未传 grid_step_y_mm：缺省 null（前端按正方形步长渲染）；force 顶掉上一会话
        resp = client.post(
            "/api/calibration/homography/start", json={"waypoint": "obs", "shape": "grid4x4", "force": True}
        )
        assert resp.status_code == 200
        assert client.get("/api/calibration/homography/session").json()["grid_step_y_mm"] is None
        # 参数化名行列越界 → 400（force 先行：409 会话冲突先于 shape 校验）
        resp = client.post(
            "/api/calibration/homography/start", json={"waypoint": "obs", "shape": "grid7x3", "force": True}
        )
        assert resp.status_code == 400
        assert "2~6" in resp.json()["detail"]

    def test_ring8_full_flow_to_review(self, shape_app):
        """8 点去心形状：每档 8 点、3 档共 24 点，扫完进 review，逐点 confirmed。"""
        client, tmp_path, gui = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "shape": "ring8"})
        assert resp.status_code == 200
        assert resp.json()["total_points"] == 24

        last = _start_anchor_sweep_all(client, gui, tmp_path, 24)

        assert last["phase"] == "review"
        assert last["total"] == 24
        view = client.get("/api/calibration/homography/session").json()
        assert view["shape"] == "ring8"
        assert len(view["records"]) == 24
        assert all(r["status"] == "confirmed" for r in view["records"])

    def test_cross5_full_flow_to_review(self, shape_app):
        """十字 5 点：每档 5 点、3 档共 15 点，扫完进 review。"""
        client, tmp_path, gui = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "shape": "cross5"})
        assert resp.json()["total_points"] == 15

        last = _start_anchor_sweep_all(client, gui, tmp_path, 15)

        assert last["phase"] == "review"
        assert last["total"] == 15

    def test_cross5_cursor_and_bounds(self, shape_app):
        """十字 5 点：游标/越界/收尾全部按形状的 per-tier 点数泛化（3 档 × 5 点）。"""
        client, tmp_path, gui = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "shape": "cross5"})
        assert resp.json()["total_points"] == 15
        assert client.post("/api/calibration/homography/step/anchor/confirm").status_code == 200
        assert client.post("/api/calibration/homography/step/tip/skip").status_code == 200

        # 指定 index 重扫语义按 15 点校验
        assert client.post("/api/calibration/homography/step/sweep/confirm", json={"index": 15}).status_code == 400
        gui._latest_image["path"] = _write_block_image(tmp_path / "images", "pt14.jpeg", 320, 240)
        resp = client.post("/api/calibration/homography/step/sweep/confirm", json={"index": 14})
        assert resp.status_code == 200
        assert resp.json()["index"] == 14

        # 缺省游标从显式重扫点所在档续扫：显式 index 14 落在第 3 档（tier=2），
        # 该档剩 5 点扫完即 review
        last = None
        img_dir = tmp_path / "images"
        for i in range(5):
            gui._latest_image["path"] = _write_block_image(
                img_dir, f"c{i:02d}.jpeg", 120 + (i % 5) * 90, 120 + ((i // 5) % 3) * 90
            )
            last = client.post("/api/calibration/homography/step/sweep/confirm")
            assert last.status_code == 200
        assert last.json()["phase"] == "review"
        # 扫完后缺省调用被拒（游标越界 400），须指定 index 重扫
        assert client.post("/api/calibration/homography/step/sweep/confirm").status_code == 400
