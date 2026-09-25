# SPDX-License-Identifier: Apache-2.0
"""BJ1 完整 homography + plane 标定驱动（自 tests/embodied_agent/e2e
calibration_replay.py 迁出并参数化，2026-09-25）。

把「模块 1 相机模型标定（locate → 三档扫点 → 求解发布）+ 模块 2 平面标定
（#1878 测量输入制）」整链在**生产服务对象**上回放一遍：真实
HomographySweepService/PlaneCalibrationService + rig 的真实机械臂/视觉/渲染，
fake 仅操作员动作（贴块/移块由验证侧代劳——SimWorld 公开写入口）。

参数化（验证分析用，默认值 = 原回放口径）：

- ``anchor_e_m``：贴块对心误差注入（基系米）——模拟实机「眼控极限」锚定偏差
  （§3.4 的 e 源头；R2 轮实测操作员习惯偏差 (−0.64,+1.11)mm）。默认 (0,0)。
- ``selfcheck``：#1863 斜角自检强制闸走 confirm（默认）或 skip（模拟实机
  快速会话跳过——e 未修正即发布，用于暴露 e×旋转误差）。
- ``anchor_center_by_model``：老模型对心（重标生产路径，零安装假设）——贴块
  前用已发布模型把 green 块像素换世界坐标，法兰直落块心（治本方案的实验臂；
  前提 = store 里有上一轮自检修正过的模型，chain rig 构建时已发布）。

返回 dict 含标定产物（指纹/点数/重投影）+ 误差分析锚点（e_actual 实测贴偏、
solved_e 自检解、world_offset 发布值）。
"""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from types import SimpleNamespace

import cv2

from embodied_agent.calibration.homography.capture_utils import detect_frame, select_calibration_detection
from embodied_agent.calibration.homography.errors import HomographySessionError
from embodied_agent.calibration.homography.grid_shapes import resolve_shape
from embodied_agent.calibration.homography.reachability import max_grid_step_mm
from embodied_agent.calibration.homography.sweep import HomographySweepService
from embodied_agent.calibration.plane.service import PlaneCalibrationService
from embodied_agent.camera.store import effective_camera_model
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import TARGET_AREA_OBS
from simulator.world.entities import BlockColor

# locate 归中推进防御上限；sweep 扫点推进上限（done 语义回归时给清晰错误）
_LOCATE_MAX_ROUNDS = 20
_SWEEP_MAX_ROUNDS = 27 * 2

# 前置守卫：绿块（标定块）须在托盘板上（板上底高 ≈0.006 板厚）
_PLATE_BOTTOM_RANGE = (0.004, 0.008)


def _record(recorder, action: str, data: str) -> None:
    recorder.log("calibration_replay", action, data)


def _pose_fingerprint(name: str, pose) -> str:
    return f"{name}(x={pose.x:.4f}, y={pose.y:.4f}, z={pose.z:.4f}, qw={pose.qw:.4f})"


