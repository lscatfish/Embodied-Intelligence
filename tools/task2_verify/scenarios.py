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
from embodied_agent.ai.models import AssemblyTask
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


def _poison_profile(ns, waypoint: str, color_en: str):
    """档案贴边故障注入（2026-09-27 事故族）：把某色档案窗口整体替换为与当前
    渲染外观不可能相交的范围——模拟成像基准/机位漂移后的失配档案（现场真实
    状态即如此：采样时在窗内、任务时画面出窗）。档案是现场资产不是业务代码，
    改它属于世界侧故障构造，不触业务管线。

    返回恢复函数（**必须**在场景 finally 里调用）：rig 的档案仓跨场景共享，
    不恢复会毒化后续所有场景（首跑实测 18 连败的根因）。"""
    from embodied_agent.vision.opencv.color_profile import ColorSample

    store = ns.rig.backend.color_profiles
    bucket = store._cache.setdefault(waypoint, {})
    original = list(bucket.get(color_en, []))
    bucket[color_en] = []
    store.add_sample(
        waypoint,
        color_en,
        ColorSample(
            ranges=[{"H": (20, 25), "S": (200, 255), "V": (200, 255)}],
            area=60000.0,
            median_hsv=(22, 220, 220),
        ),
    )

    def _restore() -> None:
        bucket[color_en] = original

    return _restore


async def s1a_tray_rotation_before_mapping(ns, res) -> None:
    """S1a：托盘旋转在建图前（yaw=45°）——建图记录旋转后槽角，六块装配全成；
    放置 rz 对正旋转槽角（#1892）。"""
    _reset_scene(ns, tray_yaw_deg=45.0, block_rz_deg=None)
    world = ns.rig.world
    _assert_slot_grid_truth(world)
    outcomes, report = await run_card(ns, "s1a_rot_before_mapping", SIX_PLUS_ZERO)
    _assert_card_honest(ns, outcomes, world, "S1a")
    _attach_rows(res, world, outcomes, tag="S1a")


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


