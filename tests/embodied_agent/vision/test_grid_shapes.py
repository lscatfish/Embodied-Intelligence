# SPDX-License-Identifier: Apache-2.0
"""issue #128：N 点标定网格形状（GridShape 对象体系 + start shape 参数 + shapes 端点）。

多高度会话（#590）下形状语义泛化为「每档点数 × 档数」：游标/越界/收尾全部
按形状的 per-tier 点数推进，扫完 3 档全部点才进入 review。形状端点仍保留。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import consistent_detection  # noqa: E402
from fastapi import FastAPI  # noqa: E402  # cv2 importorskip 之后的延迟导入
from fastapi.testclient import TestClient  # noqa: E402

from embodied_agent.calibration.homography.grid_shapes import (  # noqa: E402
    GRID_SHAPES,
    GridShape,
    resolve_shape,
    shapes_info,
)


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

    def test_has_diagonal_corners_registered_shapes(self):
        """对角点契约（issue #1295）：矩形网格族注册形状（grid3x3/ring8/grid4x4）均有
        对角点——homography 角点实拍验证依赖「|dx|、|dy| 同时到各轴极值」的对角点取
        各轴最坏位移；cross5（十字）无对角点（plane 流程合法消费者，不消费此谓词）。"""
        for name in ("grid3x3", "ring8", "grid4x4"):
            assert GRID_SHAPES[name].has_diagonal_corners(), f"{name} 应声明有对角点"
        assert not GRID_SHAPES["cross5"].has_diagonal_corners()  # 十字无对角点

    def test_has_diagonal_corners_parametric_grids(self):
        """参数化矩形网格（代表性边界 grid2x3 / grid6x6）：均有对角点。"""
        assert resolve_shape("grid2x3").has_diagonal_corners()
        assert resolve_shape("grid6x6").has_diagonal_corners()

    def test_has_diagonal_corners_false_for_cross_family(self):
        """无对角点形状（≥6 点十字族）：谓词返回 False——homography 角点实拍验证的
        契约边界（issue #1295）：无对角点即拒绝，不静默退边中点。"""

        class CrossFamily(GridShape):
            name = "test_cross_family"
            label = "测试十字族"

            @property
            def total_points(self) -> int:
                return 9

            def offsets(self, step_x_m: float, step_y_m: float) -> list[tuple[float, float]]:
                pts = [(0.0, 0.0)]
                for sign in (-1.0, 1.0):
                    for half in (0.5, 1.0):
                        pts.append((sign * half * step_x_m, 0.0))
                        pts.append((0.0, sign * half * step_y_m))
                return pts

        assert not CrossFamily().has_diagonal_corners()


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

    from embodied_agent.camera.store import CameraModelStore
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
    # issue #734：观察位取「标定块在画面中心」的位姿（光学轴过块顶物理点）——块世界 xy
    # 固定在 anchor (0.32,0.12)、z 保持 0.15（anchor z=0.09 校验链沿用）；否则 locate
    # 粗定位 offset 帧会把块推出画面下缘，雅可比归中不收敛（同 calibration_app 夹具）
    obs_pose = RobotPose(x=0.181, y=0.096, z=0.15)
    gui.waypoints.get = MagicMock(return_value=obs_pose)

    ctx = MagicMock()
    latest_image = {"path": None}
    # 真实灰度 jpeg：locate/sweep 的 capture 读它过 cv2.imread（检测像素走位姿响应替身，
    # 不回读图像——形状语义测试不关心真实检测）
    image_path = str(img_dir / "00_frame.jpeg")
    cv2.imwrite(image_path, np.zeros((960, 1280), dtype=np.uint8))
    latest_image["path"] = image_path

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
        # issue #734：locate 需要检测像素随臂位姿变化（粗定位解雅可比）——注入位姿响应
        # 替身（projection oracle），扫点网格点对随位姿铺开（非退化）
        detection=_ShapePoseDetection(robot_state),
    )
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), tmp_path, gui


class _ShapePoseDetection:
    """位姿响应式检测替身：标定块（anchor 上方世界点）按当前臂位姿经投影 oracle 生成
    像素——locate 粗定位 offset 帧像素随臂平移变化（雅可比可解），扫点网格点对随位姿
    铺开（非退化）。不回读图像（形状语义测试不关心真实检测，复用 testkit oracle
    不复刻生产数学，tests/AGENTS.md 纪律）。"""

    def __init__(self, robot_state):
        self._robot_state = robot_state

    def detect(self, image, color, waypoint, *, policy=None):
        pose = self._robot_state["pose"]
        det = consistent_detection((0.32, 0.12), plane_touch_z=0.09, pose=pose)
        return ([det], "calibrated")


