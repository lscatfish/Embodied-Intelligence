# SPDX-License-Identifier: Apache-2.0
"""BJ1 完整 homography + plane 标定回放驱动（#1853，issue 定稿执行序）。

把「模块 1 相机模型标定（locate → 三档扫点 → 求解发布）+ 模块 2 平面标定
（#1878 测量输入制：块高/槽高输入 → 平面存档发布）」整链在生产服务对象上
回放一遍：真实
HomographySweepService/PlaneCalibrationService + rig 的真实机械臂/视觉/渲染，
fake 仅操作员动作（贴块/移块由测试侧代劳——SimWorld 公开写入口）。发布产物
（相机模型 + PlaneArchives）覆盖 rig 启动时的合成基线，供 #1851 下游解算消费。

标定会话检测链不走姿态守卫（SweepPointScanner/Locator/plane collector 经
capture_utils.detect_frame → DetectionService 纯像素 + 档案，主代理 #1853
核实事实 2）：拍照经 get_context().vision.capture_task_card()。

运动墙钟：rig 的 time_scale=100 压缩 + 调用方 config 四挡 FAST（只 speed_gear，
不动 settle——标定链不吸放，settle=0 会改变接触误差语义）。
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from embodied_agent.calibration.homography.errors import HomographySessionError
from embodied_agent.calibration.homography.grid_shapes import resolve_shape
from embodied_agent.calibration.homography.reachability import max_grid_step_mm
from embodied_agent.calibration.homography.sweep import HomographySweepService
from embodied_agent.calibration.plane.service import PlaneCalibrationService
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import TARGET_AREA_OBS
from simulator.world.entities import BlockColor

if TYPE_CHECKING:
    from linked_rig_testkit import LinkedRig
    from trace_recorder import TraceRecorder

# locate 归中推进防御上限（子阶段 obs/offset_x/offset_y/recheck + 复检最多 2 轮，
# 正常路径 2~4 次 confirm；超限 = 复检不收敛等异常，不该静默循环）
# locate 归中推进轮数上限（超限 raise，失败信号早于墙钟超时）
_LOCATE_MAX_ROUNDS = 20
# sweep 扫点推进上限（Standards 评审 P2-7：与 locate 对称的防御——生产侧 27 点
# 有限序列 + 票面 27 点断言之外，done 语义回归时给清晰 AssertionError 而非只
# 靠 pytest timeout 兜底；×2 余量容纳重试型推进）
_SWEEP_MAX_ROUNDS = 27 * 2

# 前置守卫：绿块（标定块）须在托盘板上（#1850 修正数据口径：板上底高 ≈0.006 板厚）
_PLATE_BOTTOM_RANGE = (0.004, 0.008)


@dataclass(frozen=True)
class CalibrationReplayResult:
    """标定回放产物（数值断言与诊断消费；指纹对 = 发布前后模型指纹）。"""

    # homography 段（模块 1）
    model_fingerprint: str  # 发布后 store.load().fingerprint
    old_fingerprint: str  # rig 启动合成基线（发布前 store.load().fingerprint）
    point_count: int  # confirmed 点数（期望 27）
    reprojection_error_px: float
    tier_consistency_px: float
    warnings: tuple[str, ...]
    # plane 段（模块 2，#1878 测量输入制）
    plane_fingerprint: str  # PlaneArchives 发布指纹
    slot_floor_touch_z: float  # anchor − 块高（期望 ≈0.066，记录自然误差）
    block_height_m: float  # 输入块高（0.030）
    table_touch_z: float  # 盘面 − 槽高（期望 ≈0.060±自然误差）
    # 诊断（不进断言，交付报告消费）
    anchor_pose_z: float  # goto bj1-tg-down-up 后实际法兰 z（接触自然误差可见）


def _record(recorder: TraceRecorder, action: str, data: str) -> None:
    recorder.log("calibration_replay", action, data)


def _pose_fingerprint(name: str, pose) -> str:
    """命令/实测位姿留痕指纹（z 取 4 位小数，主代理 #1853 口径）。"""
    return f"{name}(x={pose.x:.4f}, y={pose.y:.4f}, z={pose.z:.4f}, qw={pose.qw:.4f})"


