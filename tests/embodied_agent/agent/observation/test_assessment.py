# SPDX-License-Identifier: Apache-2.0
"""单帧区域评估与统一场景归类（issue #1333 W3a）：L0/L1 纯函数测试。

构造值对象 + 真实 AssemblyWorkspace（公开接口），锁方案 §7 九步归类与
三态（ok/unresolved/inconsistent）判据；拟合数学的 oracle 断言走
board_transform_from_anchors 对精确刚体对应关系的闭式解（复用数学的精度，
不复刻公式）。托盘几何真值复用 tests/agent testkit_data（85mm 网格）。
"""

from __future__ import annotations

import pytest
from assessment_testkit import (
    FAR_AWAY_XY,
    FRAME_ANGLE_DEG,
    SIX_SLOT_IDS,
    SIX_TRAY_COLORS,
    TRAY_COLOR_PRIORS,
    direct_slots_for,
    make_snapshot,
    make_workspace,
    occupy_slot,
    pixel_candidate,
    precheck,
    register_instances,
    six_direct_slots,
    slot_obs,
    snapshot_block,
)

from embodied_agent.agent.observation import (
    RegionStatus,
    SceneClassification,
    assess_block_area,
    assess_task_card,
    assess_tray_area,
    board_transform_from_anchors,
    candidates_by_color,
    classify_scene_candidates,
)
from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation
from robot_protocol.block_specs import top_size_mm_for


def _classify(workspace, tray_slots, *, color_candidates=None, snapshot=None):
    return classify_scene_candidates(
        color_candidates=color_candidates or {},
        tray_slots=tray_slots,
        workspace=workspace,
        snapshot=snapshot if snapshot is not None else make_snapshot(tray_slots=tray_slots),
    )


# ─── board_transform_from_anchors：锚点包装复用拟合数学（grilling 3/7 决议 4） ───


class TestBoardTransformFromAnchors:
    def test_insufficient_anchors_returns_none(self):
        """锚点不足（<3）诚实返回 None：两点相似变换有无穷多解。"""
        anchors = [
            (
                SlotObservation(x_m=0.30, y_m=0.40, frame_angle_deg=FRAME_ANGLE_DEG),
                SlotObservation(x_m=0.32, y_m=0.41, frame_angle_deg=None),
            ),
            (
                SlotObservation(x_m=0.385, y_m=0.40, frame_angle_deg=FRAME_ANGLE_DEG),
                SlotObservation(x_m=0.405, y_m=0.41, frame_angle_deg=None),
            ),
        ]
        assert board_transform_from_anchors(anchors) is None

    def test_recovers_rigid_motion_and_propagates_six_slots(self):
        """托盘整体平移 + 旋转 15°：锚点拟合恢复 M（闭式解 oracle 精度）+ 六槽传播。"""
        truth = BoardTransform(dx_m=0.02, dy_m=-0.01, rotation_deg=15.0, inlier_count=6, rms_residual_m=0.0)
        anchors = []
        for color, xy in TRAY_COLOR_PRIORS.items():
            base = SlotObservation(x_m=xy[0], y_m=xy[1], frame_angle_deg=FRAME_ANGLE_DEG)
            moved_x, moved_y = truth.apply_point(base.x_m, base.y_m)
            # 已确认方块标记式锚点：观测侧只提供中心，不提供托盘框角（方案 §6）
            anchors.append((base, SlotObservation(x_m=moved_x, y_m=moved_y, frame_angle_deg=None)))

        fitted = board_transform_from_anchors(anchors)

        assert fitted is not None
        assert fitted.dx_m == pytest.approx(truth.dx_m, abs=1e-9)
        assert fitted.dy_m == pytest.approx(truth.dy_m, abs=1e-9)
        assert fitted.rotation_deg == pytest.approx(truth.rotation_deg, abs=1e-9)
        assert fitted.rms_residual_m < 1e-9  # 精确对应关系下最小二乘残差为 0（oracle）
        assert fitted.inlier_count == 6
        # 六槽传播：拟合施加后基线槽位 = 观测位置（传播数学归 BoardTransform 施加器单点）
        for base, observed in anchors:
            propagated = fitted.apply_slot(base)
            assert propagated.x_m == pytest.approx(observed.x_m, abs=1e-9)
            assert propagated.y_m == pytest.approx(observed.y_m, abs=1e-9)


# ─── classify_scene_candidates：方案 §7 九步归类 ───


