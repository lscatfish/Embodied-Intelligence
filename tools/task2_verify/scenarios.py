# SPDX-License-Identifier: Apache-2.0
"""任务二验证场景集（2026-09-25，自 e2e pytest 场景矩阵迁出 + 标定误差分析场景）。

两类场景，全部按构造布局/状态在实机数据 rig 上跑**真实业务管线**：

- **任务链 S 系列 + F1**（原 test_task2_sim_chain 场景矩阵，断言口径不变）：
  S0 基线 / S1a 建图前托盘 45° / S1b 步间托盘 +45°（judge）/ S2 块各异 rz /
  S3 三槽可见跨帧拼板 / S4 两槽可见诚实中止 / S5 同色消歧 / S6 小角度角落槽
  复检 / F1 总决赛九块单叠放（orchestrator 全链）。
- **标定链 CAL 系列**（e×旋转误差归因，§3.4）：每场景全新标定（贴块误差注入
  × 自检开关）+ 六块 ±45° 任务，逐步落点误差 + e×旋转预测对照——暴露
  「跳过自检的快速会话继承贴块误差」这一业务问题，不做任何修正/兜底。

场景失败 = 业务问题暴露：记录诊断后继续跑其余场景（honest 报告，非门禁）。
"""

from __future__ import annotations

import json
import math
import shutil
from dataclasses import replace
from pathlib import Path

import cv2
from analysis import e_rotation_pred_mm, placement_rows, summarize_rows
from calibration_flow import run_calibration
from harness import (
    _ANGLE_TOLERANCE_DEG,
    ASSEMBLY_1_1,
    S5_FIVE_STEPS,
    SIX_PLUS_ZERO,
    _assert_block_detection_async,
    _assert_card_honest,
    _assert_partial_visibility,
    _assert_placed_accuracy,
    _assert_slot_detection_async,
    _assert_slot_grid_truth,
    _base_to_local,
    _block_corners_visible,
    _block_top_frame_margins,
    _camera_xy,
    _completed,
    _decoy_block_pose,
    _load_assembly_json,
    _load_report,
    _reset_scene,
    _reset_scene_nine,
    _tray_local_at,
    _visible_slot_colors,
    _waypoint_pose,
    reset_calib_scene,
    run_card,
    run_card_partial,
    wait_until,
)
from judge_actions import JudgeAction
from step_testkit import drive_orchestrator

from embodied_agent.agent.state import AgentState
from robot_protocol.colors import to_en, to_zh
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS
from simulator.render.camera import VirtualCamera
from simulator.world.entities import SLOT_COLORS, BlockColor, BlockState
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT

# R2 轮（2026-09-25 实测）拟合的操作员习惯贴偏：‖e‖=1.28mm
E_R2_M = (-0.64 / 1000.0, 1.11 / 1000.0)
# 文档口径眼控极限（§3.4：触摸点偏离块真心 3~5mm）的 3mm 档
E_EYEBALL_3MM_M = (2.1 / 1000.0, 2.1 / 1000.0)

# CAL 系列任务场景：六块 ±45°（就近对正后腕部旋转 δ=±45°，均匀强暴露）
_ROT45_DEG = {
    BlockColor.RED: 45.0,
    BlockColor.ORANGE: -45.0,
    BlockColor.YELLOW: 45.0,
    BlockColor.GREEN: -45.0,
    BlockColor.BLUE: 45.0,
    BlockColor.PURPLE: -45.0,
}

# 复合矩阵任务几何：S3 局部可见偏移 + 5° 小角度（拍照不全 × 步间托盘扰动叠加）
_MATRIX_TRAY_OFFSET = (-0.060, 0.105)
_MATRIX_TRAY_YAW_DEG = 5.0
# 用户口径：人眼可察觉误差阈值（评委目测判分红线，2026-09-25 裁决）
_VISIBLE_ERR_MM = 0.8


def _attach_rows(res, world, outcomes, *, tag: str) -> None:
    """逐步落点误差进结果（完成步 mm / 未完成步诚实原因）。"""
    rows = placement_rows(world, outcomes)
    stat = summarize_rows(rows)
    res.detail["steps"] = rows
    res.summary.append(
        f"{tag}: 完成 {stat['completed']}/{stat['total']}，"
        f"落点误差均值 {stat['err_mean_mm']}mm / 最大 {stat['err_max_mm']}mm"
    )


# ═══ 任务链场景 ═══


async def s0_baseline(ns, res) -> None:
    """S0 基线：真实挂载点位端到端六块全成；检测精度（find_tray/find_block vs
    世界真值 xy/rz）+ 放置三自由度准确性。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    _assert_slot_grid_truth(world)
    await _assert_slot_detection_async(ns)
    await _assert_block_detection_async(ns)
    outcomes, report = await run_card(ns, "s0_baseline", SIX_PLUS_ZERO)
    _assert_card_honest(ns, outcomes, world, "S0")
    for step in outcomes:
        assert step.image_evidence, f"seq={step.seq} 无图像证据"
    _attach_rows(res, world, outcomes, tag="S0")


async def s1a_tray_rotation_before_mapping(ns, res) -> None:
    """S1a：托盘旋转在建图前（yaw=45°）——建图记录旋转后槽角，六块装配全成；
    放置 rz 对正旋转槽角（#1892）。"""
    _reset_scene(ns, tray_yaw_deg=45.0, block_rz_deg=None)
    world = ns.rig.world
    _assert_slot_grid_truth(world)
    outcomes, report = await run_card(ns, "s1a_rot_before_mapping", SIX_PLUS_ZERO)
    _assert_card_honest(ns, outcomes, world, "S1a")
    _attach_rows(res, world, outcomes, tag="S1a")


async def s1b_tray_rotation_judge_between_steps(ns, res) -> None:
    """S1b：托盘步间旋转（judge 在 seq=1 前将托盘 +45°）——FRAME_ANGLE_JUMP 触发
    → 全板观测跟随。旋转必须在建图后（建图先记录 0° 框角 → 旋转触发跳变）。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    tx, ty, tyaw = _tray_local_at(ns, (0.0, 0.0), 45.0)
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    outcomes, report = await run_card(ns, "s1b_rot_judge", SIX_PLUS_ZERO, judge=judge)
    assert math.isclose(math.degrees(world.tray.yaw), 45.0, abs_tol=1e-6), "托盘未旋转到位（judge 未生效）"
    _assert_card_honest(ns, outcomes, world, "S1b")
    _attach_rows(res, world, outcomes, tag="S1b")


async def s2_block_rotation(ns, res) -> None:
    """S2：六块各异 rz（0/10/25/44/−15/30°）——find_block 角度检出 vs 世界真值 +
    放置落定对正槽角（#1923 检测缺陷下角度断言可能如实失败——暴露即记录）。"""
    rz = {
        BlockColor.RED: 0.0,
        BlockColor.ORANGE: 10.0,
        BlockColor.YELLOW: 25.0,
        BlockColor.GREEN: 44.0,
        BlockColor.BLUE: -15.0,
        BlockColor.PURPLE: 30.0,
    }
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=rz)
    world = ns.rig.world
    await ns.rig.robot_service.goto_waypoint(SOURCE_AREA_OBS)
    pose = await ns.rig.robot_service.get_pose()
    for color in SLOT_COLORS:
        zh = to_zh(color.value)
        block = await ns.ctx.vision.find_block(zh, pose, waypoint=SOURCE_AREA_OBS)
        assert block is not None, f"{zh} 块未检出（角度精度）"
        diff = abs(block.angle - rz[color])
        deviation = min(diff, 90.0 - diff)
        assert deviation <= _ANGLE_TOLERANCE_DEG, (
            f"{zh} 块检出角 {block.angle:.2f}° vs 真值 {rz[color]:.2f}°（偏差 {deviation:.2f}°）"
        )
    outcomes, report = await run_card(ns, "s2_block_rotation", SIX_PLUS_ZERO)
    _assert_card_honest(ns, outcomes, world, "S2")
    _attach_rows(res, world, outcomes, tag="S2")


