# SPDX-License-Identifier: Apache-2.0
"""GUI 多高度标定 API 接口测试（#590 全局相机模型重写）。

主夹具走真实 DetectionService + 隔离颜色档案，覆盖会话/颜色档案/校验的
REST 面；完整会话（扫点 → finish → table → 发布）用 testkit 自洽假检测
驱动，锁定 REST 全链路与 store 发布结果——像素经投影 oracle 按当帧臂位姿
生成（与生产解算数学自洽，不复刻公式，tests/AGENTS.md 纪律）。
"""

from __future__ import annotations

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

import sys  # noqa: E402
from pathlib import Path  # noqa: E402

# tests/calibration 目录入 sys.path（calibration_session_testkit 共享符号，标定会话 testkit 随域归位 #720）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "calibration"))

from calibration_session_testkit import (  # noqa: E402
    SWEEP_ANCHOR_POSE,
    SWEEP_BLOCK_XY,
    SWEEP_WAYPOINTS,
    CarriedBlockRobot,
    FakeRobot,
    FakeWaypoints,
)
from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    FOCAL,
    consistent_detection,
    flange_pose,
)
from color_testkit import EN_RED  # noqa: E402
from fastapi import FastAPI  # noqa: E402  # cv2 importorskip 之后的延迟导入
from fastapi.testclient import TestClient  # noqa: E402

from robot_protocol.colors import TRAY_COLORS_EN, ZH_TO_EN  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402
from robot_protocol.waypoint_names import (  # noqa: E402
    SCENE_OBS,
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TASK_CARD_OBS,
)

# 完整会话夹具（session_app）的几何真值随 calibration_session_testkit 单一定义
# （#672 期 3 收敛）：标定块顶面在 BLOCK_XY，锚定 = 块顶接触高度；槽底 = 块顶
# − 30mm；台面 = 0.09；替身（FakeRobot/FakeWaypoints）同样随 testkit 收敛
_BLOCK_XY = SWEEP_BLOCK_XY
_SLOT_FLOOR_TOUCH = ANCHOR_TOUCH - 0.03
_TABLE_TOUCH = 0.09
_BLOCK_HEIGHT = ANCHOR_TOUCH - _SLOT_FLOOR_TOUCH  # = 0.03


@pytest.fixture
def calibration_app(tmp_path):
    """构建带标定路由的 FastAPI 测试应用（真实检测 + 隔离颜色档案）。"""
    from unittest.mock import AsyncMock, MagicMock

    from embodied_agent.camera.store import CameraModelStore
    from embodied_agent.cli import register_camera_model_subscribers
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
    from embodied_agent.motion.configuration import MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.motion_hub import MotionControlHub
    from embodied_agent.vision.opencv.color_profile import ColorProfileStore
    from embodied_agent.vision.opencv.detection_service import DetectionService

    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"  # 颜色档案仅 OpenCV 模式参与采集（VM 模式保持纯默认阈值）

    # 创建带红色块的测试图像（sweep 端点需要真实检测）
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    cfg.image_dir = str(img_dir)  # 新流程 finish 从配置目录读扫点证据图确定分辨率
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    rect = ((320, 240), (60, 60), 0)
    box = cv2.boxPoints(rect).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    cv2.imwrite(str(img_dir / "00_test.jpeg"), img)

    # 检测服务注入 tmp 档案目录：与仓库 data/ 下真实档案隔离，且可预置样本
    store = ColorProfileStore(base_dir=tmp_path / "colors")
    detection = DetectionService(color_profiles=store)

    # mock gui server
    gui = MagicMock()
    gui.waypoints = MagicMock()
    gui.motion_hub = MotionControlHub()

    # issue #734：观察位取「标定块在画面中心」的位姿（光学轴过块顶物理点）——块世界
    # xy 固定在 anchor (0.32,0.12)，z 保持 0.15（anchor z=0.09 的校验链沿用）；
    # 否则 locate 粗定位的 offset 帧会把块推出画面下缘，雅可比归中不收敛。
    obs_pose = RobotPose(x=0.181, y=0.096, z=0.15)

    def wp_get(name):
        known = {SOURCE_AREA_OBS, TARGET_AREA_OBS, SCENE_OBS, TASK_CARD_OBS}
        return obs_pose if name in known else None

    gui.waypoints.get = MagicMock(side_effect=wp_get)
    gui.waypoints.list_all = MagicMock(return_value={})

    # mock robot service：状态驱动——move_to/goto 更新当前位姿，get_pose 读回
    robot_state = {"pose": RobotPose(x=0.32, y=0.12, z=0.09)}  # anchor 预备位（吸盘贴块顶）

    # mock context（homography/sweep 需要 ctx.vision.capture_task_card）
    # issue #734：locate 步要求检测像素随臂位姿变化（粗定位解雅可比）——capture 按
    # 当前臂位姿用投影 oracle 渲染红块到位图（检测链路仍为真实 DetectionService）
    ctx = MagicMock()
    latest_image = {"path": str(img_dir / "00_test.jpeg")}

    async def fake_capture():
        from camera_model_testkit import CUP_OFFSET, project

        pose = robot_state["pose"]
        if gui._render_block:
            block_world = np.array([[0.32, 0.12, 0.09 - CUP_OFFSET]])  # 块顶物理高度 = 接触高度 − 杯尖偏移
            u, v = project(block_world, (pose.x, pose.y, pose.z))[0]
            path = str(img_dir / "00_test.jpeg")
            _write_block_image(img_dir, "00_test.jpeg", float(np.clip(u, 30, 1250)), float(np.clip(v, 30, 930)))
        else:  # 空白图（无块场景）：灰底写盘
            path = str(img_dir / "00_blank.jpeg")
            cv2.imwrite(path, np.full((960, 1280, 3), 40, dtype=np.uint8))
        latest_image["path"] = path
        return path

    ctx.vision.capture_task_card = AsyncMock(side_effect=fake_capture)
    gui.get_context = MagicMock(return_value=ctx)
    gui._latest_image = latest_image
    gui._render_block = True  # 测试经此切空白图（sweep 掉检场景；locate 需块可见）
    gui._test_store = store  # 测试经此预置颜色档案样本
    gui._test_cfg = cfg  # 测试经此切换 vision_backend

    async def fake_move_to(pose, speed_gear=None):
        robot_state["pose"] = pose

    async def fake_get_pose():
        return robot_state["pose"]

    async def fake_goto(name, speed_gear=None):
        robot_state["pose"] = wp_get(name)
        return True

    robot = MagicMock()
    robot.get_pose = AsyncMock(side_effect=fake_get_pose)
    robot.move_to = AsyncMock(side_effect=fake_move_to)
    robot.goto_waypoint = AsyncMock(side_effect=fake_goto)

    async def fake_move_rel(dx, dy, dz, speed_gear=None):
        p = robot_state["pose"]
        robot_state["pose"] = RobotPose(p.x + dx, p.y + dy, p.z + dz, *p.quaternion)

    robot.move_rel = AsyncMock(side_effect=fake_move_rel)
    gui._robot_state = robot_state  # 测试经此改当前位姿（anchor 校验场景，issue #190）

    # 生产组合根本身（issue #401）：复用生产注册函数，vision 热更新/补偿
    # 刷新接线不被复刻漂移；全局相机模型 store 唯一实例注入路由。
    camera_model_store = CameraModelStore(tmp_path / "camera_model.json")
    register_camera_model_subscribers(
        camera_model_store,
        vision=ctx.vision,
        placement_compensation=MagicMock(),
    )
    gui._camera_model_store = camera_model_store

    router = create_router(
        gui,
        cfg,
        calibration=None,
        camera_model_store=camera_model_store,
        robot=robot,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot,
        ),
        image_dir=str(img_dir),
        detection=detection,
    )

    app = FastAPI()
    app.include_router(router)
    return TestClient(app), tmp_path, gui


