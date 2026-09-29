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
- ``discard_model``：False = 重标路径——store 保留上一轮发布模型，locate 有
  模型分支走 #1942 锚定对心（粗贴由生产代码重贴到模型块心）；True（默认）=
  首标口径（discard 后 locate 走无模型 3 点粗定位）。

返回 dict 含标定产物（指纹/点数/重投影）+ 误差分析锚点（e_actual 实测贴偏、
anchor_after_locate_mm 对心后会话锚偏差（#1942 生产路径读数）、solved_e 自检解、
world_offset 发布值）。
"""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from types import SimpleNamespace

from linked_rig_testkit import SUCTION_REST_LENGTH

from embodied_agent.calibration.homography.errors import HomographySessionError
from embodied_agent.calibration.homography.grid_shapes import resolve_shape
from embodied_agent.calibration.homography.reachability import max_grid_step_mm
from embodied_agent.calibration.homography.sweep import HomographySweepService
from embodied_agent.calibration.plane.service import PlaneCalibrationService
from embodied_agent.motion.configuration import MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import TARGET_AREA_OBS
from simulator.world.entities import PLATE_THICKNESS, BlockColor
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT

# locate 归中推进防御上限；sweep 扫点推进上限（done 语义回归时给清晰错误）
_LOCATE_MAX_ROUNDS = 20
_SWEEP_MAX_ROUNDS = 27 * 2

# rig 锚触默认贴偏（基系米）：锚触正上首帧块像贴底缘（TCP 挂装物理必然，锚触
# 正上时与块摆位无关）——贴偏让块像内移保首帧检出（检出容忍线实测 v≈1956 检出
# / v≈2002 不检出，4.2mm ≈ 内移 46px）。场景注入 anchor_e_m 时应在调用侧扣除
# 本偏移（scenarios._e_inject），保证 e_actual 回到场景设计档
RIG_ANCHOR_BIAS = (-0.004, -0.0014)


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
    discard_model: bool = True,
) -> dict:
    """按生产执行序回放 BJ1 完整标定链；失败路径 cancel 会话后原样重抛。"""
    tmp_path.mkdir(parents=True, exist_ok=True)
    blocks = {block.color: block for block in rig.world.blocks}
    # 2026-09-29 重基线：标定锚块改青（28mm 无对应槽漆——绿在板上时绿槽漆
    # 同框触发首帧同色唯一性拒绝；青无槽漆零干扰，标定数学与色无关）
    green = blocks[BlockColor.CYAN]
    # 块位姿取物理真值（block_pose = 引擎 body 原点 = 几何中心，含 settle）；
    # Block.z 登记值与 settle 后物理底不保证同步，断言/锚高都用物理读数。
    # 2026-09-30：锚块摆台面中部（托盘/源区连线中点——27 扫点模型对两区近似
    # 内插，消除板心时代源区远外推 10.15mm 偏差），前置断言改台面口径
    green_pose = rig.world.block_pose(green)
    cyan_bottom = green_pose.z - green.height / 2.0

    assert abs(cyan_bottom) <= 0.002, (
        f"bj1 标定前置失败：青块底高 {cyan_bottom:.4f} 不在台面范围 ±0.002（台面中部摆位口径）"
    )
    # 标定回放段关腕灯（rig 侧世界态，场景段保持开灯）：仿真腕灯在归中偏移帧
    # 位姿下对绿块顶面打出高光带（V~232/S~14），碎裂绿窗轮廓致四边形检测零命中
    # ——2026-09-28 探针实证（关灯后同位姿完整检出 67k px）。真机同流程带灯通过
    # （09-27 上午实机 27 点全绿），系仿真眩光渲染比真机烈的已知分叉，赛后开票
    # 2026-09-29 重基线终局：仍关灯（近距腕灯高光带把绿块洗白 S~14，哑光贴纸
    # 后依然复现）；关灯后暗帧 V≈37 靠引导档案窗（V 覆盖 14~114，色相族种子
    # ±25 余量保证）命中——不再依赖默认阈值。
    rig.world.toolhead.light_on = False
    for name in ("bj1-tg-down-up", "bj1-tg", "bj1-obj-up", TARGET_AREA_OBS):
        pose = rig.waypoints.get(name)
        assert pose is not None, f"runtime 点位缺失: {name}"
        _record(recorder, "command_pose", _pose_fingerprint(name, pose))

    stored_before = await asyncio.to_thread(rig.store.load)
    assert stored_before is not None, "rig 启动合成基线模型缺失"
    _record(recorder, "baseline_model", f"rig 启动合成基线 fingerprint={stored_before.fingerprint[:16]}…")

    # discard_model=True 对齐「生产首次标定（无历史模型）」语义（discard 后
    # locate 走无模型 3 点粗定位）；False = 重标路径（模型保留，locate 有模型
    # 分支走 #1942 锚定对心——粗贴由生产代码重贴到模型解算块心）
    if discard_model:
        discarded = await asyncio.to_thread(rig.store.discard)
        _record(recorder, "baseline_discarded", f"discard={discarded}（首标口径：locate 走无模型粗定位）")
    else:
        _record(recorder, "baseline_kept", "模型保留（重标口径：locate 走 #1942 锚定对心）")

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
        # 操作员动作 1：吸盘粗贴标定块顶（板上绿块顶接触位）。z 沿用示教触摸高度
        # 语义，姿态同示教族。锚定 XY 两种来源：
        #   a) anchor_e_m：注入贴偏（模拟眼控极限，分析场景用）；
        #   b) 默认：真值块心（对齐原回放口径）。
        # 重标口径（discard_model=False）下粗贴即可——locate 有模型分支会按
        # #1942 锚定对心重贴到模型解算块心并更新会话锚。
        anchor_ref = rig.waypoints.get("bj1-tg-down-up")
        # 2026-09-29 重基线：锚 = 杯对块心（生产语义——斜角自检的吸附拾取依赖
        # 杯压在块上；曾试"相机轴对块心"合成锚，locate 首帧居中但拾取落空）。
        # 首帧块心贴图像短轴边缘是 TCP 挂装横向偏移的物理必然（真机余量 ~4px），
        # rig 侧靠锚块换青（无同色槽漆）保首帧唯一性，边缘 13px 裁切赌角点门。
        # 2026-09-30：锚偏置 4.2mm（首帧检出所需最小值）——实测检出容忍线在
        # 块像 v≈1956（4.2mm 偏置，检出）与 v≈2002（零偏置，不检出）之间；更大
        # 偏置（9mm）曾致自检 tip 距块心 12.9mm > 吸附窗 9.5mm，但那是无模型
        # 首标路径的会话锚=手贴锚传递（扫点网格随锚平移 → 模型世界系偏 → 解算
        # 偏）；重标口径（discard_model=False）下 locate 先走 #1942 锚定对心把锚
        # 重贴到解算块心正上，偏置不再进扫点/自检——自检 tip 距块心只剩解算
        # 偏差（<9.5mm 吸附窗）
        _bias = RIG_ANCHOR_BIAS
        # 锚触 z = 青块顶 + 杯静止长。块顶 = block_pose().z（几何中心）+ 半高
        # （block_pose 返回引擎 body 原点=中心，2026-09-30 探针实证：误用
        # 「中心+全高」多算 8mm → 自检 work_z 杯尖悬空块顶 7.9mm、弹簧零压缩、
        # 引擎零接触 → GRIP 永不吸附；压深到块顶 0.3mm 即吸附成功）。
        # anchor["z"] 在模型侧仅作差分基准（t = dz − (plane_touch_z − anchor_touch_z)），
        # 绝对值变化不影响求解列，唯一消费绝对值的是 selfcheck work_z 下探。
        anchor_touch_z = green_pose.z + green.height / 2.0 + SUCTION_REST_LENGTH
        await rig.robot_service.move_to(
            RobotPose(
                x=green_pose.x + anchor_e_m[0] + _bias[0],
                y=green_pose.y + anchor_e_m[1] + _bias[1],
                z=anchor_touch_z,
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
        # 2026-09-29 rig：步长上限 55→25——偏移帧步长 ~460px 会把贴 v 轴边缘的锚块
        # 推出画面（TCP 挂装横向偏移的物理必然）；细网格标定精度无损
        grid_step_mm = min(math.floor(max_step_mm), 25.0)
        _record(recorder, "grid_step_resolved", f"方形步长 {grid_step_mm}mm（min(可达性 {max_step_mm:.0f}, 帧内 55)）")

        started = await sweep.start(
            waypoint=TARGET_AREA_OBS,
            color="cyan",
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
        # #1942 锚定对心读数：locate 后会话锚 vs 真值块心（重标口径下 = 对心落点）
        anchor_after = sweep.session_view()["anchor"]
        anchor_after_locate_mm = (
            (anchor_after["x"] - green_pose.x) * 1000.0,
            (anchor_after["y"] - green_pose.y) * 1000.0,
        )
        _record(
            recorder,
            "anchor_after_locate",
            f"对心后会话锚偏差 ({anchor_after_locate_mm[0]:+.2f},{anchor_after_locate_mm[1]:+.2f})mm"
            f"（手贴实测 ({e_actual[0]:+.2f},{e_actual[1]:+.2f})mm）",
        )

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
        rig.world.toolhead.light_on = True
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

    published = await plane.publish(
        block_height_mm=DEFAULT_BLOCK_HEIGHT * 1000.0, slot_height_mm=PLATE_THICKNESS * 1000.0
    )
    assert published.get("published") is True, f"plane 未发布: {published}"

    stored_after = await asyncio.to_thread(rig.store.load)
    assert stored_after is not None and stored_after.plane_archives is not None, "发布后模型/平面档案缺失"
    rig.world.toolhead.light_on = True  # 场景段恢复开灯（回放段关灯见函数头注释）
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
        "anchor_after_locate_mm": anchor_after_locate_mm,
        "solved_e_mm": solved_e_mm,
        "world_offset_mm": [round(value, 3) for value in stored_after.model.world_offset_mm],
    }