async def s3_three_slots_visible(ns, res) -> None:
    """S3：建图后托盘移到偏移 (0, +0.110)（yaw=+5°）——主位仅见 row1 三槽（跨帧
    拼板恢复）；隐藏槽跨 wide 位搜索恢复、可见槽 POSITION_DEVIATION 跟随。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    # 2026-09-25 相机实机化（#1936 安装 dy 108mm/rx −3.2°）后重锁：旧偏移 (−0.060,+0.120)
    # 主位第 4 槽出帧缘（3 槽）——网格扫描取 main=4/wide=6 的就近位（devlog 同日）
    tray_base = _tray_local_at(ns, (-0.060, 0.105), 0.0)
    _assert_partial_visibility(ns, tray_base, expected_main=4, expected_wide=6)
    tx, ty, tyaw = tray_base
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    outcomes, report = await run_card(ns, "s3_three_slots", SIX_PLUS_ZERO, judge=judge)
    _assert_card_honest(ns, outcomes, world, "S3")
    _attach_rows(res, world, outcomes, tag="S3")


async def s4_two_slots_visible(ns, res) -> None:
    """S4：建图后托盘移到偏移 (−0.150, 0)——主位仅见 BLUE/PURPLE（相邻短基线
    诚实拒算）；RED/GREEN 双站不可见诚实 TRAY_NOT_FOUND；ORANGE/YELLOW 跨帧
    恢复。断言：可恢复槽完成或诚实中止 + 安全不变量（无任何块落错槽）。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    tray_base = _tray_local_at(ns, (-0.150, 0.0), 0.0)
    _assert_partial_visibility(ns, tray_base, expected_main=2, expected_wide=4)
    tx, ty, tyaw = tray_base
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    outcomes, halted = await run_card_partial(ns, "s4_two_slots", SIX_PLUS_ZERO, judge=judge)
    _assert_placed_accuracy(
        world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"}, only=_completed(outcomes)
    )
    honest = {"tray_not_found", "tray_pose_uncertain", "placement_failed", "sequence_error_before_pick"}
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, (
                f"seq={outcome.seq} {outcome.source_color}→{outcome.target_color} 中止原因 {outcome.reason} 非诚实集合"
            )
    if halted is not None:
        seq, src, tgt, exc = halted
        assert "携带状态无法确认" in str(exc), f"seq={seq} 中止原因非携带无法确认: {exc!r}"
        res.summary.append(f"S4 诚实中止于 seq={seq} {src}→{tgt}（携带状态无法确认）")
    completed = _completed(outcomes)
    for zh in ("黄", "橙"):
        if zh not in completed:
            assert all(o.target_color != zh or o.status == "completed" for o in outcomes), f"{zh} 槽未完成且未诚实中止"
    for zh in ("红", "绿"):
        hit = [o for o in outcomes if o.target_color == zh]
        if hit:
            assert hit[0].status != "completed", f"{zh} 槽双站不可见却完成（异常）"
    res.summary.append(f"S4 完成 {sorted(completed)}")
    _attach_rows(res, world, outcomes, tag="S4")


async def s5_same_color_disambiguation(ns, res) -> None:
    """S5 同色消歧：紫块诱饵移入目标区近托盘——find_tray(紫) 两候选 → hint 先验
    择真 + AMBIGUITY 全板观测裁决（#1884 回归）；蓝块落紫槽、诱饵留台面。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    decoy = _decoy_block_pose(ns)
    tgt_pose = ns.rig.waypoints.get(TARGET_AREA_OBS)
    cam = VirtualCamera(horizontal_fov_deg=ns.fov_deg)
    view = cam.view_from_toolhead(replace(world.toolhead, flange=tgt_pose))
    purple = next(b for b in world.blocks if b.color is BlockColor.PURPLE)
    decoy_base = world.table_to_base(decoy[0], decoy[1])
    pixel = cam.project(view, (decoy_base[0], decoy_base[1], 0.015))
    assert pixel is not None and 0 <= pixel[0] <= 3072 and 0 <= pixel[1] <= 2048, "诱饵块不在主位帧内"

    judge = {1: (JudgeAction("before_target_observation", "block", "purple", decoy[0], decoy[1], decoy[2]),)}
    outcomes, halted = await run_card_partial(ns, "s5_disambig", S5_FIVE_STEPS, judge=judge)
    if halted is not None:
        seq, src, tgt, exc = halted
        assert "携带状态无法确认" in str(exc), f"seq={seq} 中止原因非携带无法确认: {exc!r}"
        res.summary.append(f"S5 诚实中止于 seq={seq} {src}→{tgt}")
    _assert_placed_accuracy(
        world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙"}, only=_completed(outcomes)
    )
    blue_step = next(o for o in outcomes if o.source_color == "蓝")
    assert blue_step.status == "completed", f"seq4 蓝→紫消歧未完成（{blue_step.status} {blue_step.reason}）"
    assert purple.state is BlockState.ON_TABLE, "紫诱饵被误放"
    _attach_rows(res, world, outcomes, tag="S5")


async def s6_small_angle_corner_slot_recheck(ns, res) -> None:
    """S6（#1905）：托盘步间 +5° 小角度旋转，角落槽已放块顶贴主位帧缘——深查
    帧 B 自动走 wide 子站位能否识别帧缘块；完成或诚实中止都合法，安全不变量
    = 任何 IN_SLOT 块必须落对槽；诊断输出帧缘余量表与中止归因。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    tray_base = _tray_local_at(ns, (0.0, 0.0), 5.0)
    for station, label in ((TARGET_AREA_OBS, "主位"), ("target_sub_1", "wide 位")):
        margins = _block_top_frame_margins(ns, station, tray_base)
        res.summary.append(f"{label}块顶帧缘余量(px): " + ", ".join(f"{c}={m:.0f}" for c, m in margins.items()))

    tx, ty, tyaw = tray_base
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    log_start = len(ns.recorder.entries)
    outcomes, halted = await run_card_partial(ns, "s6_small_angle", SIX_PLUS_ZERO, judge=judge)
    for module, action, data in ns.recorder.entries[log_start:]:
        if any(k in action for k in ("recheck", "recovery", "follow", "deep")):
            res.summary.append(f"[log] {module}/{action}: {data[:160]}")

    _assert_placed_accuracy(
        world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"}, only=_completed(outcomes)
    )
    honest = {"tray_not_found", "tray_pose_uncertain", "placement_failed", "sequence_error_before_pick"}
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, f"seq={outcome.seq} 中止原因 {outcome.reason} 非诚实集合"
    _attach_rows(res, world, outcomes, tag="S6")
    if halted is None:
        res.summary.append("S6 六块全成——wide 子站位深查在 +5° 档位识别通过")
        return
    seq, src, tgt, exc = halted
    assert "携带状态无法确认" in str(exc), f"seq={seq} 中止原因非携带无法确认: {exc!r}"
    res.summary.append(f"S6 诚实中止于 seq={seq} {src}→{tgt}（携带状态无法确认）")
    slot_color = next(c for c in SLOT_COLORS if to_zh(c.value) == tgt)
    for station, label in ((TARGET_AREA_OBS, "主位"), ("target_sub_1", "wide 位")):
        margins = _block_top_frame_margins(ns, station, tray_base)
        res.summary.append(f"中止槽 {tgt} 块顶{label}帧缘余量 {margins[slot_color.value]:.0f}px")
    outcome = getattr(exc, "outcome", None)
    images = tuple(getattr(outcome, "image_paths", ()) or ())
    if len(images) >= 2:
        color_en = to_en(src)
        for label, path, wp in (("帧A(主位)", images[0], TARGET_AREA_OBS), ("帧B(wide)", images[1], "target_sub_1")):
            img = cv2.imread(path)
            cands = (
                [c for c in ns.rig.backend.detection.find_candidates(img, wp) if c["guessed_color"] == color_en]
                if img is not None
                else []
            )
            res.summary.append(f"深查{label} {src}候选数={len(cands)}（{Path(path).name}）")