def _start_to_sweep(client):
    """进入 sweep 阶段（issue #672 期 3 序列端点；#734 anchor 前置 start 记录 +
    locate 归中定位步；#735 序列无 tip）：start（夹具初始位姿 (0.32, 0.12, 0.09)
    即 anchor）→ locate 逐子阶段推进到 done。"""
    resp = client.post("/api/calibration/homography/start", json={"waypoint": SOURCE_AREA_OBS})
    assert resp.status_code == 200
    for _ in range(10):
        resp = client.post("/api/calibration/homography/step/locate/confirm")
        assert resp.status_code == 200
        if resp.json().get("done"):
            break
    else:
        raise AssertionError("locate 未在预期轮数内完成")


def _write_block_image(img_dir, name, cx, cy):
    """在投影位置渲染 60px 红块（1280×960，与 testkit 投影几何一致）。"""
    img = np.zeros((960, 1280, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    box = cv2.boxPoints(((cx, cy), (60, 60), 0)).astype(np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    path = str(img_dir / name)
    cv2.imwrite(path, img)
    return path


class TestHomographyCalibrationAPI:
    """多高度标定 API 端点（真实检测面）。"""

    def test_status_no_calibration(self, calibration_app):
        client, _, _ = calibration_app
        resp = client.get("/api/calibration/homography/status")
        assert resp.status_code == 200
        data = resp.json()
        # 全局模型状态：未标定 → calibrated=False、指纹为空
        assert data["model"]["calibrated"] is False
        assert data["model"]["fingerprint"] is None

    def test_start_requires_waypoint_taught(self, calibration_app):
        client, _, _ = calibration_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": "nonexistent_obs"})
        assert resp.status_code in (400, 422, 503)

    def test_start_with_valid_waypoint(self, calibration_app):
        """issue #734/#735：start 前置记录 anchor（响应带 anchor），首步为 locate。"""
        client, _, _ = calibration_app
        resp = client.post("/api/calibration/homography/start", json={"waypoint": SOURCE_AREA_OBS})
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["phase"] == "locate"
        assert data["anchor"]["z"] == pytest.approx(0.09)  # 夹具初始位姿即 anchor
        assert data["total_points"] == 27  # 3 档 × 9 点

    def test_cancel_discards_session_releases_gate_and_allows_restart(self, calibration_app):
        client, _, gui = calibration_app
        assert client.post("/api/calibration/homography/start", json={"waypoint": SOURCE_AREA_OBS}).status_code == 200
        assert gui.motion_hub.active == "homography"

        response = client.post("/api/calibration/homography/cancel")

        assert response.status_code == 200
        assert response.json() == {"ok": True, "active": False}
        assert client.get("/api/calibration/homography/session").json() == {"active": False}
        assert gui.motion_hub.active is None
        assert client.post("/api/calibration/homography/start", json={"waypoint": SOURCE_AREA_OBS}).status_code == 200

    def test_delete_model(self, calibration_app):
        """全局模型整体删除（整体失效）；未标定时不产生副作用。"""
        client, _, _ = calibration_app
        resp = client.delete("/api/calibration/homography/model")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "removed": False}

    def test_sweep_uses_color_profile_when_present(self, calibration_app):
        """issue #94 回归 + issue #129 两级降级：有颜色档案的观察位，扫点必须先走档案。

        预置 Hue 落在蓝色段的档案（与图中红色块不匹配）：档案被优先尝试但空检，
        已有颜色档案但未检出时必须保持失败，不允许用默认阈值回退。
        """
        from embodied_agent.vision.opencv.color_profile import ColorSample
        from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy

        client, tmp_path, gui = calibration_app
        # locate 阶段需块可检（#734：粗定位/复检都要拍照检测）——先放匹配档案过完
        # locate，再换成失配档案验证 sweep 的档案优先策略
        gui._test_store.add_sample(
            SOURCE_AREA_OBS,
            EN_RED,
            ColorSample(ranges=[{"H": (0, 10), "S": (150, 255), "V": (150, 255)}], area=3600),
        )
        _start_to_sweep(client)

        gui._test_store.delete_sample(SOURCE_AREA_OBS, EN_RED, 0)
        gui._test_store.add_sample(
            SOURCE_AREA_OBS,
            EN_RED,
            ColorSample(ranges=[{"H": (100, 115), "S": (150, 210), "V": (100, 160)}], area=3600),
        )
        gui._test_store.reload(SOURCE_AREA_OBS)

        # 机制前置断言：失配档案下仅档案策略确实空检（兜底前的现场状态）；
        # UNION 能检出红块
        detection = DetectionService(color_profiles=gui._test_store)
        image = cv2.imread(gui._latest_image["path"])
        assert detection.detect(image, EN_RED, SOURCE_AREA_OBS, policy=SearchPolicy.PROFILE_THEN_DEFAULT)[0] == []
        assert detection.detect(image, EN_RED, SOURCE_AREA_OBS, policy=SearchPolicy.UNION)[0] != []

        resp = client.post("/api/calibration/homography/step/sweep/confirm")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "skipped"
        assert data["color_profile"] == "calibrated"
        assert data["pixel_xy"] is None

    def test_sweep_profile_status_calibrated(self, calibration_app):
        """档案匹配时扫点确认成功，响应带 color_profile="calibrated"。"""
        from embodied_agent.vision.opencv.color_profile import ColorSample

        client, _, gui = calibration_app
        gui._test_store.add_sample(
            SOURCE_AREA_OBS,
            EN_RED,
            ColorSample(ranges=[{"H": (0, 10), "S": (150, 255), "V": (150, 255)}], area=3600),
        )

        _start_to_sweep(client)
        resp = client.post("/api/calibration/homography/step/sweep/confirm")
        assert resp.status_code == 200
        assert resp.json()["color_profile"] == "calibrated"
        assert resp.json()["status"] == "confirmed"

    def test_sweep_profile_status_default(self, calibration_app):
        """无档案时扫点走默认阈值，响应带 color_profile="default"。"""
        client, _, _ = calibration_app
        _start_to_sweep(client)
        resp = client.post("/api/calibration/homography/step/sweep/confirm")
        assert resp.status_code == 200
        assert resp.json()["color_profile"] == "default"

    def test_sweep_failure_hint_without_profile(self, calibration_app):
        """无档案且未检出时，该点自动跳过，fail_reason 为默认阈值分案（含颜色标定引导）。
        issue #734：locate 需块可见——过完 locate 再切空白图。"""
        client, tmp_path, gui = calibration_app
        _start_to_sweep(client)
        gui._render_block = False  # 扫点帧起渲染空白图（无红块）

        resp = client.post("/api/calibration/homography/step/sweep/confirm")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "skipped"
        assert "无颜色档案，使用默认阈值" in data["fail_reason"]

    def test_sweep_vm_mode_ignores_profile(self, calibration_app):
        """VM 模式：即使磁盘存在匹配档案也不用（保持纯默认阈值，与旧版行为一致）。"""
        from embodied_agent.vision.opencv.color_profile import ColorSample

        client, _, gui = calibration_app
        gui._test_cfg.vision_backend = "vm"
        gui._test_store.add_sample(
            SOURCE_AREA_OBS,
            EN_RED,
            ColorSample(ranges=[{"H": (0, 10), "S": (150, 255), "V": (150, 255)}], area=3600),
        )

        _start_to_sweep(client)
        resp = client.post("/api/calibration/homography/step/sweep/confirm")
        assert resp.status_code == 200
        assert resp.json()["color_profile"] == "default"


class TestAnchorValidation:
    """issue #190 anchor 校验链（#734 前置到 start）+ finish 质量门（#161/#181 诊断定案）。

    夹具观察位 z=0.15m；anchor 校验要求 start 时当前 z 至少低 50mm（anchor_min_drop_m 默认）。
    """

    def test_anchor_at_observation_pose_rejected_then_retry_ok(self, calibration_app):
        """臂停在观察位直接 start → 400 拒绝（明确提示先贴标定块顶面），会话未创建；
        移臂降下后重试 start 通过并记录 anchor。"""
        client, _, gui = calibration_app
        gui._robot_state["pose"] = RobotPose(x=0.3, y=0.1, z=0.15)  # 观察位高度

        resp = client.post("/api/calibration/homography/start", json={"waypoint": SOURCE_AREA_OBS})
        assert resp.status_code == 400
        assert "标定块顶面" in resp.json()["detail"]
        # 拒绝即未建会话
        assert client.get("/api/calibration/homography/session").json() == {"active": False}

        gui._robot_state["pose"] = RobotPose(x=0.32, y=0.12, z=0.09)  # 降到物块上方
        resp = client.post("/api/calibration/homography/start", json={"waypoint": SOURCE_AREA_OBS})
        assert resp.status_code == 200
        assert resp.json()["anchor"]["z"] == pytest.approx(0.09)


# ─── 完整会话夹具：testkit 几何 + 自洽假检测（finish/table 全链路可跑） ───
# 机械臂/点位替身复用 calibration_session_testkit 的 FakeRobot/FakeWaypoints
# （#682/#672 期 3 收敛；场景几何由测试侧显式注入，与 test_homography_sweep.py 同式）


class _ConsistentDetection:
    """按当前臂位姿用投影 oracle 生成与生产数学自洽的检测。

    - 标定色（RED）：投影锚定块（固定世界位置，任意臂位姿）；
    - 槽色（非 RED）：在槽底平面铺六个 30mm 方块（固定世界位置）。
    只伪造 I/O，不做掉检注入——低覆盖/掉检场景走公开端点构造（如 exclude
    人工剔除，issue #1127）。
    """

    def __init__(self, robot: FakeRobot, *, block_color: str = EN_RED):
        self._robot = robot
        self._block_color = ZH_TO_EN.get(block_color, block_color)
        slot_centers = [
            (0.42 + 0.085 * i, -0.24)
            for i in range(6)  # 85mm 间距六槽
        ]
        self._slot_squares = {
            en: (center, _SLOT_FLOOR_TOUCH)
            for en, center in zip(ZH_TO_EN.values(), slot_centers)
            if en != self._block_color
        }

    def detect(self, image, color, waypoint, *, policy=None):
        color_en = ZH_TO_EN.get(color, color)
        pose = self._robot.pose
        if color_en == self._block_color:
            # 块位姿经共享可变世界态读取（CarriedBlockRobot 抓放后块随刚体运动，
            # issue #1863 斜角自检）；普通 FakeRobot 无世界态 → 固定场景块
            block_xy = tuple(getattr(self._robot, "block_xy", None) or _BLOCK_XY)
            block_angle = getattr(self._robot, "block_angle_deg", 0.0)
            # table 阶段以源区观察位调检测：块已挪到源区台面（顶 = 台面 + 块高）
            if waypoint == SOURCE_AREA_OBS:
                det = consistent_detection(
                    block_xy, plane_touch_z=_TABLE_TOUCH + _BLOCK_HEIGHT, pose=pose, angle_deg=block_angle
                )
            else:
                det = consistent_detection(block_xy, plane_touch_z=ANCHOR_TOUCH, pose=pose, angle_deg=block_angle)
        elif color_en in self._slot_squares:
            center, plane = self._slot_squares[color_en]
            det = consistent_detection(center, plane_touch_z=plane, pose=pose)
        else:
            return ([], "calibrated")
        return ([det], "calibrated")


@pytest.fixture
def session_app(tmp_path):
    """完整会话 REST 夹具：testkit 几何 + 自洽假检测。

    返回 (client, gui, detection, camera_model_store)——测试经 store 校验发布结果；
    掉检/低覆盖场景经公开端点构造（如 exclude 人工剔除，issue #1127）。
    """
    from unittest.mock import AsyncMock, MagicMock

    from embodied_agent.camera.store import CameraModelStore
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
    from embodied_agent.motion.configuration import MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.motion_hub import MotionControlHub

    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"
    cfg.camera_focal_px = FOCAL
    cfg.camera_tier_raises_m = "0.0,0.05,0.10"
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    cfg.image_dir = str(img_dir)
    # 真实 1280×960 灰度 jpeg：finish 探相机分辨率读它（与 testkit 投影几何一致）
    image_path = str(img_dir / "00_frame.jpeg")
    cv2.imwrite(image_path, np.zeros((960, 1280), dtype=np.uint8))

    # 自检抓放舞步需要携带块物理世界与零 settle（issue #1863；真空时序是生产 I/O 语义）
    cfg.grip_settle_s = 0.0
    cfg.release_settle_s = 0.0
    robot = CarriedBlockRobot(pose=SWEEP_ANCHOR_POSE)
    detection = _ConsistentDetection(robot)

    gui = MagicMock()
    gui.waypoints = FakeWaypoints(mapping=SWEEP_WAYPOINTS)
    gui.motion_hub = MotionControlHub()

    ctx = MagicMock()

    async def fake_capture():
        return image_path

    ctx.vision.capture_task_card = AsyncMock(side_effect=fake_capture)
    gui.get_context = MagicMock(return_value=ctx)
    gui._robot = robot  # 测试注入 seam：异常路径用例经此替换 get_pose（同 _robot_state 先例）

    camera_model_store = CameraModelStore(tmp_path / "camera_model.json")

    router = create_router(
        gui,
        cfg,
        calibration=None,
        camera_model_store=camera_model_store,
        robot=robot,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot,
        ),
        image_dir=str(img_dir),
        detection=detection,
    )

    app = FastAPI()
    app.include_router(router)
    return TestClient(app), gui, detection, camera_model_store


def _start_anchor_sweep_all(client, total: int = 27, shape: str = "grid3x3", grid_step_mm: float = 150.0) -> None:
    """完整会话推进到 review：start（前置记录 anchor，issue #734；#735 序列无 tip）→
    locate 归中定位逐子阶段（4 次检测调用）→ 按游标扫完全部点 → selfcheck 斜角
    自检舞步（issue #1863，干净场景 e=0 直接过）。"""
    assert (
        client.post(
            "/api/calibration/homography/start",
            json={
                "waypoint": TARGET_AREA_OBS,
                "color": EN_RED,
                "grid_step_mm": grid_step_mm,
                "shape": shape,
            },
        ).status_code
        == 200
    )
    for _ in range(10):
        resp = client.post("/api/calibration/homography/step/locate/confirm")
        assert resp.status_code == 200
        if resp.json().get("done"):
            break
    else:
        raise AssertionError("locate 未在预期轮数内完成")
    for _ in range(total):
        assert client.post("/api/calibration/homography/step/sweep/confirm").status_code == 200
    # 斜角自检强制闸（issue #1863）：扫点完成自动跑一次自检舞步（干净场景 e=0 直接过）
    selfcheck = client.post("/api/calibration/homography/step/selfcheck/confirm")
    assert selfcheck.status_code == 200
    assert selfcheck.json()["passed"] is True


class TestFullSessionFlow:
    """完整多高度标定会话 REST 全链路（模块 1：finish 求解 + 直接发布）。"""

    def test_full_session_publishes_model_without_archives(self, session_app):
        """happy path（issue #649 模块 1）：多档扫点 → finish（求解 + 质量闸）→
        直接发布模型，平面存档缺省（None）；槽底/台面由平面标定模块负责。"""
        client, gui, detection, store = session_app

        _start_anchor_sweep_all(client)
        assert client.get("/api/calibration/homography/session").json()["phase"] == "review"

        finish = client.post("/api/calibration/homography/step/review/confirm")
        assert finish.status_code == 200
        data = finish.json()
        assert data["published"] is True
        assert "reprojection_error_px" in data
        # 亚像素恢复（issue #670 期 2 归中场景）：检测中心口径（四角投影均值 vs
        # 中心真投影 ~0.1px 级系统差）主导残差下界，远低于质量闸
        assert data["reprojection_error_px"] < 0.5
        # finish 即发布：模型已落盘、平面存档缺省、会话结束、gate 已释放
        stored = store.load()
        assert stored is not None
        assert stored.plane_archives is None
        assert stored.model.quality.tier_count == 3
        assert client.get("/api/calibration/homography/session").json() == {"active": False}
        assert gui.motion_hub.active is None

    def test_finish_insufficient_tier_points_400(self, session_app):
        """某档确认点不足（<6）→ finish 显式 400，不产模型。"""
        client, _, _, store = session_app
        _start_anchor_sweep_all(client)
        # 复核阶段人工剔除第 2 档（序号 9..17）中的 5 个 → 剩 4 个 < 6
        for index in range(9, 14):
            assert client.post("/api/calibration/homography/exclude", json={"index": index}).status_code == 200
        resp = client.post("/api/calibration/homography/step/review/confirm")
        assert resp.status_code == 400
        assert "确认点不足" in resp.json()["detail"]
        assert store.load() is None

    def test_finish_warns_when_confirmed_ratio_low(self, session_app):
        """质量门：confirmed 占比低（< 67%）→ 覆盖率偏低警告（不阻断）。

        用公开 exclude 端点（review 复核剔除，全局点序号 = 档 × 每档点数 + 档内序号）
        构造部分点不参与确认——旧实现按检测调用序号硬编码掉检（locate/probe 帧数
        恒等式，issue #734/#773），定位/探针策略一变即静默错位（issue #1127）；
        改走业务游标后锁的是质量门本身，与生产内部调用序解耦。
        issue #1811 起形状改 grid4x4（16 点/档）：低占比须与「每档 ≥8 点（分层留出
        验证下限）」共存——旧 grid3x3 剔 3 点/档剩 6 点的构造会被焦距估计闸
        unobservable 拒收，无法再锁「警告不阻断」语义。每档剔 6 点（剩 10）→
        30/48 = 62.5% 触发警告且估计可过，finish 仍发布。
        """
        client, _, _, _ = session_app
        # 4×4 网格外角点达 1.5×步长：100mm 保持与 3×3@150mm 相同的可达边界
        _start_anchor_sweep_all(client, total=48, shape="grid4x4", grid_step_mm=100.0)
        # 复核阶段人工剔除各档点 10..15（全局序号 10..15/26..31/42..47）→ 每档剩 10 点
        for index in (10, 11, 12, 13, 14, 15, 26, 27, 28, 29, 30, 31, 42, 43, 44, 45, 46, 47):
            assert client.post("/api/calibration/homography/exclude", json={"index": index}).status_code == 200

        view = client.get("/api/calibration/homography/session").json()
        assert view["phase"] == "review"
        confirmed = sum(1 for r in view["records"] if r["status"] == "confirmed")
        assert confirmed == 30

        resp = client.post("/api/calibration/homography/step/review/confirm")
        assert resp.status_code == 200
        data = resp.json()
        assert data["point_count"] == 30
        assert any("覆盖率偏低" in w for w in data["warnings"])

    def test_cancel_before_publish_discards_session(self, session_app):
        """扫点中途取消 → 会话丢弃且不发布任何模型。"""
        client, _, _, store = session_app
        assert (
            client.post(
                "/api/calibration/homography/start",
                json={"waypoint": TARGET_AREA_OBS, "grid_step_mm": 150.0},
            ).status_code
            == 200
        )
        for _ in range(10):
            r = client.post("/api/calibration/homography/step/locate/confirm")
            assert r.status_code == 200
            if r.json().get("done"):
                break
        assert client.post("/api/calibration/homography/step/sweep/confirm").status_code == 200

        resp = client.post("/api/calibration/homography/cancel")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "active": False}
        assert client.get("/api/calibration/homography/session").json() == {"active": False}
        assert store.load() is None

    def test_status_reports_distortion_active(self, session_app):
        """status 增 distortion_active（issue #670）：默认 apply=True 且存档畸变非全零 → True；
        未标定时为 False（calibrated 兜底）。"""
        client, _, _, store = session_app
        status = client.get("/api/calibration/homography/status").json()["model"]
        assert status["distortion_active"] is False  # 未标定

        _start_anchor_sweep_all(client)
        client.post("/api/calibration/homography/step/review/confirm")
        status = client.get("/api/calibration/homography/status").json()["model"]
        assert status["calibrated"] is True
        # 合成模型畸变非全零且 config 缺省 apply=True → active
        assert status["distortion_active"] is True
        assert tuple(store.load().model.distortion) != (0.0, 0.0, 0.0, 0.0)

    def test_start_connection_error_releases_hub_activation(self, session_app):
        """issue #1063：start 后半段非会话异常（机械臂 TCP 瞬断 → robot.get_pose 抛
        ConnectionError）后 hub 激活必须释放——否则 30s 宽限内其他模块一律 409。"""
        client, gui, detection, store = session_app
        robot = gui._robot

        async def failing_get_pose():
            raise ConnectionError("机械臂 TCP 瞬断")

        robot.get_pose = failing_get_pose

        # 非会话异常穿透路由层（生产经 FastAPI 泛型异常中间件 → 500；TestClient
        # 默认 raise_server_exceptions=True 直接重抛，语义等价：未被吞成会话错误）
        with pytest.raises(ConnectionError):
            client.post(
                "/api/calibration/homography/start",
                json={"waypoint": TARGET_AREA_OBS, "grid_step_mm": 150.0},
            )
        assert gui.motion_hub.active is None  # 修复后：激活被释放，不再泄漏
        # 30s 宽限内不再全模块互斥：debug 可正常激活
        assert client.post("/api/motion/activate", json={"module": "debug"}).status_code == 200
        assert gui.motion_hub.active == "debug"