class TestClassifyScene:
    def test_six_empty_baseline_all_direct_ok(self):
        """六槽全空基线 + 六色各 1 候选落容差内 → 六槽 direct、blocks 空、ok。"""
        workspace = make_workspace()
        slots_in = six_direct_slots()

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        assert result.reason == ""
        assert tuple(slot.slot_id for slot in result.slots) == SIX_SLOT_IDS
        assert all(slot.source == "direct_color" and slot.visible for slot in result.slots)
        assert result.blocks == ()
        assert result.board_transform is not None
        assert result.board_transform.rms_residual_m < 1e-6

    def test_same_color_slot_and_block_not_deduplicated(self):
        """同色槽 + 同色方块（ORANGE=2：一落橙槽容差、一在托盘外）→ 槽 + 独立方块，不去重。"""
        workspace = make_workspace()
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", TRAY_COLOR_PRIORS["ORANGE"]))
        slots_in.append(slot_obs("ORANGE", FAR_AWAY_XY))

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_ORANGE"].source == "direct_color"
        assert len(result.blocks) == 1
        block = result.blocks[0]
        assert block.color == "ORANGE"
        assert block.center_xy_m == FAR_AWAY_XY
        assert block.region_roles == ("block_area",)
        assert block.instance_id == "obs_target:ORANGE"  # 无关联实例 → 稳定帧内 ID
        assert "未关联" in block.evidence_ids

    def test_occupied_slot_marker_and_occluded_slot_propagated(self):
        """已占用槽（block_on_slot CONFIRMED）+ 槽上候选 → 方块标记进 blocks；
        被遮挡槽（无候选）→ 构型传播补全 visible=False（照片基线第二张场景）。"""
        workspace = make_workspace()
        register_instances(workspace, {"INST_ORANGE_1": "ORANGE", "INST_GREEN_1": "GREEN"})
        occupy_slot(workspace, "INST_ORANGE_1", "GREEN")  # 橙块 → 绿槽
        occupy_slot(workspace, "INST_GREEN_1", "YELLOW")  # 绿块 → 黄槽（遮挡黄槽）
        # 直接观测：红/橙/蓝/紫槽 + 橙块标记在绿槽位置；黄槽被遮挡（YELLOW=0）、绿槽被橙块占据
        slots_in = direct_slots_for(["RED", "ORANGE", "BLUE", "PURPLE"])
        slots_in.append(slot_obs("ORANGE", TRAY_COLOR_PRIORS["GREEN"]))

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_GREEN"].source == "block_marker"
        assert slot_map["T_GREEN"].visible
        assert slot_map["T_GREEN"].center_xy_m == TRAY_COLOR_PRIORS["GREEN"]
        assert slot_map["T_YELLOW"].source == "propagated"
        assert not slot_map["T_YELLOW"].visible
        assert slot_map["T_YELLOW"].center_xy_m == pytest.approx(
            (TRAY_COLOR_PRIORS["YELLOW"][0], TRAY_COLOR_PRIORS["YELLOW"][1])
        )
        assert len(result.blocks) == 1
        marker = result.blocks[0]
        assert marker.instance_id == "INST_ORANGE_1"
        assert marker.color == "ORANGE"
        assert "tray_area" in marker.region_roles
        assert any("block_marker" in evidence for evidence in marker.evidence_ids)

    def test_anomalous_slot_interpreted_as_bare_slot(self):
        """anomalous 固连槽不按标记解释（4/7 决议 5）：滑出/偏离位置不可信——
        该槽同色裸槽候选照常直接解释（source=direct_color），滑出方块的标记色
        候选不被标记路径占用、退回独立块。"""
        workspace = make_workspace()
        register_instances(workspace, {"INST_CYAN_1": "CYAN"})
        occupy_slot(workspace, "INST_CYAN_1", "GREEN")
        workspace.mark_relation_anomalous(instance_id="INST_CYAN_1", reason="偏离")
        # 直接观测：红/橙/蓝/紫槽 + 绿槽（自身色候选照常）+ 滑出到远处的青块
        slots_in = direct_slots_for(["RED", "ORANGE", "BLUE", "PURPLE"])
        slots_in.append(slot_obs("GREEN", TRAY_COLOR_PRIORS["GREEN"]))
        slots_in.append(slot_obs("CYAN", FAR_AWAY_XY))

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_GREEN"].source == "direct_color"  # 裸槽直接解释，不吃标记
        assert slot_map["T_GREEN"].center_xy_m == TRAY_COLOR_PRIORS["GREEN"]
        cyan_blocks = [block for block in result.blocks if block.color == "CYAN"]
        assert len(cyan_blocks) == 1
        assert cyan_blocks[0].center_xy_m == FAR_AWAY_XY
        assert "block_area" in cyan_blocks[0].region_roles
        # 滑出青块经固连关系反查关联实例（outside_slot 滑出证据进 evidence）
        assert cyan_blocks[0].instance_id == "INST_CYAN_1"
        assert any(evidence.startswith("outside_slot:") for evidence in cyan_blocks[0].evidence_ids)

    def test_registered_instance_color_and_slot_color_coexist(self):
        """已登记实例色 + 槽自身色候选并存：绿槽有红块 CONFIRMED 关系，容差内
        红候选按方块标记解释、绿候选按裸槽直接解释——两者不互吞（生产标记色
        查询走 workspace.instance_color 单一登记源）。"""
        workspace = make_workspace()
        register_instances(workspace, {"INST_RED_1": "RED"})
        occupy_slot(workspace, "INST_RED_1", "GREEN")
        slots_in = direct_slots_for(["ORANGE", "YELLOW", "BLUE", "PURPLE"])
        slots_in.append(slot_obs("RED", TRAY_COLOR_PRIORS["GREEN"]))  # 红块标记在绿槽位
        slots_in.append(slot_obs("GREEN", TRAY_COLOR_PRIORS["GREEN"]))  # 绿槽自身色候选

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_GREEN"].source == "direct_color"
        assert slot_map["T_GREEN"].center_xy_m == TRAY_COLOR_PRIORS["GREEN"]
        marker = [block for block in result.blocks if block.color == "RED"]
        assert len(marker) == 1
        assert marker[0].instance_id == "INST_RED_1"
        assert "tray_area" in marker[0].region_roles

    def test_block_only_colors_never_become_slots(self):
        """青/粉/棕（CYAN/PINK/BROWN）只进物块候选；正方形质量门拦低质量候选。"""
        workspace = make_workspace()
        candidates = {
            "CYAN": (pixel_candidate("CYAN", (120.0, 80.0)), pixel_candidate("CYAN", (300.0, 90.0), quality=0.2)),
            "PINK": (pixel_candidate("PINK", (150.0, 90.0)),),
            "BROWN": (pixel_candidate("BROWN", (180.0, 95.0)),),
        }

        result = _classify(workspace, (), color_candidates=candidates)

        assert result.status == "ok"
        assert all(slot.color in set(SIX_TRAY_COLORS) for slot in result.slots)
        assert all(slot.source == "propagated" and not slot.visible for slot in result.slots)
        assert {block.color for block in result.blocks} == {"CYAN", "PINK", "BROWN"}
        cyan_blocks = [block for block in result.blocks if block.color == "CYAN"]
        assert len(cyan_blocks) == 1  # 低质量候选被正方形门拦下
        for block in result.blocks:
            assert block.region_roles == ("block_area",)
            assert block.center_xy_m is None  # 像素域候选：世界坐标未解算
            assert block.size_mm == top_size_mm_for(block.color)

    def test_same_color_two_candidates_in_tolerance_unresolved(self):
        """同色两候选都落槽容差内（真歧义）→ unresolved，歧义候选不猜实体。"""
        workspace = make_workspace()
        orange = TRAY_COLOR_PRIORS["ORANGE"]
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", (orange[0] + 0.008, orange[1])))
        slots_in.append(slot_obs("ORANGE", (orange[0] - 0.008, orange[1])))

        result = _classify(workspace, slots_in)

        assert result.status == "unresolved"
        assert "T_ORANGE" in result.reason
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_ORANGE"].source == "propagated"  # 歧义槽不猜，传播补全
        assert all(block.color != "ORANGE" for block in result.blocks)  # 歧义候选不进 blocks

    def test_frame_angle_contradiction_inconsistent(self):
        """锚点拟合矛盾（位置精确、框角集体跳 20°>交叉验证 8°）→ inconsistent。

        判据：锚点 6 个 ≥ MIN_FIT_ANCHORS 仍拟合失败 = 位置解与框角解是两个
        互不相容的板位姿（几何矛盾），区别于锚点不足（unresolved）。
        """
        workspace = make_workspace()
        slots_in = six_direct_slots(frame_angle_deg=FRAME_ANGLE_DEG + 20.0)

        result = _classify(workspace, slots_in)

        assert result.status == "inconsistent"
        assert "拟合失败" in result.reason

    def test_without_baseline_unresolved(self):
        """基线未建 → unresolved（reason 注明），不产出槽/块解释。"""
        workspace = make_workspace(baseline=False)

        result = _classify(workspace, six_direct_slots())

        assert result.status == "unresolved"
        assert "基线" in result.reason
        assert result.slots == ()
        assert result.blocks == ()

    def test_slid_out_block_associated_by_relation(self):
        """槽外同色独立候选 → 固连关系反查关联实例（滑出证据进 evidence）。"""
        workspace = make_workspace()
        register_instances(workspace, {"INST_RED_1": "RED"})
        occupy_slot(workspace, "INST_RED_1", "RED")
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "RED"])
        slots_in.append(slot_obs("RED", FAR_AWAY_XY))

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_RED"].source == "propagated"  # 红槽有固连但无候选：传播补全
        assert len(result.blocks) == 1
        block = result.blocks[0]
        assert block.instance_id == "INST_RED_1"  # 关系反查：该色已关联实例
        assert block.center_xy_m == FAR_AWAY_XY
        assert any(evidence.startswith("outside_slot:") for evidence in block.evidence_ids)

    def test_independent_block_associated_by_snapshot_entity(self):
        """无关系实例时，快照既有一致者（snapshot.blocks 同色）优先于帧内 ID。"""
        workspace = make_workspace()
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", TRAY_COLOR_PRIORS["ORANGE"]))
        slots_in.append(slot_obs("ORANGE", FAR_AWAY_XY))
        snapshot = make_snapshot(tray_slots=slots_in, blocks=(snapshot_block("INST_ORANGE_9", "ORANGE"),))

        result = _classify(workspace, slots_in, snapshot=snapshot)

        assert result.status == "ok"
        independents = [block for block in result.blocks if block.center_xy_m == FAR_AWAY_XY]
        assert len(independents) == 1
        assert independents[0].instance_id == "INST_ORANGE_9"
        assert any(evidence.startswith("snapshot_entity:") for evidence in independents[0].evidence_ids)