async def f1_learn_anchor_twist_follow(ns, res) -> None:
    """F1 学习后经验扛大扭转（真链回归，2026-09-26 实机事故数值分析 §6.1）：

    真实补偿学习会话（start learn × 1 轮，六块真放置真落盘）→ 重摆九块场景 +
    托盘原地扭转 +63.56° → 真实任务二开局建图与锚点对齐消费**落盘经验**——
    断言对齐跟随（board_align_applied，非 failed）且整卡 2/2。
    事故回归：record_placed_marker 曾把锚点框角逐槽顶替为 None，整组锚点无
    框角 → 开局对齐锁平移 → 63.56° 真扭转诚实拒绝、经验作废（实机 1326 局）。
    """
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.calibration.compensation.session import (
        CompensationStage,
        PlacementCompensationService,
    )
    from embodied_agent.calibration.compensation.store import PlacementCompensationStore

    twist_deg = 63.56
    _reset_scene_nine(ns)

    # ── 真实学习会话：真放置 ×6、真 record_placed_marker、真经验落盘 ──
    service = PlacementCompensationService(
        robot=ns.rig.robot_service,
        camera_model_store=ns.rig.store,
        store=PlacementCompensationStore(ns.base_dir / "f1_learn_twist_comp"),
        config=ns.rig.config,
        motion=ns.ctx.motion,
        is_task_busy=lambda: False,
        vision=ns.rig.vision,
    )
    await service.start(mode="learn", rounds=1)
    if service.session.stage is CompensationStage.WAITING_RESET:
        await service.confirm_reset()
    assert service.session.stage is CompensationStage.COMPLETE, f"学习会话未完成: {service.session.stage}"
    res.summary.append(f"学习会话完成：{len(service.session.samples)} 样本")

    # ── 场景重摆（人工摆回同义）+ 托盘原地大扭转，全程公开世界接口 ──
    _reset_scene_nine(ns)
    world = ns.rig.world
    world.set_tray_pose(world.tray.x, world.tray.y, math.radians(twist_deg))
    world.step(10)

    # ── 真实任务二消费落盘经验：工作区接真实补偿服务（生产同款 seam）；
    # 走 orchestrator 全真链（唤醒→识别→开场建图→锚点对齐→执行）——对齐在
    # 卡级 start 前奏里，run_card 直驱会跳过它 ──
    ns.ctx.workspace = AssemblyWorkspace(
        service, log=lambda domain, event, message: ns.recorder.log(domain, event, message)
    )
    ns.ctx.ai = _mock_ai_with(ASSEMBLY_1_1)
    async with drive_orchestrator(ns.orch):
        await ns.speech.emit_wakeup()
        assert ns.orch.state is AgentState.WAITING
        await ns.speech.emit_asr("开始装配")
        await wait_until(
            lambda: (
                any(ns.evidence_dir.glob("report_task2_*")) and ns.orch.state in (AgentState.IDLE, AgentState.ERROR)
            ),
            timeout=200.0,
        )

    report = _load_report(ns.evidence_dir)
    assert report["success"] is True and report["status"] == "completed", (
        f"扭转后整卡未全成: {json.dumps(report, ensure_ascii=False)}"
    )
    entries = [(m, a, d) for m, a, d in ns.recorder.entries]
    actions = [a for _m, a, _d in entries]
    assert "board_align_applied" in actions, f"开局对齐未跟随大扭转——动作序列: {actions}"
    assert "board_align_failed" not in actions, "开局对齐诚实拒绝（board_align_failed）"
    import re as _re

    align_msg = next(d for _m, a, d in entries if a == "board_align_applied")
    m = _re.search(r"旋转 ([+-][\d.]+)°", align_msg)
    assert m and abs(float(m.group(1)) - twist_deg) < 1.5, f"对齐旋转角与扭转不符: {align_msg}"
    world2 = ns.rig.world
    blue = next(b for b in world2.blocks if b.color is BlockColor.BLUE)
    cyan = next(b for b in world2.blocks if b.color is BlockColor.CYAN)
    assert blue.state is BlockState.IN_SLOT and cyan.state is BlockState.IN_SLOT, "叠放未完成"
    dxy = math.hypot(cyan.x - blue.x, cyan.y - blue.y) * 1000.0
    assert dxy < 2.0, f"扭转板叠放对心 {dxy:.2f}mm ≥ 2mm"
    res.summary.append(f"学习经验跟随 {twist_deg}° 扭转：对齐成功、2/2、青蓝对心 {dxy:.2f}mm")


async def f1_finals_single_stack(ns, res) -> None:
    """F1 总决赛单叠放 1+1（orchestrator 全链）：蓝入黄槽 + 青叠蓝——整卡 report
    completed=2、青精确承载蓝顶、播报含叠放步预告、报告叠放步契约（#1844）。"""
    stack = ns
    images_before = set(stack.image_dir.glob("00_*"))
    stack.ctx.ai = _mock_ai_with(ASSEMBLY_1_1)

    async with drive_orchestrator(stack.orch):
        await stack.speech.emit_wakeup()
        assert stack.orch.state is AgentState.WAITING
        await stack.speech.emit_asr("开始装配")
        await wait_until(
            lambda: (
                any(stack.evidence_dir.glob("report_task2_*"))
                and stack.orch.state in (AgentState.IDLE, AgentState.ERROR)
            ),
            timeout=200.0,
        )

    assert set(stack.image_dir.glob("00_*")) - images_before, "CAPTURE 未到达仿真（无新渲染图）"
    if not any(f.endswith("task_done.wav") for f in stack.speech.files):
        report = _load_report(stack.evidence_dir)
        logs = [f"{m}.{a}: {d}" for m, a, d in stack.recorder.entries]
        raise AssertionError(
            "任务未全成功：\n"
            + json.dumps(report, ensure_ascii=False, indent=2)
            + "\n=== 全量日志 ===\n"
            + "\n".join(logs)
            + "\n=== 播报 ===\n"
            + "\n".join(stack.speech.spoken)
        )

    opening = [s for s in stack.speech.spoken if "装配指令" in s]
    assert opening == ["识别完成，我将执行以下装配指令，共 2 步。"]
    previews = [s for s in stack.speech.spoken if s.startswith("第") and "放到" in s]
    assert previews == ["第1步，把蓝方块放到黄托盘上。", "第2步，把青方块叠放到蓝方块上。"]

    world = stack.rig.world
    blue = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    cyan = next(b for b in world.blocks if b.color is BlockColor.CYAN)
    assert blue.state is BlockState.IN_SLOT, "蓝未入槽"
    assert world.tray.slot_at(blue.x, blue.y) is BlockColor.YELLOW, "蓝槽位不匹配"
    assert world.tray.slot_at(cyan.x, cyan.y) is BlockColor.YELLOW, "青未落在黄槽 footprint 内"
    assert abs((cyan.z - blue.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
        f"青底高未贴蓝顶：底高差 {(cyan.z - blue.z) * 1000:.2f}mm"
    )
    assert math.hypot(cyan.x - blue.x, cyan.y - blue.y) < 0.001, "青蓝 XY 偏差超 1mm"

    assert stack.ctx.workspace.placement_of("蓝") == "黄"
    assert stack.ctx.workspace.is_tray_occupied("黄")
    assert stack.ctx.workspace.placement_of("青") is None
    assert stack.ctx.workspace.is_support_occupied("蓝")

    report = _load_report(stack.evidence_dir)
    assert report["success"] is True and report["status"] == "completed"
    assert report["card_total"] == 2 and report["completed"] == 2 and report["uncompleted"] == 0
    assert [s["status"] for s in report["steps"]] == ["completed"] * 2
    stack_step = report["steps"][1]
    assert stack_step["target_kind"] == "block" and stack_step["target_color"] == "蓝"
    assert stack_step["dependency_seq"] == 1
    parsed = _load_assembly_json(stack.evidence_dir)
    assert parsed["card_total"] == 2
    assert [t["target_kind"] for t in parsed["tasks"]] == ["tray", "block"]
    res.summary.append("F1 蓝入黄槽 + 青叠蓝全成（report/播报/承载真值/契约全过）")


def _mock_ai_with(tasks):
    from step_testkit import MockAI

    return MockAI(intent="task2", assembly_tasks=list(tasks))


# ═══ 标定链场景（e×旋转误差归因；共享 chain rig，逐场景全新标定） ═══


async def _cal_scenario(
    ns, res, *, name: str, e_m: tuple[float, float], selfcheck: bool, discard_model: bool = True
) -> None:
    """全新标定（贴偏注入 × 自检开关 × 首/重标口径）→ 六块 ±45° 任务 → 逐步落点误差 +
    e×旋转预测对照。只跑业务管线，不做任何修正（重标口径下 #1942 锚定对心本身
    是生产代码，如实消费）。"""
    reset_calib_scene(ns)  # 标定场景：bj1 原位形（绿块回板上）
    calibration = await run_calibration(
        ns.rig,
        tmp_path=ns.base_dir / f"cal_{name}",
        recorder=ns.recorder,
        anchor_e_m=e_m,
        selfcheck=selfcheck,
        discard_model=discard_model,
    )
    e_actual = calibration["e_actual_mm"]
    anchor_note = (
        f"，对心后锚点 ({calibration['anchor_after_locate_mm'][0]:+.2f},"
        f"{calibration['anchor_after_locate_mm'][1]:+.2f})mm（#1942 生产路径）"
        if not discard_model
        else ""
    )
    res.summary.append(
        f"标定：贴偏实测 ({e_actual[0]:+.2f},{e_actual[1]:+.2f})mm{anchor_note}，"
        f"自检 {'solved_e=' + str(calibration['solved_e_mm']) + 'mm' if selfcheck else '跳过'}，"
        f"world_offset={calibration['world_offset_mm']}，reproj={calibration['reprojection_error_px']:.1f}px"
    )

    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=_ROT45_DEG)
    outcomes, report = await run_card(ns, f"cal_{name}", SIX_PLUS_ZERO)
    _assert_card_honest(ns, outcomes, ns.rig.world, name)
    _attach_rows(res, ns.rig.world, outcomes, tag=name)
    res.detail["calibration"] = {
        "e_actual_mm": e_actual,
        "solved_e_mm": calibration["solved_e_mm"],
        "world_offset_mm": calibration["world_offset_mm"],
        "reprojection_error_px": calibration["reprojection_error_px"],
    }
    pred = e_rotation_pred_mm(e_actual, 45.0)
    stat = summarize_rows(res.detail["steps"])
    exposure_note = ""
    if not selfcheck and pred > 0.3:
        exposure_note = "——跳过自检的快速会话如实继承贴块误差（业务问题暴露）"
    elif not selfcheck:
        exposure_note = "——e≈0：对准了，跳自检无代价（治本路径实测）"
    res.summary.append(f"e×旋转预测（δ=45°）{pred:.2f}mm vs 实测均值 {stat['err_mean_mm']}mm{exposure_note}")