class TestLocateTakeoverResume:
    """归中定位接管续跑（#1872）：示教观察位首帧照不到 → 人工找块 → resume_at_current
    从当前位姿重启粗定位（不回示教观察位）。

    检测注入只在示教观察位姿返回空（模拟块出画）；若实现错误地回示教位续跑，
    后续帧会继续空检 400——"照不到"fake 本身就是回位回归的 oracle。
    """

    def test_resume_from_current_after_first_frame_miss(self, session_app):
        client, gui, detection, _store = session_app
        robot = gui._robot
        obs = SWEEP_WAYPOINTS[TARGET_AREA_OBS]
        orig_detect = detection.detect

        def detect_or_miss(image, color, waypoint, *, policy=None):
            pose = robot.pose
            if waypoint == TARGET_AREA_OBS and abs(pose.x - obs.x) < 1e-9 and abs(pose.y - obs.y) < 1e-9:
                return ([], "calibrated")
            return orig_detect(image, color, waypoint, policy=policy)

        detection.detect = detect_or_miss

        assert (
            client.post(
                "/api/calibration/homography/start",
                json={"waypoint": TARGET_AREA_OBS, "color": EN_RED, "grid_step_mm": 150.0},
            ).status_code
            == 200
        )
        # 首帧：回示教观察位 → 照不到 → 400 显式报错（既有失败语义不变）
        resp = client.post("/api/calibration/homography/step/locate/confirm")
        assert resp.status_code == 400
        assert "归中定位未检测到" in resp.json()["detail"]

        # 人工接管找块：点动到示教位附近（块入画）——resume 后从这里重启
        user_pose = RobotPose(obs.x + 0.03, obs.y + 0.02, obs.z, *obs.quaternion)
        robot.pose = user_pose
        moves_before = len(robot.moves)

        # 接管续跑：不回示教位，当前位姿直接作为粗定位首帧基准
        resp = client.post("/api/calibration/homography/step/locate/confirm", json={"resume_at_current": True})
        assert resp.status_code == 200
        assert resp.json()["locate_stage"] == "offset_x"
        assert len(robot.moves) == moves_before  # 续跑帧零移动：未回示教观察位

        # 后续子阶段正常推进到归中完成；偏移帧以续跑锚为基准（粗定位固定 40mm X 偏移）
        for _ in range(10):
            resp = client.post("/api/calibration/homography/step/locate/confirm")
            assert resp.status_code == 200
            if resp.json().get("done"):
                break
        else:
            raise AssertionError("接管续跑后 locate 未在预期轮数内完成")
        offset_frame = RobotPose(user_pose.x + 0.04, user_pose.y, user_pose.z, *user_pose.quaternion)
        assert any(m.x == pytest.approx(offset_frame.x) and m.y == pytest.approx(offset_frame.y) for m in robot.moves)
        # 归中完成后扫点可从该基准继续（续跑产出的 sweep_base 有效）
        assert client.post("/api/calibration/homography/step/sweep/confirm").status_code == 200