# ─── candidates_by_color：平铺候选按色分组（classify 入参组装单点） ───


class TestCandidatesByColor:
    def test_groups_by_color_preserving_order(self):
        """按英文色名分组且保持插入序（首现色序 + 组内候选序）。"""
        cands = (
            pixel_candidate("RED", (10.0, 10.0)),
            pixel_candidate("CYAN", (20.0, 20.0)),
            pixel_candidate("RED", (30.0, 30.0)),
            pixel_candidate("PINK", (40.0, 40.0)),
        )

        grouped = candidates_by_color(cands)

        assert tuple(grouped) == ("RED", "CYAN", "PINK")
        assert [c.center_px for c in grouped["RED"]] == [(10.0, 10.0), (30.0, 30.0)]
        assert [c.center_px for c in grouped["CYAN"]] == [(20.0, 20.0)]
        assert [c.center_px for c in grouped["PINK"]] == [(40.0, 40.0)]

    def test_empty_input_returns_empty_dict(self):
        assert candidates_by_color(()) == {}


# ─── assess_tray_area：托盘区单帧评估（自适应证据闸） ───


class TestAssessTrayArea:
    def test_confirmed_with_full_constellation(self):
        workspace = make_workspace()
        slots_in = six_direct_slots()
        classification = _classify(workspace, slots_in)

        result = assess_tray_area(make_snapshot(tray_slots=slots_in), classification)

        assert result.status is RegionStatus.CONFIRMED
        assert result.confidence == pytest.approx(1.0)
        assert result.site_ids == ("obs_target",)
        assert result.role == "tray_area"

    def test_candidate_with_partial_evidence(self):
        workspace = make_workspace()
        slots_in = direct_slots_for(["RED", "BLUE"])
        classification = _classify(workspace, slots_in)

        result = assess_tray_area(make_snapshot(tray_slots=slots_in), classification)

        assert result.status is RegionStatus.CANDIDATE
        assert result.confidence == pytest.approx(2 / 6)

    def test_unresolved_with_zero_anchors(self):
        workspace = make_workspace()
        classification = _classify(workspace, ())

        result = assess_tray_area(make_snapshot(), classification)

        assert result.status is RegionStatus.UNRESOLVED
        assert "锚点不足" in result.reason

    def test_inconsistent_inherited_from_classification(self):
        workspace = make_workspace()
        slots_in = six_direct_slots(frame_angle_deg=FRAME_ANGLE_DEG + 20.0)
        classification = _classify(workspace, slots_in)

        result = assess_tray_area(make_snapshot(tray_slots=slots_in), classification)

        assert result.status is RegionStatus.INCONSISTENT

    def test_rms_over_gate_downgrades_to_candidate(self):
        """拟合已过但 RMS 超闸 → 降级 candidate（幸存噪声不是互斥证据，不判矛盾）。"""
        classification = SceneClassification(
            slots=tuple(six_direct_slots()),
            blocks=(),
            status="ok",
            reason="",
            board_transform=BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.05),
        )

        result = assess_tray_area(make_snapshot(), classification)

        assert result.status is RegionStatus.CANDIDATE
        assert "RMS" in result.reason

    def test_snapshot_only_assessment(self):
        """classification=None：直接评估快照槽观测（无拟合可校验）。"""
        result = assess_tray_area(make_snapshot(tray_slots=six_direct_slots()))
        assert result.status is RegionStatus.CONFIRMED

        result = assess_tray_area(make_snapshot())
        assert result.status is RegionStatus.UNRESOLVED

    def test_cyan_direct_candidate_not_counted_as_anchor(self):
        """改动 1 后托盘点帧的 T_CYAN 世界候选（source=direct_color）不是托盘区
        确认锚点：颜色过滤只数 TRAY_SLOT_COLORS 槽——三槽色 + 一青 → matched=3
        → candidate（不过滤则会误判 matched=4 → confirmed）。"""
        slots = direct_slots_for(["RED", "BLUE", "GREEN"])
        slots.append(slot_obs("CYAN", TRAY_COLOR_PRIORS["RED"]))

        result = assess_tray_area(make_snapshot(tray_slots=slots))

        assert result.status is RegionStatus.CANDIDATE
        assert result.confidence == pytest.approx(3 / 4)