async def cal_selfcheck(ns, res) -> None:
    """CAL-自检：R2 贴偏 1.28mm + 自检开——自检修 e，落点回地板（对照基线）。"""
    await _cal_scenario(ns, res, name="cal_selfcheck", e_m=E_R2_M, selfcheck=True)


async def cal_skip_selfcheck(ns, res) -> None:
    """CAL-跳自检：R2 贴偏 1.28mm + 自检跳过——e×旋转如实暴露（复现实机 R2 轮）。"""
    await _cal_scenario(ns, res, name="cal_skip_selfcheck", e_m=E_R2_M, selfcheck=False)


async def cal_eyeball_3mm(ns, res) -> None:
    """CAL-眼控3mm：文档口径眼控极限 3mm 贴偏 + 自检跳过——上界暴露。"""
    await _cal_scenario(ns, res, name="cal_eyeball_3mm", e_m=E_EYEBALL_3MM_M, selfcheck=False)


async def cal_perfect_center_skip(ns, res) -> None:
    """CAL-完全对准+跳自检：真值块心贴块（理想对准上界）+ 自检跳过——
    「对准了还要不要自检」的隔离实验（e≈0 → e×旋转项应不存在）。"""
    await _cal_scenario(ns, res, name="cal_perfect_center_skip", e_m=(0.0, 0.0), selfcheck=False)


async def cal_model_center_skip(ns, res) -> None:
    """CAL-重标对心+跳自检：重标口径（模型保留）粗贴 1.28mm——locate #1942 生产
    路径把锚重贴到模型解算块心，再跳自检（对准了还要不要自检的隔离实验）。"""
    await _cal_scenario(ns, res, name="cal_model_center_skip", e_m=E_R2_M, selfcheck=False, discard_model=False)


async def _push_learn_run(
    ns, res, *, e_m: tuple[float, float], selfcheck: bool, name: str, discard_model: bool = True
) -> None:
    """推压学习吸收共用体（#1939 ①B）：可选注入贴偏重标 → 真实补偿链（PlacementCompensationStore
    + CompensationExperience + EMA 门控估计器）+ 校正栈 provider 接进 rig，六步逐步
    「放置→复检残差→喂 −残差（生产 _learn 同款数学）→下一步生效」——看底噪能否被吸收。

    生产语义要点（复刻自补偿会话）：学习只在会话里发生（任务侧只消费不学习）；
    修正经 robot 校正栈按 tray_key + 指纹绑定生效——重标定即清零（#659）。
    残差口径：块终态 − 槽心真值（基系；对准锚定下 ≈ 生产「复检实测 − 放置命令」）。
    """
    from harness import _prior_builder

    from embodied_agent.agent.evidence import EvidenceStore
    from embodied_agent.agent.registry import task2_factory
    from embodied_agent.calibration.compensation.experience import CompensationExperience
    from embodied_agent.calibration.compensation.session import resolve_calibration_fingerprints
    from embodied_agent.calibration.compensation.store import PlacementCompensationStore
    from embodied_agent.robot.placement.composition import PlacementCorrectionStack
    from robot_protocol.compensation_math import PlaceHeadingFrame, ToolPushCorrection

    if e_m != (0.0, 0.0) or not selfcheck or not discard_model:
        reset_calib_scene(ns)  # 标定场景：bj1 原位形（绿块回板上）
        calibration = await run_calibration(
            ns.rig,
            tmp_path=ns.base_dir / f"cal_{name}",
            recorder=ns.recorder,
            anchor_e_m=e_m,
            selfcheck=selfcheck,
            discard_model=discard_model,
        )
        res.detail["calibration"] = {
            "e_actual_mm": calibration["e_actual_mm"],
            "anchor_after_locate_mm": calibration["anchor_after_locate_mm"],
            "solved_e_mm": calibration["solved_e_mm"],
            "world_offset_mm": calibration["world_offset_mm"],
        }
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=_ROT45_DEG)
    store = PlacementCompensationStore(ns.base_dir / f"{name}_comp")
    experience = CompensationExperience(store)
    fingerprints = resolve_calibration_fingerprints(ns.rig.store)

    def _stack(tray_key=None):
        state = experience.current
        if not tray_key or not state.is_bound_to(fingerprints):
            return PlacementCorrectionStack()
        return PlacementCorrectionStack(tool_push_correction=state.tool_push_estimator.correction)

    ns.rig.robot_service.set_placement_correction_stack_provider(_stack)
    try:
        ns.ctx.evidence = EvidenceStore(str(ns.base_dir / f"{name}/evidence"))
        runner = task2_factory(ns.ctx)
        motion = await ns.ctx.motion.start_task2()
        ns.ctx.workspace.reset_game()
        await _prior_builder(ns).build(motion=motion)
        rows = []
        for task in SIX_PLUS_ZERO:
            pose = await ns.rig.robot_service.get_pose()  # 观察位姿（放置族 heading）
            outcome = await runner.execute_one(task, len(SIX_PLUS_ZERO), motion=motion)
            row = {"seq": task.seq, "src": task.block_color, "tgt": task.target_color, "status": outcome.status}
            if outcome.status == "completed":
                block = next(b for b in ns.rig.world.blocks if to_zh(b.color.value) == task.block_color)
                slot_color = next(c for c in SLOT_COLORS if to_zh(c.value) == task.target_color)
                sx, sy = ns.rig.world.table_to_base(*ns.rig.world.tray.slot_center(slot_color))
                p = ns.rig.world.block_pose(block)
                dx, dy = p.x - sx, p.y - sy
                row["err_mm"] = round(math.hypot(dx, dy) * 1000, 3)
                # 生产 _learn 同款：喂 −残差（放置朝向系）
                forward_m, left_m = PlaceHeadingFrame.from_quaternion(pose.quaternion).world_to_heading((-dx, -dy))
                accepted, _state = await experience.record_observation(
                    yaw_sample_deg=None,
                    fingerprints=fingerprints,
                    tool_push_increment=ToolPushCorrection(forward_m=forward_m, left_m=left_m),
                )
                row["learned"] = accepted
                correction = experience.current.tool_push_estimator.correction
                row["push_correction_mm"] = round(math.hypot(correction.forward_m, correction.left_m) * 1000, 3)
            else:
                row["reason"] = outcome.reason
            rows.append(row)
            print(f"    步{task.seq} {task.block_color}→{task.target_color}: {row}")
    finally:
        # 解除注入（空栈），防污染后续场景
        ns.rig.robot_service.set_placement_correction_stack_provider(lambda tray_key=None: PlacementCorrectionStack())
    res.detail["steps"] = rows
    completed = [r["err_mm"] for r in rows if "err_mm" in r]
    if completed:
        res.summary.append(
            f"六步逐步误差 {[r.get('err_mm') for r in rows]}；末步推压修正量 {rows[-1].get('push_correction_mm')}mm"
        )
        head = sum(completed[:2]) / 2
        tail = sum(completed[-2:]) / 2
        res.summary.append(
            f"前两步均值 {head:.2f}mm → 末两步均值 {tail:.2f}mm，修正量收敛 "
            f"{rows[-1].get('push_correction_mm')}mm ≈ 底噪 0.65"
            f"（{'吸收' if tail < head * 0.75 else '未明显吸收'}）"
        )
    res.detail["fingerprints"] = {k: v[:16] for k, v in fingerprints.items()}


async def cal_push_learn(ns, res) -> None:
    """CAL-推压学习吸收（对准 e≈0）：底噪物理在场，六步逐步学习。"""
    await _push_learn_run(ns, res, e_m=(0.0, 0.0), selfcheck=True, name="cal_push_learn")


async def cal_push_learn_recenter(ns, res) -> None:
    """CAL-全升级管线（对心 + 自检 + 学习）：重标口径粗贴由 #1942 生产对心重贴、
    自检修残余、六步逐步学习吃底噪——当前管线的完整上限实测（执行误差+吸盘
    倾角全开）。"""
    await _push_learn_run(ns, res, e_m=E_R2_M, selfcheck=True, name="cal_push_learn_recenter", discard_model=False)


async def cal_push_learn_offset(ns, res) -> None:
    """CAL-推压学习吸收（贴偏 1.28 + 跳自检）：学习只能吃常向量，随转角旋转的
    e 分量应残留——对照「对准后才达 0.2 级」的论断。"""
    await _push_learn_run(ns, res, e_m=E_R2_M, selfcheck=False, name="cal_push_learn_offset")


async def cal_push_learn_selfcheck(ns, res) -> None:
    """CAL-推压学习吸收（贴偏 1.28 + 自检开）：实机推荐工作流全链——自检修偏心
    大头、学习吃固定底噪，看组合后能到哪级。"""
    await _push_learn_run(ns, res, e_m=E_R2_M, selfcheck=True, name="cal_push_learn_selfcheck")


