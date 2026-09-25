# SPDX-License-Identifier: Apache-2.0
"""Review 修复：标定真实检测 + async to_thread + 全局相机模型位移吸收接入（#590）。

旧「拍照位姿位移需超闸拦截 / z 取层 anchor_z / ΔZ 5mm 闸」语义随单层体系退役：
新模型精确吸收 XY/高度平移，只留朝向闸（≤1°）；z 为逐检测估高的块顶接触高度。
"""

from __future__ import annotations

import asyncio

import numpy as np
import pytest

from robot_protocol.pose import RobotPose

cv2 = pytest.importorskip("cv2")

from camera_model_testkit import ANCHOR_TOUCH, consistent_detection, flange_pose  # noqa: E402
from color_testkit import EN_CYAN, EN_RED  # noqa: E402

from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402


def make_backend(tmp_path):
    """装配带合成全局相机模型的真实 OpenCV 后端（隔离真实颜色档案）。"""
    from camera_model_testkit import build_backend

    from embodied_agent.vision.opencv.color_profile import ColorProfileStore

    _store, backend, _archives = build_backend(
        tmp_path,
        image_dir=str(tmp_path),
        color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
    )
    return backend


def write_consistent_block(tmp_path, world_xy, *, plane_touch_z=ANCHOR_TOUCH, pose=None):
    """在合成投影角点处绘制 30mm 红色方块（与全局相机模型自洽）。"""
    det = consistent_detection(world_xy, plane_touch_z=plane_touch_z, pose=pose or flange_pose())
    img = np.zeros((960, 1280, 3), dtype=np.uint8)
    img[:] = (40, 40, 40)
    box = np.array([(px[0], px[1]) for px in det["corners_px"]], dtype=np.int32)
    cv2.fillPoly(img, [box], (0, 0, 220))
    path = tmp_path / "00_test.jpeg"
    cv2.imwrite(str(path), img)
    return str(path)


class TestDetectUsesToThread:
    """detect() 内 CPU 密集操作不阻塞事件循环。"""

    @pytest.mark.asyncio
    async def test_detect_does_not_block_loop(self, tmp_path):
        """detect 执行期间事件循环仍能处理其他协程。

        #1131 假绿修复：旧断言 loop_responsive 恒真——gather 保证 check_loop 最终
        必被执行，与 detect 是否让权无关。改为排序断言：锁「detect 完成前 check_loop
        已被调度执行」。detect 链路首个真实让权点是 to_thread(detect_sync)（无
        vm_client 时 _capture_once 无 await）；只要 CPU 工作仍下放线程池，check_loop
        必然在 detect 挂起期间被调度；一旦退回同步调用，detect 零让权跑到完成、
        detect_done 先置位，本断言即红。
        """
        write_consistent_block(tmp_path, (0.42, -0.28))
        backend = make_backend(tmp_path)

        # 并发：detect + 一个让权协程，锁排序而非墙钟
        detect_done = False
        checked_while_detect_pending = False

        async def detect_tracked():
            nonlocal detect_done
            results = await backend.detect(EN_RED, "obs", flange_pose())
            detect_done = True
            return results

        async def check_loop():
            nonlocal checked_while_detect_pending
            # 检查放在 sleep(0) 之前：detect 挂起期间本协程首次被调度即置位，
            # 不依赖 check_loop 恢复与 to_thread 完成之间的调度时序
            if not detect_done:
                checked_while_detect_pending = True
            await asyncio.sleep(0)

        results, _ = await asyncio.gather(detect_tracked(), check_loop())
        assert len(results) == 1
        assert checked_while_detect_pending