# ─── assess_block_area：物块区单帧评估 ───


class TestAssessBlockArea:
    def test_confirmed_with_independent_block(self):
        workspace = make_workspace()
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", TRAY_COLOR_PRIORS["ORANGE"]))
        slots_in.append(slot_obs("ORANGE", FAR_AWAY_XY))
        classification = _classify(workspace, slots_in)

        result = assess_block_area(make_snapshot(tray_slots=slots_in), classification)

        assert result.status is RegionStatus.CONFIRMED
        assert result.role == "block_area"
        assert result.site_ids == ("obs_target",)

    def test_zero_candidates_unresolved_not_inconsistent(self):
        """单帧零候选不作负语义结论：unresolved，绝不 inconsistent。"""
        workspace = make_workspace()
        classification = _classify(workspace, ())

        result = assess_block_area(make_snapshot(), classification)

        assert result.status is RegionStatus.UNRESOLVED
        assert result.status is not RegionStatus.INCONSISTENT

    def test_snapshot_only_at_most_candidate(self):
        """classification=None：无槽位排除校验，最高 candidate。"""
        result = assess_block_area(make_snapshot(blocks=(snapshot_block("INST_1", "CYAN"),)))
        assert result.status is RegionStatus.CANDIDATE

        result = assess_block_area(make_snapshot())
        assert result.status is RegionStatus.UNRESOLVED