async def _bootstrap_run(ns, res, *, gen1_selfcheck: bool, name: str) -> None:
    """从零两代自举共用体（无标定数据冷启动路径，全生产代码）：第一代手贴
    1.28mm（R2 实测操作员档；3mm 眼控上界档在全物理下自检复测残差 0.5~0.6 贴
    着 0.5 通过门——门的临界行为归 cal_eyeball_3mm/devlog，不混入本链）建模
    ——自检开（world_offset 修正发布）或关（原始模型）；第二代重标口径粗贴
    3mm，locate #1942 生产路径用第一代模型对心重贴——实测第二代锚点残偏。"""
    reset_calib_scene(ns)
    gen1 = await run_calibration(
        ns.rig,
        tmp_path=ns.base_dir / f"{name}_gen1",
        recorder=ns.recorder,
        anchor_e_m=E_R2_M,
        selfcheck=gen1_selfcheck,
    )
    e1 = gen1["e_actual_mm"]
    res.summary.append(
        f"第一代（手贴 1.28mm 档 + 自检{'开' if gen1_selfcheck else '跳'}）：贴偏实测 "
        f"({e1[0]:+.2f},{e1[1]:+.2f})mm，solved_e={gen1['solved_e_mm']}，"
        f"world_offset={gen1['world_offset_mm']}"
    )
    reset_calib_scene(ns)
    gen2 = await run_calibration(
        ns.rig,
        tmp_path=ns.base_dir / f"{name}_gen2",
        recorder=ns.recorder,
        anchor_e_m=E_EYEBALL_3MM_M,
        selfcheck=True,
        discard_model=False,
    )
    e2 = gen2["anchor_after_locate_mm"]
    res.summary.append(
        f"第二代（重标对心 #1942 生产路径）：粗贴 ({gen2['e_actual_mm'][0]:+.2f},{gen2['e_actual_mm'][1]:+.2f})mm → "
        f"对心后锚点残偏 ({e2[0]:+.2f},{e2[1]:+.2f})mm（|e|={math.hypot(*e2):.2f}），"
        f"自检复核 solved_e={gen2['solved_e_mm']}，reproj={gen2['reprojection_error_px']:.1f}px"
    )
    res.summary.append(
        f"传递系数 |e2|/|e1| = {math.hypot(*e2) / math.hypot(*e1):.2f}"
        f"（{'两代自举收敛' if math.hypot(*e2) <= 0.3 else '第一代误差显著传给第二代对心'}）"
    )
    res.detail["bootstrap"] = {
        "gen1_selfcheck": gen1_selfcheck,
        "gen1_e_actual_mm": e1,
        "gen1_solved_e_mm": gen1["solved_e_mm"],
        "gen1_world_offset_mm": gen1["world_offset_mm"],
        "gen2_e_actual_mm": gen2["e_actual_mm"],
        "gen2_anchor_after_locate_mm": e2,
        "gen2_solved_e_mm": gen2["solved_e_mm"],
        "gen2_world_offset_mm": gen2["world_offset_mm"],
    }


async def cal_bootstrap(ns, res) -> None:
    """CAL-从零两代自举（首代自检修 e）：第一代手贴 3mm + 自检开 → 第二代模型
    对心——「无标定数据冷启动」的自举收敛验证（自检 = 从零到有模型的 e 桥）。"""
    await _bootstrap_run(ns, res, gen1_selfcheck=True, name="cal_bootstrap")


async def cal_bootstrap_raw(ns, res) -> None:
    """CAL-从零两代自举（首代跳自检）：第一代原始模型（e 未修正）对心第二代——
    #1942 前提「store 里有修正过的模型」的边界实验（1:1 传递风险定量）。"""
    await _bootstrap_run(ns, res, gen1_selfcheck=False, name="cal_bootstrap_raw")


async def cal_self_reference(ns, res) -> None:
    """CAL-9点对准自指验证（用户提案实验：首标内先解 9 点模型对准块心）：
    同一会话内用刚发布的模型反解标定块心并「对准」——若解算 ≈ 手贴锚位置而非
    真值（锚自指），则任何点数（含 9 点子集）的同会话模型都无法给自己对准，
    对准只能吃上一代修正过的模型（#1942）或自检物理测量。三档粗贴 × 吸盘倾斜/
    畸变/执行误差全开。"""
    import asyncio

    from embodied_agent.calibration.homography.capture_utils import detect_frame, select_calibration_detection
    from embodied_agent.camera.store import effective_camera_model
    from robot_protocol.waypoint_names import TARGET_AREA_OBS

    rows = []
    for tag, e_m in (("真值贴", (0.0, 0.0)), ("眼控3mm", E_EYEBALL_3MM_M), ("操作员1.28", E_R2_M)):
        reset_calib_scene(ns)
        calibration = await run_calibration(
            ns.rig,
            tmp_path=ns.base_dir / f"cal_self_ref_{tag}",
            recorder=ns.recorder,
            anchor_e_m=e_m,
            selfcheck=False,
        )
        # 场景复原（run_calibration 末尾移块到台面；模型世界系随机器人基系，块回
        # 原位即可复测）→ 观察位拍一帧，用刚发布的模型反解块心
        reset_calib_scene(ns)
        model = effective_camera_model(await asyncio.to_thread(ns.rig.store.load), distortion_apply=True).model
        obs = ns.rig.waypoints.get(TARGET_AREA_OBS)
        await ns.rig.robot_service.move_to(obs)
        pose = await ns.rig.robot_service.get_pose()
        frame = await ns.rig.vision.capture_task_card()
        image = await asyncio.to_thread(cv2.imread, frame)
        detections, _status = await detect_frame(
            ns.rig.backend.detection, image, "green", TARGET_AREA_OBS, vision_backend=ns.rig.config.vision_backend
        )
        assert detections, f"{tag}：复测帧未检出 green"
        det = select_calibration_detection(
            detections, image_size=(int(image.shape[1]), int(image.shape[0])), stage="自指复测"
        )
        world_x_mm, world_y_mm = model.transform(
            det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=calibration["anchor_pose_z"]
        )
        green = next(b for b in ns.rig.world.blocks if b.color is BlockColor.GREEN)
        gp = ns.rig.world.block_pose(green)
        est_err = ((world_x_mm / 1000 - gp.x) * 1000, (world_y_mm / 1000 - gp.y) * 1000)
        anchor_off = calibration["anchor_after_locate_mm"]
        residual = (est_err[0] - anchor_off[0], est_err[1] - anchor_off[1])
        rows.append(
            {
                "tag": tag,
                "anchor_off_mm": [round(v, 3) for v in anchor_off],
                "model_est_err_mm": [round(v, 3) for v in est_err],
                "est_minus_anchor_mm": [round(v, 3) for v in residual],
            }
        )
        res.summary.append(
            f"{tag}：手贴锚偏 ({anchor_off[0]:+.2f},{anchor_off[1]:+.2f})，模型块心解算误差 "
            f"({est_err[0]:+.2f},{est_err[1]:+.2f})，解算−锚偏 = ({residual[0]:+.2f},{residual[1]:+.2f})mm"
        )
    pinned = all(math.hypot(*row["est_minus_anchor_mm"]) <= 0.3 for row in rows)
    res.summary.append(
        "锚自指成立：同会话模型块心解算 ≈ 手贴锚位置（差 ≤0.3mm）——9 点/27 点同样自指，首标内先解模型自对准是空转"
        if pinned
        else "锚自指不成立：同会话模型可独立解算块心，9 点对准值得深入"
    )
    res.detail["self_reference"] = rows