class TestDetectAbsorbsDisplacement:
    """detect() 对拍照位姿位移的语义（#590）：XY/高度平移被模型精确吸收。"""

    @pytest.mark.asyncio
    async def test_detect_absorbs_pose_displacement(self, tmp_path):
        """同一世界块分别从基准位姿与平移位姿成像 → 解算同一世界位置。"""
        world_xy = (0.42, -0.28)
        ref = flange_pose()
        shifted = RobotPose(ref.x + 0.05, ref.y - 0.03, ref.z + 0.02, *ref.quaternion)

        write_consistent_block(tmp_path, world_xy, pose=ref)
        backend = make_backend(tmp_path)
        obj = (await backend.detect(EN_RED, "obs", ref))[0]
        assert abs(obj.x - world_xy[0]) < 0.005
        assert abs(obj.y - world_xy[1]) < 0.005

        write_consistent_block(tmp_path, world_xy, pose=shifted)
        obj = (await backend.detect(EN_RED, "obs", shifted))[0]
        assert abs(obj.x - world_xy[0]) < 0.005
        assert abs(obj.y - world_xy[1]) < 0.005

    @pytest.mark.asyncio
    async def test_evidence_records_both_poses_and_xy_displacement(self, tmp_path):
        write_consistent_block(tmp_path, (0.42, -0.28))
        backend = make_backend(tmp_path)

        ref = flange_pose()
        pose = RobotPose(ref.x + 0.05, ref.y, ref.z, *ref.quaternion)
        batch = await backend.detect_with_evidence(EN_RED, "obs", pose)
        # 模型基准位姿（store 往返后四元数归一化，坐标不变）
        assert batch.calibration_pose.x == pytest.approx(ref.x)
        assert batch.calibration_pose.y == pytest.approx(ref.y)
        assert batch.capture_pose == pose
        assert batch.displacement_xy_m == pytest.approx((0.05, 0.0))

    @pytest.mark.asyncio
    async def test_rotation_over_tolerance_stops(self, tmp_path):
        """朝向超出闸值（>1°）→ 停，不猜（ADR 0014 观测 RZ 锁定）。"""
        import math

        from embodied_agent.vision.opencv.backend import ObservationPoseMismatchError
        from robot_protocol.pose import quaternion_angle_deg, quaternion_multiply, rpy_to_quaternion

        write_consistent_block(tmp_path, (0.42, -0.28))
        backend = make_backend(tmp_path)
        ref = flange_pose()
        # 基准朝向绕 Z 转 2°（rpy_to_quaternion 用弧度）
        rotated = RobotPose(
            ref.x,
            ref.y,
            ref.z,
            *quaternion_multiply(rpy_to_quaternion(0.0, 0.0, math.radians(2.0)), ref.quaternion),
        )
        assert quaternion_angle_deg(rotated.quaternion, ref.quaternion) == pytest.approx(2.0, abs=1e-4)

        with pytest.raises(ObservationPoseMismatchError) as caught:
            await backend.detect(EN_RED, "obs", rotated)
        assert caught.value.rotation_deg == pytest.approx(2.0, abs=1e-4)

    @pytest.mark.asyncio
    async def test_height_displacement_absorbed_not_gated(self, tmp_path):
        """#590：ΔZ 高度闸已删除——同朝向、不同 Z 拍照不报错，解算保持。"""
        write_consistent_block(tmp_path, (0.42, -0.28))
        backend = make_backend(tmp_path)
        ref = flange_pose()
        raised = RobotPose(ref.x, ref.y, ref.z + 0.006, *ref.quaternion)
        results = await backend.detect(EN_RED, "obs", raised)
        assert len(results) == 1


class TestDetectReturnsPlaneZ:
    """detect 返回的 z = 逐检测估高的块顶接触高度（#590，旧 anchor_z 语义退役）。"""

    @pytest.mark.asyncio
    async def test_z_is_block_plane_touch_z(self, tmp_path):
        # 隔离检测器噪声：直接喂 oracle 角点（估高数学在 camera_model 单测已覆盖），
        # 锁定「后端返回的 z 即该检测的块顶接触高度」这一后端语义。
        from camera_model_testkit import build_backend

        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore

        det = consistent_detection((0.42, -0.28), plane_touch_z=ANCHOR_TOUCH, pose=flange_pose())
        cv2.imwrite(str(tmp_path / "00_test.jpeg"), np.zeros((960, 1280, 3), dtype=np.uint8))

        store, _b, _archives = build_backend(
            tmp_path,
            image_dir=str(tmp_path),
            color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
        )

        class _StubDetectBackend(OpenCVDetectBackend):
            def detect_sync(self, path, color, waypoint=None):
                return [det]

        backend = _StubDetectBackend(store, stored=store.load(), image_dir=str(tmp_path))

        results = await backend.detect(EN_RED, "obs", flange_pose())
        assert len(results) == 1
        # 30mm 块逐检测估高：z ≈ 该平面接触高度（oracle 角点，亚毫米级）
        assert results[0].z == pytest.approx(ANCHOR_TOUCH, abs=1e-3)


class TestDetectPerColorEdge:
    """总评审修复（#1812）：面积估高按色取顶面边长——青/粉/棕 28mm 不用 30mm 口径。

    旧路径用配置单值 30mm 估高，28mm 源块系统性偏高约 7%；本测试喂 oracle 角点
    （28mm 青块投影），锁定按色取值后 z 仍恢复该平面接触高度。
    """

    @pytest.mark.asyncio
    async def test_cyan_28mm_block_estimated_with_28mm(self, tmp_path):
        from camera_model_testkit import build_backend

        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore

        # 28mm 青块在 plane_touch_z=ANCHOR_TOUCH 处的 oracle 检测（面积 = 28mm 投影）
        det = consistent_detection((0.42, -0.28), plane_touch_z=ANCHOR_TOUCH, pose=flange_pose(), size_mm=28.0)
        cv2.imwrite(str(tmp_path / "00_test.jpeg"), np.zeros((960, 1280, 3), dtype=np.uint8))

        store, _b, _archives = build_backend(
            tmp_path,
            image_dir=str(tmp_path),
            color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
        )

        class _StubDetectBackend(OpenCVDetectBackend):
            def detect_sync(self, path, color, waypoint=None):
                return [det]

        backend = _StubDetectBackend(store, stored=store.load(), image_dir=str(tmp_path))

        results = await backend.detect(EN_CYAN, "obs", flange_pose())
        assert len(results) == 1
        # 按色 28mm 估高：z ≈ 该平面接触高度（若误用 30mm 口径会偏高约 7%，远超 1mm 容差）
        assert results[0].z == pytest.approx(ANCHOR_TOUCH, abs=1e-3)