# ─── assess_task_card：任务卡阶段预检门控 ───


class TestAssessTaskCard:
    def test_precheck_passed_confirmed(self):
        snapshot = make_snapshot(task_card_precheck=precheck(matches=True))

        result = assess_task_card(snapshot, expected_task="task_card_1")

        assert result.status is RegionStatus.CONFIRMED
        assert result.role == "task_card_1"

    def test_precheck_missing_unresolved(self):
        result = assess_task_card(make_snapshot(), expected_task="task_card_2")
        assert result.status is RegionStatus.UNRESOLVED
        assert result.role == "task_card_2"

    def test_precheck_quality_failure_unresolved(self):
        """卡不可读/不完整 → 预检失败 → unresolved（换点/补拍，不作负语义结论）。"""
        snapshot = make_snapshot(
            task_card_precheck=precheck(matches=True, readable=False, issues=("模糊",), reason="光照不足")
        )

        result = assess_task_card(snapshot, expected_task="task_card_1")

        assert result.status is RegionStatus.UNRESOLVED
        assert "预检失败" in result.reason

    def test_stage_mismatch_inconsistent(self):
        """卡可见可读但不是当前阶段目标卡 → 预检结果与阶段要求不一致 → inconsistent。"""
        snapshot = make_snapshot(task_card_precheck=precheck(matches=False))

        result = assess_task_card(snapshot, expected_task="task_card_2")

        assert result.status is RegionStatus.INCONSISTENT