async def run_calibration(
    rig,
    *,
    tmp_path: Path,
    recorder,
    anchor_e_m: tuple[float, float] = (0.0, 0.0),
    selfcheck: bool = True,
    anchor_center_by_model: bool = False,
) -> dict:
    """按生产执行序回放 BJ1 完整标定链；失败路径 cancel 会话后原样重抛。"""
    tmp_path.mkdir(parents=True, exist_ok=True)
    blocks = {block.color: block for block in rig.world.blocks}
    green = blocks[BlockColor.GREEN]

    assert _PLATE_BOTTOM_RANGE[0] <= green.z <= _PLATE_BOTTOM_RANGE[1], (
        f"bj1 标定前置失败：绿块底高 {green.z:.4f} 不在板上范围 {_PLATE_BOTTOM_RANGE}"
    )
    for name in ("bj1-tg-down-up", "bj1-tg", "bj1-obj-up", TARGET_AREA_OBS):
        pose = rig.waypoints.get(name)
        assert pose is not None, f"runtime 点位缺失: {name}"
        _record(recorder, "command_pose", _pose_fingerprint(name, pose))

    stored_before = await asyncio.to_thread(rig.store.load)
    assert stored_before is not None, "rig 启动合成基线模型缺失"
    _record(recorder, "baseline_model", f"rig 启动合成基线 fingerprint={stored_before.fingerprint[:16]}…")

    # 老模型对心（重标生产路径，零安装假设）：贴块前先留取已发布模型引用——
    # discard 后 store 为空，但模型对象可直接把块像素换世界坐标
    center_model = None
    if anchor_center_by_model:
        center_model = effective_camera_model(stored_before, distortion_apply=True).model
        _record(recorder, "anchor_center_model", f"老模型对心启用（fingerprint={stored_before.fingerprint[:16]}…）")

    # 对齐「生产首次标定（无历史模型）」语义：discard 后 locate 走无模型
    # 3 点粗定位 + 像素雅可比解归中
    discarded = await asyncio.to_thread(rig.store.discard)
    _record(recorder, "baseline_discarded", f"discard={discarded}（对齐生产首次标定：locate 走无模型粗定位）")

    calibration_context = SimpleNamespace(vision=rig.vision)
    motion_manager = MotionManager(
        MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"), rig.robot_service
    )
    common = dict(
        robot=rig.robot_service,
        waypoints=rig.waypoints,
        get_context=lambda: calibration_context,
        detection=rig.backend.detection,
        config=rig.config,
        motion=motion_manager,
        logger=recorder,
        camera_model_store=rig.store,
    )
    sweep = HomographySweepService(**common)
    plane = PlaneCalibrationService(camera_model_store=common["camera_model_store"], logger=common["logger"])

    solved_e_mm = None
    try:
        # 操作员动作 1：吸盘贴标定块顶（板上绿块顶接触位）。z 沿用示教触摸高度
        # 语义，姿态同示教族。锚定 XY 三种来源：
        #   a) anchor_center_by_model：老模型对心（重标生产路径，零安装假设）——
        #      观察位拍一帧检 green，模型 transform 换世界坐标，法兰直落块心；
        #   b) anchor_e_m：注入贴偏（模拟眼控极限，分析场景用）；
        #   c) 默认：真值块心（对齐原回放口径）。
        anchor_ref = rig.waypoints.get("bj1-tg-down-up")
        green_pose = rig.world.block_pose(green)
        if center_model is not None:
            obs = rig.waypoints.get(TARGET_AREA_OBS)
            await rig.robot_service.move_to(obs)
            obs_pose = await rig.robot_service.get_pose()
            frame = await rig.vision.capture_task_card()
            image = await asyncio.to_thread(cv2.imread, frame)
            detections, _status = await detect_frame(
                rig.backend.detection, image, "green", TARGET_AREA_OBS, vision_backend=rig.config.vision_backend
            )
            assert detections, "老模型对心帧未检出 green 色块"
            det = select_calibration_detection(
                detections, image_size=(int(image.shape[1]), int(image.shape[0])), stage="老模型对心"
            )
            world_x_mm, world_y_mm = center_model.transform(
                det["center_u"], det["center_v"], capture_pose=obs_pose, plane_touch_z=anchor_ref.z
            )
            await rig.robot_service.move_to(
                RobotPose(
                    x=world_x_mm / 1000.0,
                    y=world_y_mm / 1000.0,
                    z=anchor_ref.z,
                    qw=anchor_ref.qw,
                    qx=anchor_ref.qx,
                    qy=anchor_ref.qy,
                    qz=anchor_ref.qz,
                )
            )
        else:
            await rig.robot_service.move_to(
                RobotPose(
                    x=green_pose.x + anchor_e_m[0],
                    y=green_pose.y + anchor_e_m[1],
                    z=anchor_ref.z,
                    qw=anchor_ref.qw,
                    qx=anchor_ref.qx,
                    qy=anchor_ref.qy,
                    qz=anchor_ref.qz,
                )
            )
        anchor_pose = await rig.robot_service.get_pose()
        e_actual = ((anchor_pose.x - green_pose.x) * 1000.0, (anchor_pose.y - green_pose.y) * 1000.0)
        _record(
            recorder,
            "anchor_touch_pose",
            f"实测法兰 {_pose_fingerprint('flange', anchor_pose)}"
            f"（注入贴偏 {anchor_e_m[0] * 1000:+.2f}/{anchor_e_m[1] * 1000:+.2f}mm，"
            f"实测贴偏 ({e_actual[0]:+.2f},{e_actual[1]:+.2f})mm）",
        )

        # 扫点步长：min(可达性上限, 帧内上限)——生产错误信息指引的手填路径
        max_step_mm = max_grid_step_mm(
            rig.waypoints.get(TARGET_AREA_OBS),
            anchor_pose.z,
            grid_step_mm=100.0,
            raises_m=(0.0, 0.05, 0.10),
            shape=resolve_shape("grid3x3"),
        )
        assert max_step_mm is not None, "target obs 自身越出 AUBO 工作半径——示教点位异常"
        grid_step_mm = min(math.floor(max_step_mm), 55.0)
        _record(recorder, "grid_step_resolved", f"方形步长 {grid_step_mm}mm（min(可达性 {max_step_mm:.0f}, 帧内 55)）")

        started = await sweep.start(
            waypoint=TARGET_AREA_OBS,
            color="green",
            grid_step_mm=grid_step_mm,
            force=True,
            shape_name="grid3x3",
            grid_step_y_mm=grid_step_mm,
        )
        assert started["raises_m"] == [0.0, 0.05, 0.10], f"三档配置异常: {started['raises_m']}"
        assert started["total_points"] == 27, f"扫点总数异常: {started['total_points']}"
        _record(recorder, "homography_start", f"anchor={started['anchor']} raises={started['raises_m']}")

        for round_index in range(_LOCATE_MAX_ROUNDS):
            located = await sweep.confirm_step("locate")
            if located.get("done"):
                break
        else:
            raise AssertionError(f"locate 推进超限（{_LOCATE_MAX_ROUNDS} 轮未收敛）")

        for _ in range(_SWEEP_MAX_ROUNDS):
            scanned = await sweep.confirm_step("sweep")
            if scanned["done"]:
                break
        else:
            raise AssertionError("sweep 推进超限（54 轮未到 done）")

        if selfcheck:
            selfchecked = await sweep.confirm_step("selfcheck")
            assert selfchecked.get("passed") is True, f"selfcheck 未通过: {selfchecked}"
            solved_e_mm = selfchecked.get("solved_e_mm")
            _record(recorder, "selfcheck", f"passed={selfchecked['passed']} solved_e_mm={solved_e_mm}")
        else:
            skipped = await sweep.skip_step("selfcheck")
            assert skipped.get("skipped") is True
            _record(recorder, "selfcheck_skipped", "自检跳过（e 未修正即发布——暴露 e×旋转误差）")

        finished = await sweep.confirm_step("review")
        assert finished.get("published") is True, f"review 未发布: {finished}"
        _record(
            recorder,
            "homography_finish",
            f"fingerprint={finished['fingerprint'][:16]}… points={finished['point_count']} "
            f"reproj={finished['reprojection_error_px']}px tier={finished['tier_consistency_px']}px "
            f"distortion_gated={finished['distortion_gated']}",
        )
    except HomographySessionError:
        await sweep.cancel()
        _record(recorder, "homography_cancelled", "会话错误已取消（不进入 plane）")
        raise

    # 操作员动作 2：模拟移块（SimWorld 公开写入口；紫→簇旁空位、绿→台上空位）
    purple = blocks[BlockColor.PURPLE]
    wb = rig.world.workbench
    wcos, wsin = math.cos(wb.yaw), math.sin(wb.yaw)
    table_poses = [rig.world.block_pose(b) for b in rig.world.blocks if b is not green and b is not purple]
    cluster_local = (
        sum(wcos * (p.x - wb.x) + wsin * (p.y - wb.y) for p in table_poses) / len(table_poses),
        sum(-wsin * (p.x - wb.x) + wcos * (p.y - wb.y) for p in table_poses) / len(table_poses),
    )
    rig.world.set_block_pose(purple, cluster_local[0] - 0.153, cluster_local[1] - 0.047, 0.2)
    rig.world.set_block_pose(green, cluster_local[0] + 0.05, cluster_local[1] + 0.063, 0.1)

    published = await plane.publish(block_height_mm=30.0, slot_height_mm=6.0)
    assert published.get("published") is True, f"plane 未发布: {published}"

    stored_after = await asyncio.to_thread(rig.store.load)
    assert stored_after is not None and stored_after.plane_archives is not None, "发布后模型/平面档案缺失"
    return {
        "model_fingerprint": finished["fingerprint"],
        "old_fingerprint": stored_before.fingerprint,
        "point_count": finished["point_count"],
        "reprojection_error_px": finished["reprojection_error_px"],
        "tier_consistency_px": finished["tier_consistency_px"],
        "warnings": tuple(finished["warnings"]),
        "plane_fingerprint": published["fingerprint"],
        "slot_floor_touch_z": published["slot_floor_touch_z"],
        "block_height_m": published["block_height_m"],
        "table_touch_z": published["table_touch_z"],
        "anchor_pose_z": anchor_pose.z,
        "grid_step_mm": grid_step_mm,
        "e_actual_mm": e_actual,
        "solved_e_mm": solved_e_mm,
        "world_offset_mm": [round(value, 3) for value in stored_after.model.world_offset_mm],
    }