def _build_services(
    rig: LinkedRig, tmp_path: Path, recorder: TraceRecorder
) -> tuple[HomographySweepService, PlaneCalibrationService]:
    """构造两会话服务（issue 契约构造；get_context 只暴露 vision.capture_task_card）。"""
    calibration_context = SimpleNamespace(vision=rig.vision)
    motion_manager = MotionManager(
        MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
        rig.robot_service,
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
    return (
        HomographySweepService(**common),
        PlaneCalibrationService(camera_model_store=common["camera_model_store"], logger=common["logger"]),
    )


async def replay_bj1_calibration(rig: LinkedRig, *, tmp_path: Path, recorder: TraceRecorder) -> CalibrationReplayResult:
    """按 issue 定稿执行序回放 BJ1 完整标定链（详见模块 docstring）。

    失败路径：两会话任一步抛域错误 → cancel 会话 → record 阶段 → 原样重抛
    （不进入下一段，不留悬挂会话）。扫点失败点原样记录（skipped/excluded 是
    生产语义，不重试伪装）。
    """
    blocks = {block.color: block for block in rig.world.blocks}
    green = blocks[BlockColor.GREEN]

    # ── 前置断言：标定块（绿）在托盘板上（anchor 语义根基，#1850 口径） ──
    assert _PLATE_BOTTOM_RANGE[0] <= green.z <= _PLATE_BOTTOM_RANGE[1], (
        f"bj1 标定前置失败：绿块底高 {green.z:.4f} 不在板上范围 {_PLATE_BOTTOM_RANGE}"
    )
    for name in ("bj1-tg-down-up", "bj1-tg", "bj1-obj-up", TARGET_AREA_OBS):
        pose = rig.waypoints.get(name)
        assert pose is not None, f"runtime 点位缺失: {name}"
        _record(recorder, "command_pose", _pose_fingerprint(name, pose))

    stored_before = await asyncio.to_thread(rig.store.load)
    assert stored_before is not None, "rig 启动合成基线模型缺失"
    old_fingerprint = stored_before.fingerprint
    _record(recorder, "baseline_model", f"rig 启动合成基线 fingerprint={old_fingerprint[:16]}…")

    # 对齐「生产首次标定（无历史模型）」语义（#1853 首跑实测修正）：合成基线以
    # FLANGE_DOWN（capture_home）为 reference_pose，示教姿态相对它绕工具轴 ≈−90°
    # ——locate 有模型路径的 transform/centered_capture_pose 在该姿态差下轴向错位、
    # 归中移错方向致复检出视野。discard 后 locate 走无模型 3 点粗定位 + 像素雅可比
    # 解归中（对任意安装转角正确），标定链路检测均为纯像素（不碰模型解算），
    # 模块 1 finish 发布后 store/backend 经订阅通知恢复。
    discarded = await asyncio.to_thread(rig.store.discard)
    _record(recorder, "baseline_discarded", f"discard={discarded}（对齐生产首次标定：locate 走无模型粗定位）")

    sweep, plane = _build_services(rig, tmp_path, recorder)

    # ── 模块 1：homography（locate → 三档扫点 → 求解发布） ──
    try:
        # 操作员动作 1：吸盘贴标定块顶（板上绿块顶接触位）。bj1-tg-down-up 是
        # 9/18 示教的陈旧触摸位——真机挪桌重教 + rig 重锚后绿块已随托盘组移位，
        # anchor 必须贴着当前真实块顶（anchor 的世界系就是模型锚系，贴空处会把
        # 全部模型世界坐标平移出 400mm 级偏移，自检 e 机制超出设计域）；z 沿用
        # 示教触摸高度语义（板 + 块顶 + 吸盘静止长度，重锚不动 z），姿态同示教族
        anchor_ref = rig.waypoints.get("bj1-tg-down-up")
        green_pose = rig.world.block_pose(green)
        await rig.robot_service.move_to(
            RobotPose(
                x=green_pose.x,
                y=green_pose.y,
                z=anchor_ref.z,
                qw=anchor_ref.qw,
                qx=anchor_ref.qx,
                qy=anchor_ref.qy,
                qz=anchor_ref.qz,
            )
        )
        anchor_pose = await rig.robot_service.get_pose()
        commanded_z = anchor_ref.z
        _record(
            recorder,
            "anchor_touch_pose",
            f"实测法兰 {_pose_fingerprint('flange', anchor_pose)}"
            f"（命令 bj1-tg-down-up z={commanded_z:.4f}，接触自然误差 {anchor_pose.z - commanded_z:+.4f}m）",
        )

        # 扫点步长：min(可达性上限, FOV 帧内上限)——两道硬约束的交集：
        # 1) 可达性：真机挪桌重教后 target obs 距基座较远，自动「铺满视野」步长
        #    （47.9° 实机 FOV 下 X77/Y126mm）最远点 0.8932m 超工作半径 0.8865m，
        #    生产预检拒绝并指引手填（max_grid_step_mm 同一数学，上限 ≈68mm）；
        # 2) 帧内：47.9° FOV + 15° 倾斜（#1882 场景）下 68mm 步长的远侧角点出帧
        #    （每档仅 7 点 < 留出验证 8 点闸，焦距估计 unobservable）——55mm 方阵
        #    （±55+15mm 块半 = ±70mm，帧 v 半宽 ~92mm@0.31m）全点帧内。
        # 这是生产错误信息指引的手填路径，非绕过闸；倾斜场景（#1882）可达性由
        # 重锚承担：布局锚到视轴落点，归中落点回到示教位附近。
        max_step_mm = max_grid_step_mm(
            rig.waypoints.get(TARGET_AREA_OBS),
            anchor_pose.z,
            grid_step_mm=100.0,
            raises_m=(0.0, 0.05, 0.10),
            shape=resolve_shape("grid3x3"),
        )
        assert max_step_mm is not None, "target obs 自身越出 AUBO 工作半径——示教点位异常"
        grid_step_mm = min(math.floor(max_step_mm), 55.0)
        _record(
            recorder,
            "grid_step_resolved",
            f"方形步长 {grid_step_mm}mm（min(可达性 {max_step_mm:.0f}, 帧内 55)，#1904 实机 FOV 口径）",
        )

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

        # locate 归中（复检通过返回 done=True）
        for round_index in range(_LOCATE_MAX_ROUNDS):
            located = await sweep.confirm_step("locate")
            _record(
                recorder,
                "locate_round",
                f"#{round_index + 1} stage={located.get('locate_stage')} done={located.get('done')}",
            )
            if located.get("done"):
                break
        else:
            raise AssertionError(
                f"locate 推进超限（{_LOCATE_MAX_ROUNDS} 轮未收敛）: 最后 stage={located.get('locate_stage')}"
            )

        # 三档扫点（grid3x3 × 3 = 27 点；第 27 点 done=True 推进 review）
        sweep_results: list[dict] = []
        for _ in range(_SWEEP_MAX_ROUNDS):
            scanned = await sweep.confirm_step("sweep")
            sweep_results.append(scanned)
            _record(
                recorder,
                "sweep_point",
                f"index={scanned['index']} tier={scanned['tier_index']} status={scanned['status']}"
                + (f"（{scanned['fail_reason']}）" if scanned["status"] != "confirmed" else ""),
            )
            if scanned["done"]:
                break
        else:
            raise AssertionError(
                f"sweep 推进超限（{_SWEEP_MAX_ROUNDS} 轮未到 done）: 已收 {len(sweep_results)} 点，"
                f"最后 index={sweep_results[-1]['index']} status={sweep_results[-1]['status']}"
            )
        _record(
            recorder,
            "sweep_summary",
            f"共 {len(sweep_results)} 点，confirmed {sum(1 for r in sweep_results if r['status'] == 'confirmed')}",
        )

        # 斜角自检（#1863 强制闸，扫点完成后自动段）：干净场景 e≈0 直接过——
        # 抓放舞步用会话锚数据与归中观察位（均随重锚几何），不依赖陈旧示教点位
        selfchecked = await sweep.confirm_step("selfcheck")
        assert selfchecked.get("passed") is True, f"selfcheck 未通过: {selfchecked}"
        _record(
            recorder,
            "selfcheck",
            f"passed={selfchecked['passed']} solved_e_mm={selfchecked.get('solved_e_mm')}",
        )

        # review（无载荷 = finish 求解发布；质量门/焦距估计闸在内部把关）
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

    # ── 操作员动作 2：模拟移块（SimWorld 公开写入口） ──
    # 紫块（板上）→ 源区台面空位（避开其余块 ≥ 半边和+2mm、避开卡/板）；
    # 绿块 → 源区台上空位（簇心 + 局部偏移 (+0.05, +0.063)，原档案位形——保持下游几何不动）。
    purple = blocks[BlockColor.PURPLE]
    _record(
        recorder, "move_block_before", f"purple {rig.world.block_pose(purple)} / green {rig.world.block_pose(green)}"
    )
    # 目标位随活世界推导（真机挪桌重教后 bj1-* 陈旧示教点不再贴块/贴盘）：
    # 偏移量保持原档案位形相对源区簇心的取值（紫→簇旁空位、绿→台上空位）
    wb = rig.world.workbench
    wcos, wsin = math.cos(wb.yaw), math.sin(wb.yaw)
    # 块簇心取基系（Block.x/y 是台面局部系，基系经 block_pose 公开换算）
    table_poses = [rig.world.block_pose(b) for b in rig.world.blocks if b is not green and b is not purple]
    cluster_local = (
        sum(wcos * (p.x - wb.x) + wsin * (p.y - wb.y) for p in table_poses) / len(table_poses),
        sum(-wsin * (p.x - wb.x) + wcos * (p.y - wb.y) for p in table_poses) / len(table_poses),
    )
    rig.world.set_block_pose(purple, cluster_local[0] - 0.153, cluster_local[1] - 0.047, 0.2)
    rig.world.set_block_pose(green, cluster_local[0] + 0.05, cluster_local[1] + 0.063, 0.1)
    _record(
        recorder, "move_block_after", f"purple {rig.world.block_pose(purple)} / green {rig.world.block_pose(green)}"
    )

    # ── 模块 2：plane（#1878 测量输入制：块高/槽高输入一步发布，触摸会话退役） ──
    # 场景几何：块高 30mm（托盘六色块），槽高 = 盘面相对台面 +6mm（板厚 0.006）
    published = await plane.publish(block_height_mm=30.0, slot_height_mm=6.0)
    assert published.get("published") is True, f"plane 未发布: {published}"
    _record(
        recorder,
        "plane_published",
        f"slot_floor_touch_z={published['slot_floor_touch_z']:.4f} "
        f"table_touch_z={published['table_touch_z']:.4f} fingerprint={published['fingerprint'][:16]}…",
    )

    # ── 终态：发布后模型 + 平面档案（#1851 下游消费入口） ──
    stored_after = await asyncio.to_thread(rig.store.load)
    assert stored_after is not None, "发布后模型缺失"
    assert stored_after.plane_archives is not None, "发布后平面档案缺失"
    _record(
        recorder,
        "final_store",
        f"model fingerprint={stored_after.fingerprint[:16]}… plane_archives={stored_after.plane_archives}",
    )

    return CalibrationReplayResult(
        model_fingerprint=finished["fingerprint"],
        old_fingerprint=old_fingerprint,
        point_count=finished["point_count"],
        reprojection_error_px=finished["reprojection_error_px"],
        tier_consistency_px=finished["tier_consistency_px"],
        warnings=tuple(finished["warnings"]),
        plane_fingerprint=published["fingerprint"],
        slot_floor_touch_z=published["slot_floor_touch_z"],
        block_height_m=published["block_height_m"],
        table_touch_z=published["table_touch_z"],
        anchor_pose_z=anchor_pose.z,
    )