class TestCalibrationRealDetection:
    """标定 confirm 端点使用真实像素检测。"""

    def test_confirm_stores_real_pixel_coords(self, tmp_path):
        """sweep 后标定会话中的像素坐标来自实际检测，非硬编码。

        issue #734/#735：anchor 前置 start 记录（序列无 tip），流程为 start → locate
        归中 → sweep。locate 需检测像素随臂位姿变化（粗定位解雅可比），故按当前臂位姿经
        投影 oracle 渲染红块（与生产解算数学自洽，不复刻公式，tests/AGENTS.md 纪律）。
        """
        from unittest.mock import AsyncMock, MagicMock

        from camera_model_testkit import CUP_OFFSET, project
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from embodied_agent.camera.store import CameraModelStore
        from embodied_agent.config import AppConfig
        from embodied_agent.gui.routes import create_router
        from embodied_agent.motion.configuration import MotionConfigurationRepository
        from embodied_agent.motion.executor import MotionManager
        from embodied_agent.vision.opencv.color_profile import ColorProfileStore
        from embodied_agent.vision.opencv.detection_service import DetectionService

        cfg = AppConfig(_env_file=None)
        gui = MagicMock()
        gui.waypoints = MagicMock()
        # issue #734：观察位取「标定块在画面中心」的位姿（光学轴过块顶物理点）——块世界
        # xy 固定在 anchor (0.32,0.12)、z 保持 0.15（anchor z=0.09 校验链沿用）；否则
        # locate 粗定位 offset 帧会把块推出画面下缘，雅可比归中不收敛
        obs_pose = RobotPose(x=0.181, y=0.096, z=0.15)
        gui.waypoints.get = MagicMock(return_value=obs_pose)

        # 真实 1280×960 图：capture 按当前臂位姿渲染红块，真实 DetectionService 检测
        img_dir = tmp_path / "images"
        img_dir.mkdir()
        latest = {"path": None, "u": None, "v": None}  # 记录最近一帧渲染的块中心

        def write_block(u, v):
            img = np.zeros((960, 1280, 3), dtype=np.uint8)
            img[:] = (40, 40, 40)
            box = cv2.boxPoints(((u, v), (60, 60), 0)).astype(np.int32)
            cv2.fillPoly(img, [box], (0, 0, 220))
            path = str(img_dir / "00_frame.jpeg")
            cv2.imwrite(path, img)
            return path

        # mock context（homography/sweep 需要 ctx.vision.capture_task_card）
        ctx = MagicMock()

        # 状态驱动 robot：move_to 更新当前位姿，get_pose 读回（anchor 预备位 z 低于
        # 观察位 0.06，过 issue #190 前置校验）
        robot_state = {"pose": RobotPose(x=0.32, y=0.12, z=0.09)}

        async def fake_capture():
            p = robot_state["pose"]
            bw = np.array([[0.32, 0.12, 0.09 - CUP_OFFSET]])
            u, v = project(bw, (p.x, p.y, p.z))[0]
            u = float(np.clip(u, 30, 1250))
            v = float(np.clip(v, 30, 930))
            latest["u"], latest["v"] = u, v
            latest["path"] = write_block(u, v)
            return latest["path"]

        ctx.vision.capture_task_card = AsyncMock(side_effect=fake_capture)
        gui.get_context = MagicMock(return_value=ctx)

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
        robot.move_line_to = AsyncMock(side_effect=fake_move_to)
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
            # 隔离机器上的真实颜色档案（runtime_config 现场采样数据）：
            # 合成图色块面积/HSV 不在现场档案窗内，档案优先策略会检不出；
            # 本测试的原意是"无档案走默认阈值"，故注入空档案目录。
            detection=DetectionService(color_profiles=ColorProfileStore(base_dir=tmp_path / "profiles")),
        )
        app = FastAPI()
        app.include_router(router)
        client = TestClient(app)

        # 开始标定（issue #735 序列无 tip）→ locate 归中（issue #734）→ 扫第一个点
        resp = client.post("/api/calibration/homography/start", json={"waypoint": SOURCE_AREA_OBS})
        assert resp.status_code == 200
        for _ in range(10):
            resp = client.post("/api/calibration/homography/step/locate/confirm")
            assert resp.status_code == 200
            if resp.json().get("done"):
                break
        else:
            raise AssertionError("locate 未在预期轮数内完成")

        # sweep 应检测图像中的红色块——像素来自该帧实际渲染位置（真实检测，非硬编码）
        resp = client.post("/api/calibration/homography/step/sweep/confirm")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "confirmed"
        assert abs(data["pixel_xy"][0] - latest["u"]) < 10
        assert abs(data["pixel_xy"][1] - latest["v"]) < 10