async def _matrix_arm(
    ns,
    res,
    *,
    arm: str,
    label: str,
    e_m: tuple[float, float],
    selfcheck: bool,
    discard_model: bool,
    gen1_model: Path | None,
    judge,
) -> dict:
    """复合矩阵单臂：恢复指定上一代模型（重标口径臂）→ 全新标定 → 复合任务
    （拍照不全 + 步间托盘 judge 移动 + 六块 ±45°）→ 逐步误差 + 0.8mm 可见误差
    计数。臂失败不拦矩阵：记入结果，场景末统一裁决。"""
    result = {"arm": arm, "label": label, "selfcheck": selfcheck, "recenter": not discard_model, "ok": True}
    try:
        if gen1_model is not None:
            shutil.copyfile(gen1_model, ns.rig.store.path)
            ns.rig.backend.reload()
        reset_calib_scene(ns)
        calibration = await run_calibration(
            ns.rig,
            tmp_path=ns.base_dir / f"cal_matrix_{arm}",
            recorder=ns.recorder,
            anchor_e_m=e_m,
            selfcheck=selfcheck,
            discard_model=discard_model,
        )
        _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=_ROT45_DEG)
        outcomes, _report = await run_card(ns, f"cal_matrix_{arm}", SIX_PLUS_ZERO, judge=judge)
        _assert_card_honest(ns, outcomes, ns.rig.world, f"matrix_{arm}")
        for step in outcomes:
            assert step.image_evidence, f"matrix_{arm} seq={step.seq} 无图像证据（拍照证据链断裂）"
        rows = placement_rows(ns.rig.world, outcomes)
        stat = summarize_rows(rows)
        visible = [r for r in rows if r.get("err_mm", 0) > _VISIBLE_ERR_MM]
        failed_rows = [r for r in rows if r["status"] != "completed"]
        recovered = sum(1 for o in outcomes if getattr(o, "recovery", None))
        anchor_note = (
            f" → 对心后锚点 ({calibration['anchor_after_locate_mm'][0]:+.2f},"
            f"{calibration['anchor_after_locate_mm'][1]:+.2f})mm"
            if not discard_model
            else ""
        )
        res.summary.append(
            f"{label}：贴偏 ({calibration['e_actual_mm'][0]:+.2f},{calibration['e_actual_mm'][1]:+.2f})mm{anchor_note}，"
            f"自检 {'solved_e=' + str(calibration['solved_e_mm']) if selfcheck else '跳过'}，"
            f"reproj={calibration['reprojection_error_px']:.1f}px；"
            f"完成 {stat['completed']}/6（恢复路径 {recovered} 步），误差 "
            f"均值 {stat['err_mean_mm']}mm / 最大 {stat['err_max_mm']}mm，"
            f"超 {_VISIBLE_ERR_MM}mm 可见误差 {len(visible)}/6 步"
            + (f"（seq {[r['seq'] for r in visible]}）" if visible else "")
            + (f"；未完成步 {[(r['seq'], r['reason']) for r in failed_rows]}" if failed_rows else "")
        )
        e_phys = calibration["anchor_after_locate_mm"] if not discard_model else calibration["e_actual_mm"]
        result.update(
            calibration={
                key: calibration[key]
                for key in (
                    "e_actual_mm",
                    "anchor_after_locate_mm",
                    "solved_e_mm",
                    "world_offset_mm",
                    "reprojection_error_px",
                )
            },
            steps=rows,
            err_mean_mm=stat["err_mean_mm"],
            err_max_mm=stat["err_max_mm"],
            visible_err_steps=len(visible),
            recovery_steps=recovered,
            pred_e_rot_mm=round(e_rotation_pred_mm(e_phys, 45.0), 2),
        )
    except BaseException as exc:  # 臂失败 = 该方案业务问题暴露，记录后继续其余臂
        result.update(ok=False, error=f"{exc!r}")
        res.summary.append(f"{label}：臂失败（业务问题暴露）{exc!r}")
    return result


async def cal_final_matrix(ns, res) -> None:
    """CAL-最终复合对照矩阵：拍照不全（S3 局部可见几何 + 步间托盘 judge 移动
    5° 小角度）× 六块 ±45° 旋转的最复合任务场景下，四种标定方案端到端对照——
    直接一次标定 ± 45° 自检 × 模型对准（重标 #1942）± 45° 自检，逐步落点误差 +
    0.8mm 人眼可见误差计数，验证最终结果。重标臂的上一代统一为臂 A 发布的
    「首标+自检」修正模型（store 快照恢复，四臂口径一致互不污染）。"""
    tray_local = _tray_local_at(ns, _MATRIX_TRAY_OFFSET, _MATRIX_TRAY_YAW_DEG)
    main_vis = _visible_slot_colors(ns, TARGET_AREA_OBS, tray_local)
    wide_vis = _visible_slot_colors(ns, "target_sub_1", tray_local)
    assert len(main_vis) < 6, f"主位 {len(main_vis)}/6 全可见——拍照不全条件未成立"
    assert set(main_vis) < set(wide_vis) and len(wide_vis) == 6, f"wide 位未补全：main={main_vis} wide={wide_vis}"
    res.summary.append(
        f"拍照不全契约：主位 {len(main_vis)}/6 槽（{main_vis}）→ wide 位 6/6 补全；"
        f"步间 judge 托盘移动 offset={_MATRIX_TRAY_OFFSET}+{_MATRIX_TRAY_YAW_DEG}°，六块 ±45° 旋转"
    )
    tx, ty, tyaw = tray_local
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}

    arms = [
        await _matrix_arm(
            ns,
            res,
            arm="A",
            label="A 直接一次标定+45°自检",
            e_m=E_R2_M,
            selfcheck=True,
            discard_model=True,
            gen1_model=None,
            judge=judge,
        )
    ]
    gen1_model = ns.base_dir / "cal_matrix_gen1_model.json"
    if arms[0]["ok"]:
        shutil.copyfile(ns.rig.store.path, gen1_model)  # 臂 A 修正模型 = 重标臂的上一代
    arms.append(
        await _matrix_arm(
            ns,
            res,
            arm="B",
            label="B 直接一次标定（跳自检）",
            e_m=E_R2_M,
            selfcheck=False,
            discard_model=True,
            gen1_model=None,
            judge=judge,
        )
    )
    if not arms[0]["ok"]:
        arms.append(
            {"arm": "C", "label": "C 模型对准（跳自检）", "ok": False, "error": "上一代修正模型缺失（臂 A 失败）"}
        )
        arms.append(
            {"arm": "D", "label": "D 模型对准+45°自检", "ok": False, "error": "上一代修正模型缺失（臂 A 失败）"}
        )
        res.summary.append("C/D 臂跳过：臂 A 失败无修正模型可作上一代")
    else:
        arms.append(
            await _matrix_arm(
                ns,
                res,
                arm="C",
                label="C 模型对准（跳自检）",
                e_m=E_R2_M,
                selfcheck=False,
                discard_model=False,
                gen1_model=gen1_model,
                judge=judge,
            )
        )
        arms.append(
            await _matrix_arm(
                ns,
                res,
                arm="D",
                label="D 模型对准+45°自检",
                e_m=E_R2_M,
                selfcheck=True,
                discard_model=False,
                gen1_model=gen1_model,
                judge=judge,
            )
        )
    res.detail["matrix"] = arms
    res.summary.append(
        "四臂对照（均值/最大/超0.8mm步数，mm）："
        + "；".join(
            f"{a['label']} " + (f"{a['err_mean_mm']}/{a['err_max_mm']}/{a['visible_err_steps']}" if a["ok"] else "失败")
            for a in arms
        )
    )
    failed = [a["label"] for a in arms if not a["ok"]]
    if failed:
        raise AssertionError(f"复合矩阵臂失败（业务问题暴露）：{failed}")


# ═══ 鲁棒性 R 系列（用户裁决 2026-09-26：合理强度上压——一切目标/块至少一个
# 站位四角可见，物理可解；契约断言先行，超出「wide 位 6/6 / 某源站位可见」即红） ═══

_SOURCE_STATIONS = ("source_area_obs", "source_sub_1", "source_sub_2")
_TARGET_STATIONS = (TARGET_AREA_OBS, "target_sub_1")

# R1/R4 托盘连续扰动位（基系偏移, yaw°, 主位槽数上限）：seq1 局部可见+5°、
# seq3 换向 −8°、seq5 回正——三档全锁 wide 位 6/6 可恢复
_R1_TRAY_MOVES = {
    1: ((-0.060, 0.105), 5.0, 5),
    3: ((-0.080, -0.040), -8.0, 5),
    5: ((0.0, 0.0), 0.0, None),
}

# R4 硬角度混合（0/±44 之间各档都占）
_R4_RZ_DEG = {
    BlockColor.RED: 44.0,
    BlockColor.ORANGE: -38.0,
    BlockColor.YELLOW: 25.0,
    BlockColor.GREEN: -15.0,
    BlockColor.BLUE: 8.0,
    BlockColor.PURPLE: -44.0,
}


def _assert_tray_recoverable(ns, tag: str, tray_local: tuple[float, float, float], *, max_main: int | None):
    """托盘位置合理性契约。max_main 给定：wide 位 6/6（物理可解）且主位 ≤ max_main（拍不全成立）；
    None = 回正位契约：主位 6/6 全见（建图位，步内无需恢复）。"""
    main_vis = _visible_slot_colors(ns, TARGET_AREA_OBS, tray_local)
    if max_main is None:
        assert len(main_vis) == 6, f"{tag}：回正位主位 {len(main_vis)}/6——回正契约未成立"
        return main_vis
    wide_vis = _visible_slot_colors(ns, "target_sub_1", tray_local)
    assert len(wide_vis) == 6, f"{tag}：wide 位仅 {len(wide_vis)}/6（{wide_vis}）——超出合理范围（物理不可解）"
    assert len(main_vis) <= max_main, f"{tag}：主位 {len(main_vis)} 槽可见 > {max_main}——拍不全条件未成立"
    return main_vis