def _run_locate(client) -> None:
    """locate 归中定位逐子阶段 confirm 到 done（issue #734：无模型 4 次检测调用）。"""
    for _ in range(10):
        resp = client.post("/api/calibration/homography/step/locate/confirm")
        assert resp.status_code == 200
        if resp.json().get("done"):
            return
    raise AssertionError("locate 未在预期轮数内完成")


def _start_sweep_all(client, total):
    """会话已 start（前置记录 anchor，issue #734；#735 序列无 tip）→ locate 归中 →
    按游标扫完全部点，返回最后一次 sweep 响应。"""
    _run_locate(client)
    last = None
    for _ in range(total):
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

        last = _start_sweep_all(client, 24)

        assert last["phase"] == "review"
        assert last["total"] == 24
        view = client.get("/api/calibration/homography/session").json()
        assert view["shape"] == "ring8"
        assert len(view["records"]) == 24
        assert all(r["status"] == "confirmed" for r in view["records"])

    def test_cross5_start_rejected(self, shape_app):
        """cross5（每档 5 点 < 工程鲁棒性阈值 6）：homography start 即拒绝（issue #1042）。

        #590 全局相机模型标定每档需 ≥6 点（工程阈值：4 点/档即唯一可解但含噪泛化敏感），
        低点数形状整场扫完也无法可靠 finish（records 上限封死、无追加点语义）——闸
        前移到 start 在 0 成本报错引导换形状；plane 流程共用注册表不受影响，cross5 仍可用。"""
        client, *_ = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "shape": "cross5"})
        assert resp.status_code == 400
        assert "每档 5 点" in resp.json()["detail"]
        assert "每档 6 点" in resp.json()["detail"]
        # 未建会话（拒绝发生在 anchor 记录之前）
        assert client.get("/api/calibration/homography/session").json()["active"] is False

    def test_grid2x2_start_rejected(self, shape_app):
        """参数化 grid2x2（每档 4 点，前端「自定义 2×2」拼名可达）同样被 start 拒绝。"""
        client, *_ = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "shape": "grid2x2"})
        assert resp.status_code == 400
        assert "每档 4 点" in resp.json()["detail"]

    def test_grid2x3_full_flow_finishes(self, shape_app):
        """每档恰 6 点（工程鲁棒性阈值边界，issue #1042）：grid2x3 会话全程可用——
        start → 3 档 × 6 点扫完 → review 可驱动（锁定阈值边界不放行 5/4 点、不误伤
        6 点的扫点流程）。finish 在 issue #1811 起被有效焦距估计闸拒收：每档 6 点
        不足以分层留出验证（训练保 6 + 留出 ≥2 需每档 ≥8 点）→ unobservable、
        模型不发布——低点数形状能采集但无法完成发布属规格行为（不自造采集步骤）。"""
        client, *_ = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "shape": "grid2x3"})
        assert resp.status_code == 200
        assert resp.json()["total_points"] == 18  # 3 档 × 6 点

        last = _start_sweep_all(client, 18)

        assert last["phase"] == "review"
        finish = client.post("/api/calibration/homography/step/review/confirm")
        assert finish.status_code == 400
        assert "有效焦距估计未通过" in str(finish.json()["detail"])
        assert "不足以分层留出" in str(finish.json()["detail"])

    def test_ring8_cursor_and_bounds(self, shape_app):
        """游标/越界/收尾按形状的 per-tier 点数泛化（3 档 × 8 点，原 cross5 用例随
        cross5 退出 homography 流程迁移至 ring8，语义不变，issue #1042）。"""
        client, _, _ = shape_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "obs", "shape": "ring8"})
        assert resp.json()["total_points"] == 24
        _run_locate(client)

        # 指定 index 重扫语义按 24 点校验
        assert client.post("/api/calibration/homography/step/sweep/confirm", json={"index": 24}).status_code == 400
        resp = client.post("/api/calibration/homography/step/sweep/confirm", json={"index": 23})
        assert resp.status_code == 200
        assert resp.json()["index"] == 23

        # 重扫不动游标（issue #1041 契约）：显式 index 23 落第 3 档，但缺省游标不被带走，
        # 须把 24 点全扫完才进 review——跨档重扫不把流程带跑（旧实现游标被写到重扫档、
        # 前档残留 pending 无法 finish，收尾语义与契约矛盾）
        view = client.get("/api/calibration/homography/session").json()
        assert view["tier_index"] == 0
        assert view["point_index"] == 0
        last = None
        for _ in range(24):
            last = client.post("/api/calibration/homography/step/sweep/confirm")
            assert last.status_code == 200
        assert last.json()["phase"] == "review"
        # 扫完后缺省调用被拒（当前步骤为 review，400），须指定 index 重扫
        assert client.post("/api/calibration/homography/step/sweep/confirm").status_code == 400