# ─── 平面标定 REST（issue #649 模块 2：槽底 + 台面多拍聚合） ───


class _PlaneConsistentDetection:
    """平面标定 REST 用自洽假检测：阶段 A（TARGET）六槽印刷 / 阶段 B（SOURCE）块顶。"""

    def __init__(self, robot):
        self._robot = robot
        self.calls = 0
        self.block_on_table = True
        self.slot_centers = {en: (0.42 + 0.085 * i, -0.24) for i, en in enumerate(ZH_TO_EN.values())}

    def detect(self, image, color, waypoint, *, policy=None):
        self.calls += 1
        color_en = ZH_TO_EN.get(color, color)
        pose = self._robot.pose
        if waypoint == SOURCE_AREA_OBS:
            block_top = _TABLE_TOUCH + _BLOCK_HEIGHT if self.block_on_table else ANCHOR_TOUCH
            return ([consistent_detection(_BLOCK_XY, plane_touch_z=block_top, pose=pose)], "calibrated")
        return (
            [consistent_detection(self.slot_centers[color_en], plane_touch_z=_SLOT_FLOOR_TOUCH, pose=pose)],
            "calibrated",
        )


@pytest.fixture
def plane_app(tmp_path):
    """平面标定 REST 夹具：已发布相机模型（平面存档缺省）+ 平面语义自洽假检测。

    返回 (client, gui, detection, store, robot)。
    """
    from unittest.mock import AsyncMock, MagicMock

    from camera_model_testkit import synthetic_model  # noqa: F401

    from embodied_agent.camera.store import CameraModelStore
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
    from embodied_agent.motion.configuration import MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.motion_hub import MotionControlHub

    cfg = AppConfig(_env_file=None)
    cfg.vision_backend = "opencv"
    img_dir = tmp_path / "images"
    img_dir.mkdir()
    image_path = str(img_dir / "00_frame.jpeg")
    cv2.imwrite(image_path, np.zeros((960, 1280), dtype=np.uint8))

    robot = FakeRobot(pose=SWEEP_ANCHOR_POSE)
    detection = _PlaneConsistentDetection(robot)

    gui = MagicMock()
    gui.waypoints = FakeWaypoints(mapping=SWEEP_WAYPOINTS)
    gui.motion_hub = MotionControlHub()

    ctx = MagicMock()

    async def fake_capture():
        return image_path

    ctx.vision.capture_task_card = AsyncMock(side_effect=fake_capture)
    gui.get_context = MagicMock(return_value=ctx)

    camera_model_store = CameraModelStore(tmp_path / "camera_model.json")
    # 模块 1 已发布模型、平面存档缺省
    camera_model_store.publish(synthetic_model(), plane_archives=None)

    router = create_router(
        gui,
        cfg,
        calibration=None,
        camera_model_store=camera_model_store,
        robot=robot,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot,
        ),
        image_dir=str(img_dir),
        detection=detection,
    )

    app = FastAPI()
    app.include_router(router)
    return TestClient(app), gui, detection, camera_model_store, robot