def _push_source_block(ns, color: BlockColor, offset_base: tuple[float, float], yaw_deg: float) -> None:
    """把源区块摆到主位落点 + 基系偏移处（散摆扩展：主位外/子站位内由场景契约锁）。"""
    world = ns.rig.world
    src_cam = _camera_xy(world, _waypoint_pose(ns, SOURCE_AREA_OBS))
    lx, ly = _base_to_local(world, src_cam[0] + offset_base[0], src_cam[1] + offset_base[1])
    block = next(b for b in world.blocks if b.color is color)
    world.set_block_pose(block, lx, ly, math.radians(yaw_deg))
    world.step(10)


def _assert_blocks_recoverable(ns, tag: str) -> dict[str, list[str]]:
    """源区合理可见性契约：每块至少一个源站位四角全见；返回 {块色: 可见站位}。"""
    world = ns.rig.world
    report: dict[str, list[str]] = {}
    for color in SLOT_COLORS:
        pose3d = world.block_pose(next(b for b in world.blocks if b.color is color))
        stations = [
            station
            for station in _SOURCE_STATIONS
            if _block_corners_visible(ns, station, (pose3d.x, pose3d.y), math.degrees(pose3d.rz))
        ]
        assert stations, f"{tag}：{color.value} 块所有源站位都拍不到——超出合理范围（物理不可解）"
        report[color.value] = stations
    return report


def _nudge_block_action(ns, color_en: str, offset_base: tuple[float, float], yaw_deg: float):
    """裁判搬块动作（换位换角）+ 该位置「某源站位可见」契约预检。"""
    world = ns.rig.world
    src_cam = _camera_xy(world, _waypoint_pose(ns, SOURCE_AREA_OBS))
    base_xy = (src_cam[0] + offset_base[0], src_cam[1] + offset_base[1])
    assert any(_block_corners_visible(ns, station, base_xy, yaw_deg) for station in _SOURCE_STATIONS), (
        f"搬运目标位 {offset_base} 所有源站位都拍不到——超出合理范围（物理不可解）"
    )
    lx, ly = _base_to_local(world, *base_xy)
    return JudgeAction("before_target_observation", "block", color_en, lx, ly, math.radians(yaw_deg))


def _tray_judge_moves(ns, res, moves: dict, *, tag: str) -> dict:
    """托盘多步间扰动动作构造（每档位置先锁合理性契约并留摘要行）。"""
    judge = {}
    for seq, (offset, yaw_deg, max_main) in moves.items():
        tray_local = _tray_local_at(ns, offset, yaw_deg)
        main_vis = _assert_tray_recoverable(ns, f"{tag} 挪动(seq{seq})", tray_local, max_main=max_main)
        res.summary.append(f"{tag} seq{seq} 挪动位：主位 {len(main_vis)}/6 槽（offset={offset}, yaw={yaw_deg:+.0f}°）")
        judge[seq] = (JudgeAction("before_target_observation", "tray", None, *tray_local),)
    return judge


async def r1_triple_tray_judge(ns, res) -> None:
    """R1 连续三步间托盘扰动：seq1 前局部可见偏移+5°、seq3 前换向偏移−8°、seq5 前
    回正（含已入槽块钢体随动）——反复触发板跟随/局部可见恢复；六块 ±45°。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=_ROT45_DEG)
    judge = _tray_judge_moves(ns, res, _R1_TRAY_MOVES, tag="R1")
    outcomes, _report = await run_card(ns, "r1_triple_tray", SIX_PLUS_ZERO, judge=judge)
    _assert_card_honest(ns, outcomes, ns.rig.world, "R1")
    _attach_rows(res, ns.rig.world, outcomes, tag="R1")


async def r2_source_partial_search(ns, res) -> None:
    """R2 源区拍不全 + 步间块扰动：红/绿两块推出主位帧（子站位可见，投影契约锁）；
    seq5 抓取前裁判把黄块挪位换角 −35°——补源区搜索恢复（find_missing_block 遍历
    子站位，S 系列只测过目标区）与块角重检的空档。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=_ROT45_DEG)
    _push_source_block(ns, BlockColor.RED, (-0.135, 0.06), 45.0)
    _push_source_block(ns, BlockColor.GREEN, (-0.135, -0.06), -45.0)
    stations = _assert_blocks_recoverable(ns, "R2")
    out_of_main = [color for color, seen in stations.items() if "source_area_obs" not in seen]
    assert out_of_main, "R2：所有块主位全见——源区拍不全条件未成立"
    res.summary.append(f"R2 契约：主位外块 {out_of_main}；各块可见站位 {stations}")
    judge = {5: (_nudge_block_action(ns, "yellow", (-0.11, 0.02), -35.0),)}
    outcomes, _report = await run_card(ns, "r2_source_partial", SIX_PLUS_ZERO, judge=judge)
    _assert_card_honest(ns, outcomes, ns.rig.world, "R2")
    _attach_rows(res, ns.rig.world, outcomes, tag="R2")


async def r3_decoy_partial_rotation(ns, res) -> None:
    """R3 同色诱饵 × 局部可见 × 托盘旋转（S5×S3×S6 叠加）：紫块诱饵贴到挪偏+5° 的
    托盘前缘（板外、随盘向），五步卡（紫作饵不入卡）——消歧、跨帧恢复、小角度
    跟随同场；诱饵不得被误放。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=_ROT45_DEG)
    tray_local = _tray_local_at(ns, _MATRIX_TRAY_OFFSET, _MATRIX_TRAY_YAW_DEG)
    main_vis = _assert_tray_recoverable(ns, "R3", tray_local, max_main=5)
    tx, ty, tyaw = tray_local
    decoy_lx, decoy_ly = tx, ty - 0.18  # 板前缘正前方 0.18m（探针实测主位+wide 双可见）
    decoy_base = ns.rig.world.table_to_base(decoy_lx, decoy_ly)
    decoy_seen = [station for station in _TARGET_STATIONS if _block_corners_visible(ns, station, decoy_base, 0.0)]
    assert decoy_seen, "R3：诱饵所有目标站位都拍不到——超出合理范围（物理不可解）"
    res.summary.append(f"R3 契约：主位 {len(main_vis)}/6 槽；诱饵可见站位 {decoy_seen}")
    judge = {
        1: (
            JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),
            JudgeAction("before_target_observation", "block", "purple", decoy_lx, decoy_ly, 0.0),
        )
    }
    outcomes, halted = await run_card_partial(ns, "r3_decoy_partial", S5_FIVE_STEPS, judge=judge)
    if halted is not None:
        seq, src, tgt, exc = halted
        assert "携带状态无法确认" in str(exc), f"R3 seq={seq} 中止原因非携带无法确认: {exc!r}"
        res.summary.append(f"R3 诚实中止于 seq={seq} {src}→{tgt}（携带状态无法确认）")
    _assert_placed_accuracy(
        ns.rig.world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙"}, only=_completed(outcomes)
    )
    blue_step = next(o for o in outcomes if o.source_color == "蓝")
    assert blue_step.status == "completed", f"R3 seq4 蓝→紫消歧未完成（{blue_step.status} {blue_step.reason}）"
    purple = next(b for b in ns.rig.world.blocks if b.color is BlockColor.PURPLE)
    assert purple.state is BlockState.ON_TABLE, "R3 紫诱饵被误放"
    _attach_rows(res, ns.rig.world, outcomes, tag="R3")


async def r4_kitchen_sink(ns, res) -> None:
    """R4 大杂烩（合理强度上限）：三步间托盘扰动（R1 位，含入槽块随动）+ 源区
    红/绿推出主位帧 + 六块硬角度混合 + seq4 抓取前裁判搬走蓝块换位换角——全部
    扰动通道叠加，每项先锁「至少一个站位可见」契约。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=_R4_RZ_DEG)
    _push_source_block(ns, BlockColor.RED, (-0.125, 0.075), 44.0)
    _push_source_block(ns, BlockColor.GREEN, (-0.125, -0.075), -15.0)
    stations = _assert_blocks_recoverable(ns, "R4")
    out_of_main = [color for color, seen in stations.items() if "source_area_obs" not in seen]
    assert out_of_main, "R4：所有块主位全见——源区拍不全条件未成立"
    res.summary.append(
        f"R4 契约：主位外块 {out_of_main}；硬角度 {[f'{k.value}:{v:+.0f}°' for k, v in _R4_RZ_DEG.items()]}"
    )
    judge = _tray_judge_moves(ns, res, _R1_TRAY_MOVES, tag="R4")
    judge[4] = (_nudge_block_action(ns, "blue", (-0.05, 0.13), -60.0),)
    outcomes, _report = await run_card(ns, "r4_kitchen_sink", SIX_PLUS_ZERO, judge=judge)
    _assert_card_honest(ns, outcomes, ns.rig.world, "R4")
    _attach_rows(res, ns.rig.world, outcomes, tag="R4")