# 镜像分裂 + 七块满额（用户 2026-09-27 赛前夜点单）：红槽进主位可见组、两个其它槽
# wide-only、红块摆源区子位-only（镜像 split_visibility_red 的 main-only 干扰位），
# 第 1 步红块放进 wide-only 槽之一，六槽排满 + 青叠红块（第 7 块——粉渲染撞紫窗、
# 棕渲染 V=138 超窗顶 125，仿真只有青可用）。纯业务路线：orchestrator 语音全链。
async def split_mirror_7blocks(ns, res) -> None:
    """镜像分裂七块（finals rig）。

    seq1 红→wide-only 槽（双搜索：找块源区子位 + 找槽 wide 子位）；seq2 绿→红槽
    （首选位=wide，画面里红块已躺槽=同色已入槽候选，20mm 排除挡冒充——
    split_after_red_placed 的 wide 侧镜像）；seq3 橙→第二个 wide-only 槽；
    seq4~6 主位可见槽排满；seq7 青叠红块（承载在 wide 区）。
    """
    stack = ns
    world = stack.rig.world
    all_colors = [c.value for c in SLOT_COLORS]
    # 1) 板位姿：主位恰见 4 槽且含红槽，wide 位覆盖全部 6 槽。纯平移做不到
    # （平移出主位的列恒为 −x 侧 {红,绿}列，红槽必出主位）——板转 180° 后
    # {黄,紫}列进 wide-only 区、红槽留在主位组（探针实测 yaw180+(−0.060,0) 契约成立）
    tray_local = None
    wide_only: list[str] = []
    for dx, dy, yaw in (
        (-0.060, 0.0, 180.0),
        (-0.060, 0.0, -180.0),
        (-0.060, 0.080, 180.0),
        (-0.060, -0.080, 180.0),
        (-0.060, 0.105, 180.0),
    ):
        cand = _tray_local_at(stack, (dx, dy), yaw)
        main_vis = _visible_slot_colors(stack, TARGET_AREA_OBS, cand)
        wide_vis = _visible_slot_colors(stack, "target_sub_1", cand)
        if len(main_vis) == 4 and "red" in main_vis and set(wide_vis) >= set(all_colors) - set(main_vis):
            tray_local = cand
            wide_only = sorted(set(all_colors) - set(main_vis))
            break
    assert tray_local is not None, "未找到满足「主位 4 槽含红、wide 补全」的板偏移"
    world.set_tray_pose(tray_local[0], tray_local[1], tray_local[2])
    world.step(10)
    main_vis = _visible_slot_colors(stack, TARGET_AREA_OBS, tray_local)
    res.summary.append(f"镜像分裂契约：主位 {sorted(main_vis)}（{len(main_vis)}/6，红在主位） wide-only {wide_only}")

    # 2) 红块摆源区子位-only：source_sub_1 可见、主源位不可见，且不与其它块挤位
    src_pose = _waypoint_pose(stack, SOURCE_AREA_OBS)
    src_cam = _camera_xy(world, src_pose)
    red_xy = None
    for cand_xy in [
        (src_cam[0] + dx, src_cam[1] + dy)
        for dx, dy in ((-0.17, 0.0), (0.17, 0.0), (-0.15, 0.06), (0.15, -0.06), (-0.19, 0.03), (0.19, -0.03))
    ]:
        sub_ok = _block_corners_visible(stack, "source_sub_1", cand_xy, 0.0)
        main_ok = _block_corners_visible(stack, SOURCE_AREA_OBS, cand_xy, 0.0)
        if sub_ok and not main_ok:
            others = [world.block_pose(b) for b in world.blocks if b.color is not BlockColor.RED]
            if all(math.hypot(cand_xy[0] - p.x, cand_xy[1] - p.y) > 0.05 for p in others):
                red_xy = cand_xy
                break
    assert red_xy is not None, "未找到「子位可见/主位不可见」的红块摆位"
    red = next(b for b in world.blocks if b.color is BlockColor.RED)
    lx, ly = _base_to_local(world, red_xy[0], red_xy[1])
    world.set_block_pose(red, lx, ly, 0.0)
    world.step(10)
    res.summary.append(f"红块摆位：source_sub_1 可见 / 主源位不可见（局部 {lx:+.3f},{ly:+.3f}）")

    # 3) 卡：seq1 红→W1、seq2 绿→红槽、seq3 橙→W2、seq4~6 主位槽排列（避同色）、seq7 青叠红块
    w1, w2 = to_zh(wide_only[0]), to_zh(wide_only[1])
    main_slots = [to_zh(c) for c in all_colors if c not in wide_only]
    tail_sources = ["橙", "蓝", "黄", "紫"]
    tail_dests_pool = [w2] + [c for c in main_slots if c != "红"]
    card_tail = None
    from itertools import permutations

    for perm in permutations(tail_dests_pool):
        if all(s != d for s, d in zip(tail_sources, perm)):
            card_tail = list(zip(tail_sources, perm))
            break
    assert card_tail is not None, "尾部卡排列失败（避同色）"
    card = [
        AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color=w1),
        AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
        *[
            AssemblyTask(seq=i + 3, block_color=s, target_kind="tray", target_color=d)
            for i, (s, d) in enumerate(card_tail)
        ],
        AssemblyTask(seq=7, block_color="青", target_kind="block", target_color="红"),
    ]
    expected = {**{"红": w1, "绿": "红"}, **{s: d for s, d in card_tail}}
    res.summary.append("卡：红→" + w1 + " / 绿→红 / " + " / ".join(f"{s}→{d}" for s, d in card_tail) + " / 青叠红")

    # 4) orchestrator 语音全链（纯业务路线，无探针）
    images_before = set(stack.image_dir.glob("00_*"))
    stack.ctx.ai = _mock_ai_with(card)
    async with drive_orchestrator(stack.orch):
        await stack.speech.emit_wakeup()
        assert stack.orch.state is AgentState.WAITING
        await stack.speech.emit_asr("开始装配")
        await wait_until(
            lambda: (
                any(stack.evidence_dir.glob("report_task2_*"))
                and stack.orch.state in (AgentState.IDLE, AgentState.ERROR)
            ),
            timeout=480.0,
        )

    assert set(stack.image_dir.glob("00_*")) - images_before, "CAPTURE 未到达仿真（无新渲染图）"
    log_start = 0  # recorder 全程在案，站序证据直接过滤
    for module, action, data in stack.recorder.entries[log_start:]:
        if any(k in action for k in ("search", "preferred", "obs_skip", "recovery")):
            res.summary.append(f"[log] {module}/{action}: {data[:140]}")

    report = _load_report(stack.evidence_dir)
    if not any(f.endswith("task_done.wav") for f in stack.speech.files):
        logs = [f"{m}.{a}: {d}" for m, a, d in stack.recorder.entries]
        raise AssertionError(
            "任务未全成功：\n"
            + json.dumps(report, ensure_ascii=False, indent=2)
            + "\n=== 全量日志 ===\n"
            + "\n".join(logs)
            + "\n=== 播报 ===\n"
            + "\n".join(stack.speech.spoken)
        )

    # 5) 世界真值：六块各进指定槽（≤5mm）+ 青贴红块顶
    _assert_placed_accuracy(world, expected)
    red_pose = world.block_pose(red)
    cyan = next(b for b in world.blocks if b.color is BlockColor.CYAN)
    cyan_pose = world.block_pose(cyan)
    assert world.tray.slot_at(cyan.x, cyan.y) is not None, "青未落在任何槽 footprint 内"
    assert abs((cyan_pose.z - red_pose.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
        f"青底高未贴红顶：底高差 {(cyan_pose.z - red_pose.z) * 1000:.2f}mm"
    )
    stack_err = math.hypot(cyan_pose.x - red_pose.x, cyan_pose.y - red_pose.y)
    assert stack_err < 0.003, f"青红 XY 偏差 {stack_err * 1000:.2f}mm 超 3mm"
    # 站序机制证据：第 1 步双搜索必须真实发生（找块源区子位 + 找槽 wide 子位）
    logs_text = "\n".join(f"{m}.{a}: {d}" for m, a, d in stack.recorder.entries)
    assert "源区视觉搜索:红" in logs_text, "第 1 步未触发源区找块搜索（红块子位-only 布置失效？）"
    assert f"目标区视觉搜索:{w1}槽" in logs_text, f"第 1 步未触发找{w1}槽的站位搜索"
    assert report["success"] is True and report["completed"] == 7, "整卡 7 步未全完成"
    res.summary.append(f"SPLITM7: 镜像分裂七块全成——六槽排满 + 青叠红（XY {stack_err * 1000:.2f}mm）")


# ═══ 4+2 分裂同色危险家族（用户 2026-09-27 赛前夜点单：多组同色机关全过验证） ═══
# 板摆法实测只有两种可行（探针扫 35 组：2+4 结构挂载位盖不全，会有槽两站都看不到）：
#   A 板（yaw0, −0.060/+0.105）：主位 {橙,黄,蓝,紫}，红+绿槽挂载位-only
#   B 板（yaw180, −0.060/0）：主位 {红,橙,蓝,绿}，黄+紫槽挂载位-only
# 家族 = 板 × 同色机关（块先入主位槽后找同色挂载位槽 / 块入挂载位槽后找同色主位槽 /
# 双挂载位同框同色）× 颜色。全部：板开局摆好全程不动、块源区正常散摆（开局就抓）、
# 六槽排满 + 第 7 步青叠在同色块头上、orchestrator 语音全链零探针。


def _make_split_hazard(*, offset, yaw, wide_pair, steps, support_color, extra_profiles=None):
    """4+2 分裂同色危险家族工厂：steps = [(源块中文, 目标槽中文) × 6]。

    extra_profiles（可选）：{waypoint: [(色英文, H窗, S窗, V窗, area, median_hsv)]}
    ——决赛 rig 档案覆盖缺口注入（如近距紫外观），模拟真机「归中位档案采齐」
    操作后的状态；finals rig 一场景一 rig，注入无需恢复。"""

    async def _run(ns, res) -> None:
        stack = ns
        world = stack.rig.world
        all_colors = [c.value for c in SLOT_COLORS]
        tray_local = _tray_local_at(stack, offset, yaw)
        main_vis = _visible_slot_colors(stack, TARGET_AREA_OBS, tray_local)
        wide_vis = _visible_slot_colors(stack, "target_sub_1", tray_local)
        assert len(main_vis) == 4 and set(wide_vis) >= set(all_colors) - set(main_vis), (
            f"板契约破坏：main={sorted(main_vis)} wide={sorted(wide_vis)}"
        )
        assert sorted(set(all_colors) - set(main_vis)) == sorted(wide_pair), (
            f"wide-only 对 {sorted(set(all_colors) - set(main_vis))} ≠ 预期 {sorted(wide_pair)}"
        )
        world.set_tray_pose(tray_local[0], tray_local[1], tray_local[2])
        world.step(10)
        res.summary.append(f"契约：主位 {sorted(main_vis)}（4/6） wide-only {sorted(wide_pair)}")

        if extra_profiles:
            from embodied_agent.vision.opencv.color_profile import ColorSample

            store = stack.rig.backend.color_profiles
            for waypoint, entries in extra_profiles.items():
                for color_en, h_win, s_win, v_win, area, med in entries:
                    store.add_sample(
                        waypoint,
                        color_en,
                        ColorSample(ranges=[{"H": h_win, "S": s_win, "V": v_win}], area=area, median_hsv=med),
                    )
            res.summary.append(f"[注入] 补充档案: {sorted(extra_profiles)}（模拟归中位档案采齐）")

        expected = {src: dst for src, dst in steps}
        card = [
            AssemblyTask(seq=i + 1, block_color=src, target_kind="tray", target_color=dst)
            for i, (src, dst) in enumerate(steps)
        ]
        card.append(AssemblyTask(seq=7, block_color="青", target_kind="block", target_color=support_color))
        res.summary.append("卡：" + " / ".join(f"{s}→{d}" for s, d in steps) + f" / 青叠{support_color}")

        images_before = set(stack.image_dir.glob("00_*"))
        stack.ctx.ai = _mock_ai_with(card)
        async with drive_orchestrator(stack.orch):
            await stack.speech.emit_wakeup()
            assert stack.orch.state is AgentState.WAITING
            await stack.speech.emit_asr("开始装配")
            await wait_until(
                lambda: (
                    any(stack.evidence_dir.glob("report_task2_*"))
                    and stack.orch.state in (AgentState.IDLE, AgentState.ERROR)
                ),
                timeout=480.0,
            )
        assert set(stack.image_dir.glob("00_*")) - images_before, "CAPTURE 未到达仿真（无新渲染图）"
        # 任务后世界诊断（世界侧只读查询，非业务探针）：青块状态/位姿/吸盘持有——
        # 叠放失败归因用（挂吸盘 vs 落错位 vs 未检出）
        cyan_diag = next(b for b in world.blocks if b.color is BlockColor.CYAN)
        diag_pose = world.block_pose(cyan_diag)
        holding = getattr(world.toolhead, "holding", None)
        res.summary.append(
            f"[diag] 任务后世界：青 state={cyan_diag.state.value} "
            f"pos=({diag_pose.x * 1000:.1f},{diag_pose.y * 1000:.1f},{diag_pose.z * 1000:.1f})mm "
            f"吸盘持有={holding.color.value if holding is not None else '无'}"
        )
        for module, action, data in stack.recorder.entries:
            if any(k in action for k in ("search", "preferred")):
                res.summary.append(f"[log] {module}/{action}: {data[:130]}")

        report = _load_report(stack.evidence_dir)
        if not any(f.endswith("task_done.wav") for f in stack.speech.files):
            logs = [f"{m}.{a}: {d}" for m, a, d in stack.recorder.entries]
            raise AssertionError(
                "任务未全成功：\n"
                + json.dumps(report, ensure_ascii=False, indent=2)
                + "\n=== 全量日志 ===\n"
                + "\n".join(logs)
                + "\n=== 播报 ===\n"
                + "\n".join(stack.speech.spoken)
            )

        _assert_placed_accuracy(world, expected)
        support = next(b for b in world.blocks if b.color.value == to_en(support_color).lower())
        support_pose = world.block_pose(support)
        cyan = next(b for b in world.blocks if b.color is BlockColor.CYAN)
        cyan_pose = world.block_pose(cyan)
        assert abs((cyan_pose.z - support_pose.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
            f"青底高未贴{support_color}顶：差 {(cyan_pose.z - support_pose.z) * 1000:.2f}mm"
        )
        stack_err = math.hypot(cyan_pose.x - support_pose.x, cyan_pose.y - support_pose.y)
        assert stack_err < 0.003, f"青与{support_color} XY 偏差 {stack_err * 1000:.2f}mm 超 3mm"
        assert report["success"] is True and report["completed"] == 7, "整卡 7 步未全完成"
        res.summary.append(
            f"家族成员全成：六槽排满 + 青叠{support_color}（XY {stack_err * 1000:.2f}mm，"
            f"{support_color}块在{expected[support_color]}槽）"
        )

    return _run


# A 板（红+绿挂载位-only）三组：red_A = 版本一的 7 步满额版（红块先入主位蓝槽）
split_hazard_red_a = _make_split_hazard(
    offset=(-0.060, 0.105),
    yaw=0.0,
    wide_pair=("red", "green"),
    steps=[("红", "蓝"), ("绿", "红"), ("橙", "黄"), ("黄", "橙"), ("蓝", "紫"), ("紫", "绿")],
    support_color="红",
)
split_hazard_green_a = _make_split_hazard(
    offset=(-0.060, 0.105),
    yaw=0.0,
    wide_pair=("red", "green"),
    steps=[("绿", "黄"), ("橙", "绿"), ("红", "蓝"), ("蓝", "紫"), ("紫", "橙"), ("黄", "红")],
    support_color="绿",
)
split_cross_red_green_a = _make_split_hazard(
    offset=(-0.060, 0.105),
    yaw=0.0,
    wide_pair=("red", "green"),
    steps=[("红", "绿"), ("蓝", "红"), ("橙", "黄"), ("黄", "橙"), ("紫", "蓝"), ("绿", "紫")],
    support_color="红",
)
# B 板（黄+紫挂载位-only）四组
split_hazard_yellow_b = _make_split_hazard(
    offset=(-0.060, 0.0),
    yaw=180.0,
    wide_pair=("yellow", "purple"),
    steps=[("黄", "蓝"), ("橙", "黄"), ("红", "绿"), ("绿", "红"), ("蓝", "紫"), ("紫", "橙")],
    support_color="黄",
)
split_hazard_purple_b = _make_split_hazard(
    offset=(-0.060, 0.0),
    yaw=180.0,
    wide_pair=("yellow", "purple"),
    steps=[("紫", "橙"), ("黄", "紫"), ("红", "绿"), ("绿", "红"), ("蓝", "黄"), ("橙", "蓝")],
    support_color="紫",
)
split_hazard_blue_b = _make_split_hazard(
    offset=(-0.060, 0.0),
    yaw=180.0,
    wide_pair=("yellow", "purple"),
    steps=[("蓝", "紫"), ("橙", "蓝"), ("红", "绿"), ("绿", "红"), ("黄", "橙"), ("紫", "黄")],
    support_color="蓝",
)
split_cross_yellow_purple_b = _make_split_hazard(
    offset=(-0.060, 0.0),
    yaw=180.0,
    wide_pair=("yellow", "purple"),
    steps=[("黄", "紫"), ("红", "黄"), ("橙", "蓝"), ("绿", "红"), ("蓝", "绿"), ("紫", "橙")],
    support_color="黄",
)
# 近距紫外观档案注入版（用户提案：自构造档案验证 purple_b 失败 = 档案覆盖问题）：
# 实测近距渲染紫 H152~154 / S155~209 / V134~181（帧像素），窗口取实测+余量；
# 注入两目标站位 = 模拟真机「主位+归中位档案采齐」后的状态
_PURPLE_CLOSE_PROFILE = [
    ("PURPLE", (148, 158), (150, 215), (130, 190), 74000.0, (153, 180, 150)),
]
split_hazard_purple_profiled_b = _make_split_hazard(
    offset=(-0.060, 0.0),
    yaw=180.0,
    wide_pair=("yellow", "purple"),
    steps=[("紫", "橙"), ("黄", "紫"), ("红", "绿"), ("绿", "红"), ("蓝", "黄"), ("橙", "蓝")],
    support_color="紫",
    extra_profiles={
        TARGET_AREA_OBS: _PURPLE_CLOSE_PROFILE,
        "target_sub_1": _PURPLE_CLOSE_PROFILE,
    },
)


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


# ═══ 注册表（name → 描述 / rig 种类 / 场景函数） ═══


async def rot_initial_minus30(ns, res) -> None:
    """ROT-30：裁判初始摆放托盘 −30°（建图前）——开局建档+锚点对齐承载任意
    初始摆角（2026-09-27 赛前裁决：板只在建图前动）。"""
    _reset_scene(ns, tray_yaw_deg=-30.0, block_rz_deg=None)
    world = ns.rig.world
    _assert_slot_grid_truth(world)
    outcomes, report = await run_card(ns, "rot_initial_minus30", SIX_PLUS_ZERO)
    _assert_card_honest(ns, outcomes, world, "ROT-30")
    _attach_rows(res, world, outcomes, tag="ROT-30")


async def rot_initial_plus60(ns, res) -> None:
    """ROT+60：裁判初始摆放托盘 +60°——同 ROT-30 口径，另一象限。"""
    _reset_scene(ns, tray_yaw_deg=60.0, block_rz_deg=None)
    world = ns.rig.world
    _assert_slot_grid_truth(world)
    outcomes, report = await run_card(ns, "rot_initial_plus60", SIX_PLUS_ZERO)
    _assert_card_honest(ns, outcomes, world, "ROT+60")
    _attach_rows(res, world, outcomes, tag="ROT+60")


async def rot_initial_plus90(ns, res) -> None:
    """ROT+90：裁判初始摆放托盘 +90°——槽行列互换的极端摆角。"""
    _reset_scene(ns, tray_yaw_deg=90.0, block_rz_deg=None)
    world = ns.rig.world
    _assert_slot_grid_truth(world)
    outcomes, report = await run_card(ns, "rot_initial_plus90", SIX_PLUS_ZERO)
    _assert_card_honest(ns, outcomes, world, "ROT+90")
    _attach_rows(res, world, outcomes, tag="ROT+90")


async def arch_block_broken(ns, res) -> None:
    """ARCH-块：源区蓝块档案贴边失配（2026-09-27 事故族）——找块空检出触发
    默认阈值受控回退（#1891 同帧再认）。合法结局 = 完成或诚实失败（复检同色
    同框时唯一门拒是防串色的代价，宁拒不猜）；不变量 = 不崩、不误放。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    restore = _poison_profile(ns, SOURCE_AREA_OBS, "BLUE")
    try:
        world = ns.rig.world
        log_start = len(ns.recorder.entries)
        outcomes, report = await run_card(ns, "arch_block_broken", SIX_PLUS_ZERO)
        for module, action, data in ns.recorder.entries[log_start:]:
            if any(k in action for k in ("fallback", "search", "recovery", "place_failed", "optical_centering")):
                res.summary.append(f"[log] {module}/{action}: {data[:170]}")
        _assert_card_honest(ns, outcomes, world, "ARCH-BLOCK")
        completed = _completed(outcomes)
        honest = {
            "tray_not_found",
            "tray_pose_uncertain",
            "placement_failed",
            "sequence_error_before_pick",
            "block_not_found",
        }
        for outcome in outcomes:
            if outcome.status != "completed":
                assert outcome.reason in honest, f"中止原因 {outcome.reason} 非诚实集合"
        res.summary.append(f"ARCH-BLOCK: 蓝块档案贴边失配，完成 {len(completed)}/6（其余诚实失败）")
        _attach_rows(res, world, outcomes, tag="ARCH-BLOCK")
    finally:
        restore()


async def arch_tray_broken(ns, res) -> None:
    """ARCH-槽：目标区绿槽档案贴边失配——建图缺绿槽，紫→绿步先站位搜索、
    全失检后诚实 TRAY_NOT_FOUND 跳过。毒的是 target 侧档案键，同键也被复检
    共用（rig 特有撞车：绿块复检默认唯一门撞绿槽同框 → 诚实失败同样合法）；
    不变量 = 不崩、不误放、非完成步全部落在诚实集合。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    restore = _poison_profile(ns, TARGET_AREA_OBS, "GREEN")
    try:
        world = ns.rig.world
        outcomes, halted = await run_card_partial(ns, "arch_tray_broken", SIX_PLUS_ZERO)
        completed = _completed(outcomes)
        honest = {
            "tray_not_found",
            "tray_pose_uncertain",
            "placement_failed",
            "sequence_error_before_pick",
            "block_not_found",
        }
        for outcome in outcomes:
            if outcome.status != "completed":
                assert outcome.reason in honest, (
                    f"seq={outcome.seq} {outcome.source_color}→{outcome.target_color} "
                    f"中止原因 {outcome.reason} 非诚实集合"
                )
        assert completed, "全部步骤失败——毒化场景也应保住无撞车步骤"
        res.summary.append(f"ARCH-TRAY: 绿槽档案贴边失配，完成 {len(completed)}/6（其余诚实失败）")
        _attach_rows(res, world, outcomes, tag="ARCH-TRAY")
    finally:
        restore()


# 板平移三档卡（2026-09-27 用户问题验证：建图后步间板平移，第 2 步找蓝槽会怎样）
_DRIFT_CARD = (
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="绿"),
    AssemblyTask(seq=2, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=3, block_color="蓝", target_kind="tray", target_color="红"),
    AssemblyTask(seq=4, block_color="绿", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=5, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=6, block_color="紫", target_kind="tray", target_color="紫"),
)


async def _tray_drift_step2(ns, res, *, drift_m: tuple[float, float], tag: str) -> None:
    """建图 → 第1步红→绿成功 → 步间板平移 drift → 第2步起按实测槽位继续。

    验证命题（用户 2026-09-27 提问）：蓝色槽实测位置偏离建图经验
    几十毫米/几厘米/几十厘米时，放块到蓝槽会发生什么。合法结局 = 全部完成
    （每次找槽现拍现测，hint 择近 + 出画面换站位）或诚实 tray_not_found
    跳过；不变量 = 不崩、不误放。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    tx, ty, tyaw = _tray_local_at(ns, drift_m, 0.0)
    judge = {2: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    log_start = len(ns.recorder.entries)
    outcomes, halted = await run_card_partial(ns, tag, _DRIFT_CARD, judge=judge)
    for module, action, data in ns.recorder.entries[log_start:]:
        if any(k in action for k in ("search", "place_failed", "recovery", "skip", "optical_centering", "mapping")):
            res.summary.append(f"[log] {module}/{action}: {data[:150]}")
    completed = _completed(outcomes)
    honest = {"tray_not_found", "tray_pose_uncertain", "placement_failed", "sequence_error_before_pick"}
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, f"{tag}: 中止原因 {outcome.reason} 非诚实集合"
    step2 = next(o for o in outcomes if o.seq == 2)
    res.summary.append(
        f"{tag}: 板平移 ({drift_m[0]:+.3f},{drift_m[1]:+.3f})m，第2步橙→蓝 = {step2.status}"
        f"（{'实测槽位照常使用' if step2.status == 'completed' else step2.reason}），"
        f"总完成 {len(completed)}/6"
    )
    _attach_rows(res, world, outcomes, tag=tag)


async def tray_drift_30mm(ns, res) -> None:
    await _tray_drift_step2(ns, res, drift_m=(0.030, 0.0), tag="tray_drift_30mm")


async def tray_drift_80mm(ns, res) -> None:
    await _tray_drift_step2(ns, res, drift_m=(0.080, 0.0), tag="tray_drift_80mm")


async def tray_drift_300mm(ns, res) -> None:
    await _tray_drift_step2(ns, res, drift_m=(0.300, 0.0), tag="tray_drift_300mm")


# 板漂移后再找红槽四档（用户 2026-09-27 追问：第1步红→绿后板挪动，再找红槽
# 只见一个红色物体——已放红块是否冒充红槽）
_DRIFT_RED_CARD = (
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="绿"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
    AssemblyTask(seq=3, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=4, block_color="蓝", target_kind="tray", target_color="紫"),
    AssemblyTask(seq=5, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=6, block_color="紫", target_kind="tray", target_color="黄"),
)


async def _tray_drift_find_red(ns, res, *, drift_m: tuple[float, float], tag: str) -> None:
    """第1步红→绿入槽 → 步间板挪 drift → 第2步找红槽（画面可能只剩一个红色物体）。

    危险分支：已放红块随板挪出排除圈（20mm）且红槽恰出画面时，红块可能作为
    唯一候选冒充红槽。世界真值硬校验：凡记完成的入槽步，块必须在对应槽内
    （state=in_slot），叠在别的块上不算成功。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    tx, ty, tyaw = _tray_local_at(ns, drift_m, 0.0)
    judge = {2: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    log_start = len(ns.recorder.entries)
    outcomes, halted = await run_card_partial(ns, tag, _DRIFT_RED_CARD, judge=judge)
    for module, action, data in ns.recorder.entries[log_start:]:
        if any(k in action for k in ("search", "place_failed", "recovery", "skip")):
            res.summary.append(f"[log] {module}/{action}: {data[:150]}")
    honest = {"tray_not_found", "tray_pose_uncertain", "placement_failed", "sequence_error_before_pick"}
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, f"{tag}: 中止原因 {outcome.reason} 非诚实集合"
    # 世界真值硬校验：完成的入槽步必须真在槽里（防块叠块冒充成功）
    truth = {}
    summary_path = ns.base_dir / tag / "outcome_summary.json"
    import json as _json

    if summary_path.exists():
        data = _json.loads(summary_path.read_text(encoding="utf-8"))
        for name, blk in data.get("world_truth", {}).items():
            truth[name] = blk
        step2 = next(o for o in outcomes if o.seq == 2)
        res.summary.append(
            f"{tag}: 板平移 ({drift_m[0]:+.3f},{drift_m[1]:+.3f})m，第2步绿→红 = {step2.status}"
            f"（{'红槽实测照常使用' if step2.status == 'completed' else step2.reason}）"
        )
        if step2.status == "completed":
            green = truth.get("green", {})
            assert green.get("state") == "in_slot", (
                f"{tag}: 绿块记完成但状态 {green.get('state')}（疑似叠在红块上冒充入槽）"
            )
    _attach_rows(res, world, outcomes, tag=tag)
    # 强校验：凡记完成的入槽步，落点误差必须复检门量级（<10mm）——
    # 85mm 级误差 = 放错槽位/叠块冒充（2026-09-27 实测 drift_red_80mm 暴露）
    for row in res.detail.get("steps", res.detail.get("rows", [])):
        if row.get("status") == "completed" and row.get("err_mm") is not None:
            assert row["err_mm"] < 10.0, (
                f"{tag}: seq{row.get('seq')} 记完成但落点误差 {row['err_mm']:.1f}mm"
                "（放错槽/块叠块冒充红槽——已知洞：板漂移>排除圈且真槽出画面）"
            )


async def drift_red_5mm(ns, res) -> None:
    await _tray_drift_find_red(ns, res, drift_m=(0.0, 0.005), tag="drift_red_5mm")


async def drift_red_30mm(ns, res) -> None:
    await _tray_drift_find_red(ns, res, drift_m=(0.0, 0.030), tag="drift_red_30mm")


async def drift_red_80mm(ns, res) -> None:
    await _tray_drift_find_red(ns, res, drift_m=(0.0, 0.080), tag="drift_red_80mm")


async def drift_red_300mm(ns, res) -> None:
    await _tray_drift_find_red(ns, res, drift_m=(0.300, 0.0), tag="drift_red_300mm")


# 静态干扰物：红块自建图起躺在托盘旁（用户 2026-09-27 追问——与 S5 的区别：
# 干扰物在建图时就在场，不靠裁判步间搬入）
_STATIC_DECOY_CARD = (
    # 红块全场只当干扰物（躺托盘旁不被抓）——卡不安排红块步骤
    AssemblyTask(seq=1, block_color="蓝", target_kind="tray", target_color="红"),
    AssemblyTask(seq=2, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=3, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=4, block_color="绿", target_kind="tray", target_color="紫"),
    AssemblyTask(seq=5, block_color="紫", target_kind="tray", target_color="绿"),
)


async def static_decoy_red(ns, res) -> None:
    """红块摆到托盘旁台面（目标区视野内、非槽位、全程不动）→ 建图 → 第1步蓝→红。

    考察：建图时红色两候选（真槽+台面红块）歧义的处理，与找红槽的裁决。
    强校验：完成步 err<10mm（红块冒充红槽=放错位置必须被抓）。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    # 红块挪到托盘旁（局部系 +x 方向台面，避开板面），生产公开接口同裁判动作
    # 诱饵位复用 S5 定位（托盘局部 (0.10,0.11)——目标区画面内、板旁台面）
    lx, ly, _ = _decoy_block_pose(ns)
    red_block = next(block for block in world.blocks if block.color.value == "red")
    world.set_block_pose(red_block, lx, ly, 0.0)
    import math as _math

    decoy_dist_mm = _math.hypot((lx - world.tray.x) * 1000.0, (ly - world.tray.y) * 1000.0)
    res.summary.append(f"红块静态干扰位（局部 {lx:+.3f},{ly:+.3f}，距盘心 {decoy_dist_mm:.0f}mm）")
    assert decoy_dist_mm < 200.0, f"干扰物距盘心 {decoy_dist_mm:.0f}mm——不在托盘旁，实验不成立"
    log_start = len(ns.recorder.entries)
    outcomes, halted = await run_card_partial(ns, "static_decoy_red", _STATIC_DECOY_CARD)
    for module, action, data in ns.recorder.entries[log_start:]:
        if any(k in action for k in ("search", "place_failed", "recovery", "skip", "mapping", "ambiguous")):
            res.summary.append(f"[log] {module}/{action}: {data[:150]}")
    honest = {
        "tray_not_found",
        "tray_pose_uncertain",
        "placement_failed",
        "sequence_error_before_pick",
        "block_not_found",
    }
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, f"中止原因 {outcome.reason} 非诚实集合"
    _attach_rows(res, world, outcomes, tag="SDECOY")
    for row in res.detail.get("steps", res.detail.get("rows", [])):
        if row.get("status") == "completed" and row.get("err_mm") is not None:
            assert row["err_mm"] < 10.0, (
                f"static_decoy_red: seq{row.get('seq')} 记完成但落点误差 {row['err_mm']:.1f}mm（红块冒充红槽/放错槽）"
            )
    completed = _completed(outcomes)
    res.summary.append(f"SDECOY: 静态红块干扰，完成 {len(completed)}/6")


# 分裂视野 + 同色干扰（用户 2026-09-27 追问：红槽与红块分布在两个观察位，
# 找红槽时先到哪个位、会发生什么）
# 满额卡（用户要求全步测完）：5 入槽——同色干扰物占掉红块，6 入槽数学上排不满；
# 叠放步的青块不在 chain rig（属 finals rig，f1_finals_single_stack 已覆盖全链）
_SPLIT_CARD = (
    AssemblyTask(seq=1, block_color="蓝", target_kind="tray", target_color="红"),
    AssemblyTask(seq=2, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=3, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=4, block_color="绿", target_kind="tray", target_color="紫"),
    AssemblyTask(seq=5, block_color="紫", target_kind="tray", target_color="绿"),
)


async def split_visibility_red(ns, res) -> None:
    """主位只见 4 槽（红槽在 wide-only 区）+ 红块摆在主位-only 区 → 第1步找红槽。

    考察：先主位（唯一红色候选=干扰块，hint=建图红槽位在另一视野）时，
    择近/门是否拒绝远候选；主位拒绝后是否按站位序去 wide 找到真槽。
    强校验：完成步 err<10mm。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    # S3 同款偏移：主位 4/6、wide 6/6（红槽列入 wide-only）
    tray_base = _tray_local_at(ns, (-0.060, 0.105), 0.0)
    world.set_tray_pose(tray_base[0], tray_base[1], tray_base[2])
    main_vis = _visible_slot_colors(ns, TARGET_AREA_OBS, tray_base)
    wide_vis = _visible_slot_colors(ns, "target_sub_1", tray_base)
    res.summary.append(
        f"分裂视野契约：主位 {sorted(main_vis)}（{len(main_vis)}/6） wide {sorted(wide_vis)}（{len(wide_vis)}/6）"
    )
    assert "red" not in main_vis and "red" in wide_vis, "红槽未落在 wide-only 区——布置不成立"
    # 红块摆主位-only 区：主位相机 +x 侧（主位与 wide 相距 70mm，+x 远端为 main 独占）
    tgt_pose = _waypoint_pose(ns, TARGET_AREA_OBS)
    cam = _camera_xy(world, tgt_pose)
    decoy_candidates = [
        (cam[0] + dx, cam[1] + dy) for dx, dy in ((0.09, 0.0), (0.11, 0.02), (0.08, -0.03), (0.12, 0.0))
    ]
    decoy_xy = None
    for bx, by in decoy_candidates:
        if _block_corners_visible(ns, TARGET_AREA_OBS, (bx, by), 0.0) and not _block_corners_visible(
            ns, "target_sub_1", (bx, by), 0.0
        ):
            decoy_xy = (bx, by)
            break
    assert decoy_xy is not None, "未找到 main-only 干扰位——候选全部可见性不符"
    lx, ly = _base_to_local(world, decoy_xy[0], decoy_xy[1])
    red_block = next(b for b in world.blocks if b.color.value == "red")
    world.set_block_pose(red_block, lx, ly, 0.0)
    res.summary.append(f"红块干扰位：主位可见/wide 不可见（局部 {lx:+.3f},{ly:+.3f}）")
    log_start = len(ns.recorder.entries)
    outcomes, halted = await run_card_partial(ns, "split_visibility_red", _SPLIT_CARD)
    for module, action, data in ns.recorder.entries[log_start:]:
        if any(k in action for k in ("search", "place_failed", "recovery", "preferred", "primary")):
            res.summary.append(f"[log] {module}/{action}: {data[:150]}")
    honest = {
        "tray_not_found",
        "tray_pose_uncertain",
        "placement_failed",
        "sequence_error_before_pick",
        "block_not_found",
    }
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, f"中止原因 {outcome.reason} 非诚实集合"
    _attach_rows(res, world, outcomes, tag="SPLIT")
    for row in res.detail.get("steps", res.detail.get("rows", [])):
        if row.get("status") == "completed" and row.get("err_mm") is not None:
            assert row["err_mm"] < 10.0, (
                f"split_visibility_red: seq{row.get('seq')} 记完成但落点误差 {row['err_mm']:.1f}mm"
                "（主位干扰红块冒充红槽/放错槽）"
            )
    completed = _completed(outcomes)
    res.summary.append(f"SPLIT: 分裂视野+主位同色干扰，完成 {len(completed)}/5（满额：干扰物占红）")


# 分裂视野 + 已放同色块（用户 2026-09-27 追问②）：第 1 步红块先入主位可见的蓝槽，
# 之后第 2 步要求把绿块放进 wide-only 的真红槽。与 split_visibility_red 的本质差别：
# 主位画面里唯一的红色是**在板上的红块**——平面判据不再拦截（与槽印刷同貌），
# 防线只剩「已放块位置排除」一条；板不动 → 排除坐标不失效，理论安全（80mm 洞的
# 板不动版）。第 3 步复验另一个 wide-only 绿槽（此时首选位已是 wide）、第 4 步主位控制步
_SPLIT_PLACED_CARD = (
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
    AssemblyTask(seq=3, block_color="紫", target_kind="tray", target_color="绿"),
    AssemblyTask(seq=4, block_color="黄", target_kind="tray", target_color="橙"),
)


async def split_after_red_placed(ns, res) -> None:
    """主位只见 4 槽（红/绿槽 wide-only）+ 第 1 步红块入主位可见蓝槽 → 第 2 步搜红槽。

    考察：主位唯一红色候选 = 已入槽红块（板上，平面判据失效），是否被已放块位置
    排除挡住；排除后主位零候选 → 站位搜索去 wide 找到真红槽；绿块落真红槽。
    强校验：完成步 err<10mm（85mm 级误差 = 绿块放上红块头/放错槽）。"""
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    # 与 split_visibility_red 同款偏移：主位 4/6、wide 6/6（红/绿槽 wide-only）
    tray_base = _tray_local_at(ns, (-0.060, 0.105), 0.0)
    world.set_tray_pose(tray_base[0], tray_base[1], tray_base[2])
    main_vis = _visible_slot_colors(ns, TARGET_AREA_OBS, tray_base)
    wide_vis = _visible_slot_colors(ns, "target_sub_1", tray_base)
    res.summary.append(
        f"分裂视野契约：主位 {sorted(main_vis)}（{len(main_vis)}/6） wide {sorted(wide_vis)}（{len(wide_vis)}/6）"
    )
    assert "red" not in main_vis and "red" in wide_vis, "红槽未落在 wide-only 区——布置不成立"
    assert "blue" in main_vis, "蓝槽不在主位可见区——第 1 步红块入蓝槽的布置不成立"
    log_start = len(ns.recorder.entries)
    outcomes, halted = await run_card_partial(ns, "split_after_red_placed", _SPLIT_PLACED_CARD)
    for module, action, data in ns.recorder.entries[log_start:]:
        if any(k in action for k in ("search", "exclude", "place_failed", "recovery", "preferred", "primary")):
            res.summary.append(f"[log] {module}/{action}: {data[:150]}")
    honest = {
        "tray_not_found",
        "tray_pose_uncertain",
        "placement_failed",
        "sequence_error_before_pick",
        "block_not_found",
    }
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, f"中止原因 {outcome.reason} 非诚实集合"
    _assert_placed_accuracy(world, {"红": "蓝", "绿": "红", "紫": "绿", "黄": "橙"}, only=_completed(outcomes))
    _attach_rows(res, world, outcomes, tag="SPLIT2")
    for row in res.detail.get("steps", res.detail.get("rows", [])):
        if row.get("status") == "completed" and row.get("err_mm") is not None:
            assert row["err_mm"] < 10.0, (
                f"split_after_red_placed: seq{row.get('seq')} 记完成但落点误差 {row['err_mm']:.1f}mm"
                "（已入槽红块冒充红槽：绿块放上红块头/放错槽）"
            )
    completed = _completed(outcomes)
    res.summary.append(f"SPLIT2: 红块先入主位槽+后进 wide-only 红槽，完成 {len(completed)}/4")


SCENARIOS: dict[str, dict] = {
    "split_after_red_placed": dict(
        desc="分裂视野+已放同色块：第1步红块入主位蓝槽后，第2步绿块进 wide-only 真红槽（板上红块平面判据失效，只剩已放块位置排除）",
        rig="chain",
        fn=split_after_red_placed,
    ),
    "split_visibility_red": dict(
        desc="分裂视野：红槽仅 wide 可见+红块仅主位可见，第1步找红槽（站位顺序/远候选裁决）",
        rig="chain",
        fn=split_visibility_red,
    ),
    "static_decoy_red": dict(
        desc="静态干扰：红块自建图起躺托盘旁（非槽位、全程不动），第1步找红槽",
        rig="chain",
        fn=static_decoy_red,
    ),
    "drift_red_5mm": dict(desc="板漂移找红槽：+5mm（排除圈内，红块被正确排除）", rig="chain", fn=drift_red_5mm),
    "drift_red_30mm": dict(desc="板漂移找红槽：+30mm（双候选，hint 择近）", rig="chain", fn=drift_red_30mm),
    "drift_red_80mm": dict(desc="板漂移找红槽：+80mm（红槽贴边/出画面分支）", rig="chain", fn=drift_red_80mm),
    "drift_red_300mm": dict(desc="板漂移找红槽：+300mm（全出视野）", rig="chain", fn=drift_red_300mm),
    "tray_drift_30mm": dict(
        desc="板漂移验证：建图后步间板 +30mm，第2步找蓝槽（用户 2026-09-27 提问）",
        rig="chain",
        fn=tray_drift_30mm,
    ),
    "tray_drift_80mm": dict(
        desc="板漂移验证：步间板 +80mm",
        rig="chain",
        fn=tray_drift_80mm,
    ),
    "tray_drift_300mm": dict(
        desc="板漂移验证：步间板 +300mm（槽出主位画面，靠站位搜索）",
        rig="chain",
        fn=tray_drift_300mm,
    ),
    "rot_initial_minus30": dict(
        desc="鲁棒性：裁判初始摆盘 −30°（建图前，开局锚点对齐承载）",
        rig="chain",
        fn=rot_initial_minus30,
    ),
    "rot_initial_plus60": dict(
        desc="鲁棒性：裁判初始摆盘 +60°",
        rig="chain",
        fn=rot_initial_plus60,
    ),
    "rot_initial_plus90": dict(
        desc="鲁棒性：裁判初始摆盘 +90°（槽行列互换极端角）",
        rig="chain",
        fn=rot_initial_plus90,
    ),
    "arch_block_broken": dict(
        desc="鲁棒性：源区蓝块档案贴边失配——回退参与+诚实失败（2026-09-27 事故族；粗拍毒窗可命中邻色，抓放失败按诚实集合接纳）",
        rig="chain",
        fn=arch_block_broken,
    ),
    "arch_tray_broken": dict(
        desc="鲁棒性：目标区绿槽档案贴边失配——站位搜索后诚实跳过、5/6 完成",
        rig="chain",
        fn=arch_tray_broken,
    ),
    "s0_baseline": dict(desc="基线：真实挂载点位六块全成 + 检测/放置三自由度", rig="chain", fn=s0_baseline),
    "s1a_rot_before_mapping": dict(
        desc="托盘建图前 45°：槽角检出 + 放置对正", rig="chain", fn=s1a_tray_rotation_before_mapping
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
    "r2_source_partial": dict(
        desc="鲁棒性：源区拍不全（红/绿出主位，子站位可见）+ 步间裁判搬块换位换角",
        rig="chain",
        fn=r2_source_partial_search,
    ),
    "f1_finals_single_stack": dict(
        desc="总决赛九块单叠放 1+1：orchestrator 全链", rig="finals", fn=f1_finals_single_stack
    ),
    "split_mirror_7blocks": dict(
        desc="镜像分裂七块：红槽进主位组、两槽 wide-only、红块源区子位-only；红→wide 槽起步六槽排满 + 青叠红块（orchestrator 全链，无探针）",
        rig="finals",
        fn=split_mirror_7blocks,
    ),
    "split_hazard_red_a": dict(
        desc="4+2 家族 A 板（红绿挂载位-only）：红块先入主位蓝槽→找红槽（主位先看+排除+搜索）；版本一 7 步满额版",
        rig="finals",
        fn=split_hazard_red_a,
    ),
    "split_hazard_green_a": dict(
        desc="4+2 家族 A 板：绿块先入主位黄槽→找绿槽（挂载位-only）",
        rig="finals",
        fn=split_hazard_green_a,
    ),
    "split_cross_red_green_a": dict(
        desc="4+2 家族 A 板交叉：红块入挂载位绿槽→找红槽（双挂载位同框同色排除）",
        rig="finals",
        fn=split_cross_red_green_a,
    ),
    "split_hazard_yellow_b": dict(
        desc="4+2 家族 B 板（黄紫挂载位-only）：黄块先入主位蓝槽→找黄槽",
        rig="finals",
        fn=split_hazard_yellow_b,
    ),
    "split_hazard_purple_b": dict(
        desc="4+2 家族 B 板：紫块先入主位橙槽→找紫槽",
        rig="finals",
        fn=split_hazard_purple_b,
    ),
    "split_hazard_blue_b": dict(
        desc="4+2 家族 B 板：蓝块入挂载位紫槽→找蓝槽（主位组槽，首选位挂载位先看）",
        rig="finals",
        fn=split_hazard_blue_b,
    ),
    "split_cross_yellow_purple_b": dict(
        desc="4+2 家族 B 板交叉：黄块入挂载位紫槽→找黄槽（双挂载位同框同色排除）",
        rig="finals",
        fn=split_cross_yellow_purple_b,
    ),
    "split_hazard_purple_profiled_b": dict(
        desc="purple_b + 近距紫档案注入（模拟归中位档案采齐）——验证失败根因=档案覆盖",
        rig="finals",
        fn=split_hazard_purple_profiled_b,
    ),
}