class TestPlaneCalibrationAPI:
    """平面标定 REST 端点（模块 2）。"""

    def test_status_and_start_require_published_model(self, plane_app):
        """session 初始 active=False；模型未发布时 start 明确 400「请先完成相机模型标定」。"""
        client, gui, detection, store, robot = plane_app
        # 先删掉模型，验证前置校验
        assert store.discard() is True
        resp = client.post("/api/calibration/plane/start", json={"color": EN_RED})
        assert resp.status_code == 400
        assert "请先完成相机模型标定" in resp.json()["detail"]
        assert client.get("/api/calibration/plane/session").json() == {"active": False}

    def test_full_plane_session_via_rest(self, plane_app):
        """REST 全链路（全触摸链，issue #660/#661；#672 期 3 序列引擎形态）：start →
        slot 步 capture（六槽交叉校验）→ 盘面触摸 → 缺省 confirm（盘面确认）→ table 步
        块顶触摸 → 缺省 confirm（台面确认，写平面存档）。"""
        client, gui, detection, store, robot = plane_app

        resp = client.post("/api/calibration/plane/start", json={"color": EN_RED})
        assert resp.status_code == 200
        assert resp.json()["phase"] == "slot"
        assert gui.motion_hub.active == "plane"

        # slot 步：一帧六槽全检（交叉校验）
        resp = client.post("/api/calibration/plane/step/slot/confirm", json={"action": "capture"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["phase"] == "slot"
        assert data["done"] is False
        # 槽色严格六色（#1812：TRAY_COLORS_EN，青/粉/棕无槽位不入槽检测）
        assert all(data["slot_counts"].get(c, 0) == 1 for c in TRAY_COLORS_EN)

        # slot 步：盘面触摸（存档来源）
        robot.pose = RobotPose(0.45, -0.2, _SLOT_FLOOR_TOUCH, *flange_pose().quaternion)
        resp = client.post("/api/calibration/plane/step/slot/confirm", json={"action": "touch"})
        assert resp.status_code == 200
        assert resp.json()["slot_touch_count"] == 1

        # slot 步：缺省 confirm = 盘面确认（进入 table 步）
        resp = client.post("/api/calibration/plane/step/slot/confirm")
        assert resp.status_code == 200
        data = resp.json()
        assert data["phase"] == "table"
        assert data["slot_floor_touch_z"] == pytest.approx(_SLOT_FLOOR_TOUCH, abs=1e-9)

        # table 步：操作员把臂移到源区、点动轻触块顶后记录触摸
        robot.pose = RobotPose(_BLOCK_XY[0], _BLOCK_XY[1], _TABLE_TOUCH + _BLOCK_HEIGHT, *flange_pose().quaternion)
        resp = client.post("/api/calibration/plane/step/table/confirm", json={"action": "touch"})
        assert resp.status_code == 200
        assert resp.json()["table_touch_count"] == 1

        # table 步：缺省 confirm = 台面确认并发布
        resp = client.post("/api/calibration/plane/step/table/confirm")
        assert resp.status_code == 200
        data = resp.json()
        assert data["published"] is True
        assert data["table_touch_z"] == pytest.approx(_TABLE_TOUCH, abs=1e-9)
        assert gui.motion_hub.active is None  # 发布后释放 hub 激活

        stored = store.load()
        assert stored is not None
        assert stored.plane_archives is not None
        assert stored.plane_archives.table_touch_z == pytest.approx(_TABLE_TOUCH, abs=1e-9)

        # status 展示平面已标定
        status = client.get("/api/calibration/homography/status").json()["model"]
        assert status["plane_calibrated"] is True
        assert status["plane_archives"]["slot_floor_touch_z"] == pytest.approx(_SLOT_FLOOR_TOUCH, abs=1e-3)

    def test_plane_cancel_releases_hub(self, plane_app):
        client, gui, detection, store, robot = plane_app
        assert client.post("/api/calibration/plane/start", json={"color": EN_RED}).status_code == 200
        assert gui.motion_hub.active == "plane"
        resp = client.post("/api/calibration/plane/cancel")
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "active": False}
        assert client.get("/api/calibration/plane/session").json() == {"active": False}
        assert gui.motion_hub.active is None
        assert store.load().plane_archives is None  # 取消不写存档

    def test_plane_jog_validation(self, plane_app):
        """轴限制守卫在服务内（仅 x/y/z，旋转不提供）：统一通道透传 400（issue #667 期 4c）。"""
        client, gui, detection, store, robot = plane_app
        assert client.post("/api/calibration/plane/start", json={"color": EN_RED}).status_code == 200
        assert (
            client.post(
                "/api/motion/jog",
                json={"module": "plane", "axis": "roll", "direction": 1, "translation_step_mm": 1.0},
            ).status_code
            == 400
        )

    def test_step_payload_type_errors_are_400_not_500(self, plane_app):
        """步骤载荷类型校验（issue #704 子项 2）：grid_sweep 的 index 非 int 等畸形
        载荷在类型层拦截为 400（原先原始 dict 穿透到服务内比较 TypeError → 500）；
        词表外 action 同层 400。"""
        client, gui, detection, store, robot = plane_app
        assert client.post("/api/calibration/plane/start", json={"color": EN_RED}).status_code == 200
        resp = client.post("/api/calibration/plane/step/slot/confirm", json={"action": "grid_sweep", "index": "3"})
        assert resp.status_code == 400
        assert "步骤载荷不合法" in resp.json()["detail"]
        resp = client.post("/api/calibration/plane/step/slot/confirm", json={"action": "nudge"})
        assert resp.status_code == 400
        # 未知字段同样 400（拼写错误不静默忽略）
        assert client.post("/api/calibration/plane/step/slot/confirm", json={"typo": 1}).status_code == 400

    def test_plane_start_io_error_releases_hub_activation(self, plane_app):
        """issue #1063（同型）：plane start 后半段非会话异常（store.load IO 错）后
        hub 激活必须释放，否则 30s 宽限内其他模块一律 409。"""
        client, gui, detection, store, robot = plane_app

        def failing_load():
            raise OSError("配置文件读取失败")

        store.load = failing_load

        with pytest.raises(OSError):
            client.post("/api/calibration/plane/start", json={"color": EN_RED})
        assert gui.motion_hub.active is None  # 修复后：激活被释放
        assert client.post("/api/motion/activate", json={"module": "debug"}).status_code == 200