async def r5_finals_stress(ns, res) -> None:
    """R5 总决赛叠放 × 最严扰动（用户裁决 2026-09-26）：1+1 叠放卡上叠三重步间
    扰动——seq1 前托盘挪局部可见位+5°、seq2 前再换向挪−8°（已入槽蓝块钢体随动，
    叠放步须重找挪后的承载块）+ 青块被搬位换角（源区搜索重找）。严格断言：
    2/2 全成、蓝块始终在黄槽、青叠蓝对心 ≤1mm 且底高差 = 块高；任何诚实跳步/
    中止即场景 FAIL。合理性契约：两个挪动位 wide=6 且黄槽（承载位）主位可见
    （承载定位是主位现拍）、青块搬运目标位某源站位可见。"""
    _reset_scene_nine(ns)
    judge = {}
    for seq, (offset, yaw_deg) in ((1, ((-0.060, 0.105), 5.0)), (2, ((-0.080, -0.040), -8.0))):
        tray_local = _tray_local_at(ns, offset, yaw_deg)
        main_vis = _assert_tray_recoverable(ns, f"R5 挪动(seq{seq})", tray_local, max_main=5)
        assert "yellow" in main_vis, f"R5 seq{seq}：黄槽（承载位）主位不可见——承载定位必败，超出本场景意图"
        res.summary.append(
            f"R5 seq{seq} 挪动位：主位 {len(main_vis)}/6 槽，黄槽主位可见（offset={offset}, yaw={yaw_deg:+.0f}°）"
        )
        judge[seq] = [JudgeAction("before_target_observation", "tray", None, *tray_local)]
    judge[2].append(_nudge_block_action(ns, "cyan", (-0.11, 0.02), 40.0))

    outcomes, _report = await run_card(ns, "r5_finals_stress", ASSEMBLY_1_1, judge=judge)
    failed = [(o.seq, o.status, o.reason) for o in outcomes if o.status != "completed"]
    assert not failed, f"R5 未全成（最严扰动下诚实暴露）: {failed}"
    world = ns.rig.world
    blue = next(b for b in world.blocks if b.color is BlockColor.BLUE)
    cyan = next(b for b in world.blocks if b.color is BlockColor.CYAN)
    assert blue.state is BlockState.IN_SLOT and world.tray.slot_at(blue.x, blue.y) is BlockColor.YELLOW, "蓝未在黄槽"
    assert cyan.state is BlockState.IN_SLOT and world.tray.slot_at(cyan.x, cyan.y) is BlockColor.YELLOW, (
        "青未叠在黄槽蓝顶"
    )
    dxy = math.hypot(cyan.x - blue.x, cyan.y - blue.y) * 1000.0
    dz = (cyan.z - blue.z) * 1000.0
    assert dxy < 1.0, f"青蓝对心 {dxy:.2f}mm ≥ 1mm"
    assert abs(dz - DEFAULT_BLOCK_HEIGHT * 1000.0) < 2.0, f"青底高差 {dz:.2f}mm ≠ 块高"
    res.summary.append(f"R5 2/2 全成：青蓝对心 {dxy:.2f}mm、底高差 {dz:.1f}mm（最严扰动下叠放完整）")


# ═══ 注册表（name → 描述 / rig 种类 / 场景函数） ═══

SCENARIOS: dict[str, dict] = {
    "s0_baseline": dict(desc="基线：真实挂载点位六块全成 + 检测/放置三自由度", rig="chain", fn=s0_baseline),
    "s1a_rot_before_mapping": dict(
        desc="托盘建图前 45°：槽角检出 + 放置对正", rig="chain", fn=s1a_tray_rotation_before_mapping
    ),
    "s1b_rot_judge": dict(
        desc="托盘步间 judge +45°：FRAME_ANGLE_JUMP 跟随", rig="chain", fn=s1b_tray_rotation_judge_between_steps
    ),
    "s2_block_rotation": dict(desc="六块各异 rz：角度检出 + 落槽对齐", rig="chain", fn=s2_block_rotation),
    "s3_three_slots": dict(desc="三槽可见：跨帧拼板恢复 + 位姿跟随", rig="chain", fn=s3_three_slots_visible),
    "s4_two_slots": dict(desc="两槽可见：短基线诚实中止 + 无静默误放", rig="chain", fn=s4_two_slots_visible),
    "s5_disambig": dict(desc="同色消歧：hint 择真 + AMBIGUITY 裁决", rig="chain", fn=s5_same_color_disambiguation),
    "s6_small_angle": dict(
        desc="小角度角落槽复检：wide 子站位深查（#1905）", rig="chain", fn=s6_small_angle_corner_slot_recheck
    ),
    "cal_selfcheck": dict(desc="标定分析：R2 贴偏 + 自检修 e（对照基线）", rig="chain", fn=cal_selfcheck),
    "cal_skip_selfcheck": dict(desc="标定分析：R2 贴偏 + 跳自检——e×旋转暴露", rig="chain", fn=cal_skip_selfcheck),
    "cal_eyeball_3mm": dict(desc="标定分析：眼控 3mm 贴偏 + 跳自检——上界", rig="chain", fn=cal_eyeball_3mm),
    "cal_perfect_center_skip": dict(
        desc="标定分析：完全对准（真值中心）+ 跳自检——对准了还要不要自检", rig="chain", fn=cal_perfect_center_skip
    ),
    "cal_model_center_skip": dict(
        desc="标定分析：重标对心（#1942 生产路径）+ 跳自检——粗贴由 locate 重贴块心",
        rig="chain",
        fn=cal_model_center_skip,
    ),
    "cal_push_learn": dict(
        desc="标定分析：推压学习吸收底噪（对准 e≈0）——真实补偿链逐步学习（#1939 ①B）",
        rig="chain",
        fn=cal_push_learn,
    ),
    "cal_push_learn_offset": dict(
        desc="标定分析：推压学习吸收（贴偏+跳自检）——常向量吃掉、e×旋转残留对照",
        rig="chain",
        fn=cal_push_learn_offset,
    ),
    "cal_push_learn_selfcheck": dict(
        desc="标定分析：推压学习吸收（贴偏+自检开）——实机推荐工作流全链",
        rig="chain",
        fn=cal_push_learn_selfcheck,
    ),
    "cal_push_learn_recenter": dict(
        desc="标定分析：全升级管线（对心+自检+学习）——当前管线完整上限",
        rig="chain",
        fn=cal_push_learn_recenter,
    ),
    "cal_bootstrap": dict(
        desc="标定分析：从零两代自举（首代自检修 e）——第二代模型对心锚点残偏",
        rig="chain",
        fn=cal_bootstrap,
    ),
    "cal_bootstrap_raw": dict(
        desc="标定分析：从零两代自举（首代跳自检）——原始模型 1:1 传递风险边界",
        rig="chain",
        fn=cal_bootstrap_raw,
    ),
    "cal_self_reference": dict(
        desc="标定分析：9 点对准自指验证——同会话模型块心解算是否被手贴锚钉死",
        rig="chain",
        fn=cal_self_reference,
    ),
    "cal_final_matrix": dict(
        desc="标定分析：最终复合对照矩阵——拍照不全+步间托盘移动+±45° 下 首标±自检 × 对心#1942±自检 四臂",
        rig="chain",
        fn=cal_final_matrix,
    ),
    "r1_triple_tray": dict(
        desc="鲁棒性：连续三步间托盘扰动（局部可见+5°/换向−8°/回正，入槽块随动）×±45°",
        rig="chain",
        fn=r1_triple_tray_judge,
    ),
    "r2_source_partial": dict(
        desc="鲁棒性：源区拍不全（红/绿出主位，子站位可见）+ 步间裁判搬块换位换角",
        rig="chain",
        fn=r2_source_partial_search,
    ),
    "r3_decoy_partial": dict(
        desc="鲁棒性：同色诱饵×局部可见×托盘旋转叠加（S5×S3×S6）——诱饵不得误放",
        rig="chain",
        fn=r3_decoy_partial_rotation,
    ),
    "r4_kitchen_sink": dict(
        desc="鲁棒性：大杂烩——三挪托盘+源区出帧+硬角度+中途搬块（合理强度上限）",
        rig="chain",
        fn=r4_kitchen_sink,
    ),
    "r5_finals_stress": dict(
        desc="鲁棒性：总决赛叠放×最严扰动——双挪托盘（承载随动）+青块搬位换角，严格 2/2+对心≤1mm",
        rig="finals",
        fn=r5_finals_stress,
    ),
    "f1_learn_anchor_twist_follow": dict(
        desc="F1 学习后经验扛大扭转：真学习落盘 + 63.56° 扭转 + 开局对齐跟随（record_placed_marker 框角回归）",
        rig="finals",
        fn=f1_learn_anchor_twist_follow,
    ),
    "f1_finals_single_stack": dict(
        desc="总决赛九块单叠放 1+1：orchestrator 全链", rig="finals", fn=f1_finals_single_stack
    ),
}
