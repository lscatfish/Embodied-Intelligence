# SPDX-License-Identifier: Apache-2.0
"""单帧区域评估与统一场景归类（issue #1333 W3a + #1331 W3）：L0/L1 纯函数测试。

构造值对象 + 真实 AssemblyWorkspace（公开接口），锁方案 §7 候选类型解释与板先
拟合、三态（ok/unresolved/inconsistent）判据与 #1331 结构化歧义/板事件；不再断言
``site_id:color`` 身份公式（身份归 association，issue #1331 W3）。拟合数学的
oracle 断言走 board_transform_from_anchors 对精确刚体对应关系的闭式解（复用数学
的精度，不复刻公式）。托盘几何真值复用 tests/agent testkit_data（85mm 网格）。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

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
    precheck,
    register_instances,
    six_direct_slots,
    slot_obs,
    slot_priors,
)
from testkit_data import tray_baseline_submission

# 复用 tray_profile 域测试档案工厂（85mm 2×3 网格局部坐标单一事实源，#1376）
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tray_profile"))
from dataclasses import replace

from tray_profile_testkit import make_profile  # noqa: E402

from embodied_agent.agent.observation import (
    BoardMotionVerdict,
    RegionStatus,
    SceneClassification,
    assess_block_area,
    assess_task_card,
    assess_tray_area,
    associate_block_candidates,
    board_motion_verdict,
    board_transform_from_anchors,
    classify_scene_candidates,
    finalize_scene_classification,
    match_slots_to_profile,
    recheck_board_state,
)
from embodied_agent.agent.tray_profile import TRAY_PROFILE_SLOT_IDS
from embodied_agent.calibration.board.pose import BoardTransform, SlotObservation
from robot_protocol.block_specs import top_size_mm_for
from robot_protocol.placement_math import wrap_yaw_deviation_deg


def _classify(workspace, tray_slots, *, snapshot=None):
    """分类层入口：workspace 一次性导出不可变 context 后归类（纯函数）。"""
    snap = snapshot if snapshot is not None else make_snapshot(tray_slots=tray_slots)
    return classify_scene_candidates(snapshot=snap, context=workspace.observation_context())


def _classify_with_profile(workspace, tray_slots, *, profile, snapshot=None):
    """无容差路径入口（#1380/#1373）：context 注入档案（对齐生产 explorer 会话
    注入），baseline_transform 由 workspace.observation_context 导出。"""
    snap = snapshot if snapshot is not None else make_snapshot(tray_slots=tray_slots)
    context = replace(workspace.observation_context(), profile=profile)
    return classify_scene_candidates(snapshot=snap, context=context)


def _finalize(workspace, tray_slots, *, snapshot=None, tracks=()):
    """最终分类入口：归类 + 空/给定历史轨迹关联 + 合并（产 SceneClassification）。"""
    snap = snapshot if snapshot is not None else make_snapshot(tray_slots=tray_slots)
    candidate_cls = classify_scene_candidates(snapshot=snap, context=workspace.observation_context())
    association = associate_block_candidates(
        candidates=candidate_cls.block_candidates,
        tracks=tracks,
        relation_hints=workspace.observation_context().relations,
        board_transform=candidate_cls.board_transform,
        revision=snap.snapshot_revision,
    )
    return finalize_scene_classification(candidate_cls, association)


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


# ─── match_slots_to_profile：候选对静态构型档案联合匹配（#1339 W2，L0 纯函数） ───


class TestMatchSlotsToProfile:
    """两轮法联合匹配：85mm 网格局部档案 + 整体旋转平移合成世界候选（oracle =
    ``BoardTransform.apply_point``，复用生产数学不复刻公式）。"""

    TRUTH = BoardTransform(dx_m=0.05, dy_m=-0.03, rotation_deg=12.0, inlier_count=6, rms_residual_m=0.0)

    def _world_candidate(self, local, *, offset_xy=(0.0, 0.0), source="direct_color"):
        """档案局部槽经真值刚体变换合成为该槽世界候选（可整体偏移/换来源）。"""
        x, y = self.TRUTH.apply_point(local.x_m, local.y_m)
        angle = (
            None
            if local.direction_deg is None
            else wrap_yaw_deviation_deg(local.direction_deg + self.TRUTH.rotation_deg)
        )
        return slot_obs(
            local.slot_id.removeprefix("T_"),
            (x + offset_xy[0], y + offset_xy[1]),
            frame_angle_deg=angle,
            source=source,
        )

    def _candidates(self, *, skip_colors=(), offset_by_color=None, source_by_color=None):
        """六槽档案世界候选合成（可跳色 / 按色整体偏移 / 按色换候选来源）。"""
        profile = make_profile()
        extras = []
        for local in profile.slots:
            color = local.slot_id.removeprefix("T_")
            if color in skip_colors:
                continue
            offset = (offset_by_color or {}).get(color, (0.0, 0.0))
            source = (source_by_color or {}).get(color, "direct_color")
            extras.append(self._world_candidate(local, offset_xy=offset, source=source))
        return profile, extras

    def test_six_direct_hits_full_match(self):
        """a. 六槽全直接命中单帧：ok、matched=6、零传播，local→world 拟合恢复真值。"""
        profile, candidates = self._candidates()

        result = match_slots_to_profile(candidates=candidates, profile=profile)

        assert result.status == "ok"
        assert result.reason == ""
        assert result.matched_slot_ids == TRAY_PROFILE_SLOT_IDS
        assert all(slot.source == "direct_color" and slot.visible for slot in result.slots)
        assert result.board_transform is not None
        assert result.board_transform.dx_m == pytest.approx(self.TRUTH.dx_m, abs=1e-6)
        assert result.board_transform.dy_m == pytest.approx(self.TRUTH.dy_m, abs=1e-6)
        assert result.board_transform.rotation_deg == pytest.approx(self.TRUTH.rotation_deg, abs=1e-6)
        assert result.board_transform.inlier_count == 6

    def test_partial_direct_propagates_missing(self):
        """b. 3 direct + 3 propagated：传播槽 source/visible/中心=拟合传播位置
        （mm 级断言）、方向随旋转折叠。"""
        profile, candidates = self._candidates(skip_colors=("GREEN", "BLUE", "PURPLE"))

        result = match_slots_to_profile(candidates=candidates, profile=profile)

        assert result.status == "ok"
        assert result.matched_slot_ids == TRAY_PROFILE_SLOT_IDS[:3]
        propagated = {slot.slot_id: slot for slot in result.slots if slot.source == "propagated"}
        assert set(propagated) == {"T_GREEN", "T_BLUE", "T_PURPLE"}
        local_by_id = {slot.slot_id: slot for slot in profile.slots}
        for slot_id, slot in propagated.items():
            assert not slot.visible
            expected_x, expected_y = self.TRUTH.apply_point(local_by_id[slot_id].x_m, local_by_id[slot_id].y_m)
            assert slot.center_xy_m[0] == pytest.approx(expected_x, abs=1e-3)
            assert slot.center_xy_m[1] == pytest.approx(expected_y, abs=1e-3)
            # 传播槽证据标签（Spec-P3 决议五.3 逐槽记录）：含档案 revision 与终拟合 RMS
            assert slot.evidence_ids == (f"propagated:{slot_id}:rev{profile.revision}:rms0.0mm",)
        green_direction = local_by_id["T_GREEN"].direction_deg
        assert propagated["T_GREEN"].frame_angle_deg == pytest.approx(
            wrap_yaw_deviation_deg(green_direction + self.TRUTH.rotation_deg), abs=1e-6
        )

    def test_same_color_two_candidates_picks_fitting_one(self):
        """c. 同色双候选一合一不合：选合者，另一候选不进 slots（独立信息）。"""
        profile, candidates = self._candidates()
        orange_local = next(slot for slot in profile.slots if slot.slot_id == "T_ORANGE")
        far = self._world_candidate(orange_local, offset_xy=(0.10, 0.0))  # 100mm 外
        candidates = [obs for obs in candidates if obs.color != "ORANGE"]
        candidates.extend([self._world_candidate(orange_local), far])

        result = match_slots_to_profile(candidates=candidates, profile=profile)

        assert result.status == "ok"
        assert result.matched_slot_ids == TRAY_PROFILE_SLOT_IDS
        slot_map = {slot.slot_id: slot for slot in result.slots}
        fitted = self.TRUTH.apply_point(orange_local.x_m, orange_local.y_m)
        assert slot_map["T_ORANGE"].center_xy_m == pytest.approx(fitted, abs=1e-6)
        assert all(slot.center_xy_m != pytest.approx(far.center_xy_m, abs=1e-3) for slot in result.slots)

    def test_same_color_two_close_candidates_unresolved(self):
        """d. 同色双候选都落预测容差内且距离差 < 容差一半 → unresolved（不猜）。"""
        profile, candidates = self._candidates()
        orange_local = next(slot for slot in profile.slots if slot.slot_id == "T_ORANGE")
        predicted = self.TRUTH.apply_point(orange_local.x_m, orange_local.y_m)
        near = (predicted[0] - 0.008, predicted[1]), (predicted[0] + 0.008, predicted[1])
        candidates = [obs for obs in candidates if obs.color != "ORANGE"]
        candidates.extend(slot_obs("ORANGE", xy, frame_angle_deg=None) for xy in near)

        result = match_slots_to_profile(candidates=candidates, profile=profile)

        assert result.status == "unresolved"
        assert "无法区分" in result.reason
        assert result.slots == ()
        assert result.matched_slot_ids == ()

    def test_insufficient_unique_anchors_unresolved(self):
        """e. 唯一候选槽 < 3 → unresolved（锚点不足，不判矛盾）。"""
        profile, candidates = self._candidates(skip_colors=("YELLOW", "GREEN", "BLUE", "PURPLE"))

        result = match_slots_to_profile(candidates=candidates, profile=profile)

        assert result.status == "unresolved"
        assert "锚点不足" in result.reason
        assert result.board_transform is None

    def test_contradicting_constellation_inconsistent(self):
        """f. 候选构型与档案矛盾（半数槽整体移位 50mm，3v3 对半分裂不可由同一
        刚体解释）→ inconsistent。"""
        profile, candidates = self._candidates(
            offset_by_color={"GREEN": (0.05, 0.0), "BLUE": (0.05, 0.0), "PURPLE": (0.05, 0.0)}
        )

        result = match_slots_to_profile(candidates=candidates, profile=profile)

        assert result.status == "inconsistent"
        assert "PROFILE_MISMATCH" in result.reason or "刚体" in result.reason
        assert result.slots == ()

    def test_candidate_order_irrelevant(self):
        """g. 候选顺序打乱结果不变（确定性输出）。"""
        profile, candidates = self._candidates()
        baseline = match_slots_to_profile(candidates=candidates, profile=profile)
        shuffled = match_slots_to_profile(candidates=list(reversed(candidates)), profile=profile)

        assert shuffled.status == baseline.status == "ok"
        assert shuffled.matched_slot_ids == baseline.matched_slot_ids
        assert [slot.center_xy_m for slot in shuffled.slots] == [slot.center_xy_m for slot in baseline.slots]

    def test_block_marker_candidates_are_anchors(self):
        """h. block_marker 候选可作锚点（验收句「固连方块作锚点」，#1333 决议四.2
        「有效锚点 = 可见槽 + 确认固连标记」；残盘/复检后手场景——开局无固连
        关系）：3 direct + 3 block_marker 全命中 → ok、matched=6，来源透传。"""
        profile, candidates = self._candidates(
            source_by_color={"GREEN": "block_marker", "BLUE": "block_marker", "PURPLE": "block_marker"}
        )

        result = match_slots_to_profile(candidates=candidates, profile=profile)

        assert result.status == "ok"
        assert result.matched_slot_ids == TRAY_PROFILE_SLOT_IDS
        sources = {slot.slot_id: slot.source for slot in result.slots}
        assert {sources["T_RED"], sources["T_ORANGE"], sources["T_YELLOW"]} == {"direct_color"}
        assert {sources["T_GREEN"], sources["T_BLUE"], sources["T_PURPLE"]} == {"block_marker"}

    def test_marker_occlusion_mix_propagates_hidden_slot(self):
        """i. 「5 命中（direct/block_marker 混合）+ 1 传播」全遮挡组合（验收句
        「全槽被已确认方块遮挡」的最小近似）：3 direct + 2 block_marker + 1 色全帧
        缺席 → ok、matched=5、缺席槽传播补全（visible=False）。"""
        profile, candidates = self._candidates(
            skip_colors=("PURPLE",),
            source_by_color={"GREEN": "block_marker", "BLUE": "block_marker"},
        )

        result = match_slots_to_profile(candidates=candidates, profile=profile)

        assert result.status == "ok"
        assert len(result.matched_slot_ids) == 5
        propagated = {slot.slot_id: slot for slot in result.slots if slot.source == "propagated"}
        assert set(propagated) == {"T_PURPLE"}
        assert propagated["T_PURPLE"].visible is False
        local_by_id = {slot.slot_id: slot for slot in profile.slots}
        expected = self.TRUTH.apply_point(local_by_id["T_PURPLE"].x_m, local_by_id["T_PURPLE"].y_m)
        assert propagated["T_PURPLE"].center_xy_m == pytest.approx(expected, abs=1e-3)


# ─── classify_scene_candidates：方案 §7 候选类型解释 + 板先拟合（issue #1331 W3） ───


class TestClassifyScene:
    def test_six_empty_baseline_all_direct_ok(self):
        """六槽全空基线 + 六色各 1 候选落容差内 → 六槽 direct、块候选空、ok。"""
        workspace = make_workspace()
        slots_in = six_direct_slots()

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        assert result.reason == ""
        assert tuple(slot.slot_id for slot in result.slots) == SIX_SLOT_IDS
        assert all(slot.source == "direct_color" and slot.visible for slot in result.slots)
        assert result.block_candidates == ()
        assert result.ambiguities == ()
        assert result.board_transform is not None
        assert result.board_transform.rms_residual_m < 1e-6

    def test_same_color_slot_and_block_not_deduplicated(self):
        """同色槽 + 同色方块（ORANGE=2：一落橙槽容差、一在托盘外）→ 槽 + 独立
        方块候选，不去重；候选解释不产生实例身份（身份归关联模块）。"""
        workspace = make_workspace()
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", TRAY_COLOR_PRIORS["ORANGE"]))
        slots_in.append(slot_obs("ORANGE", FAR_AWAY_XY))

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_ORANGE"].source == "direct_color"
        assert len(result.block_candidates) == 1
        block = result.block_candidates[0]
        assert block.color == "ORANGE"
        assert block.center_xy_m == FAR_AWAY_XY
        assert block.region_roles == ("block_area",)
        assert block.size_mm == top_size_mm_for("ORANGE")

    def test_occupied_slot_marker_and_occluded_slot_propagated(self):
        """已占用槽（block_on_slot CONFIRMED）+ 槽上候选 → 方块标记候选进
        block_candidates（region_roles 含 tray_area）；被遮挡槽（无候选）→ 构型
        传播补全 visible=False。"""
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
        assert len(result.block_candidates) == 1
        marker = result.block_candidates[0]
        assert marker.color == "ORANGE"
        assert "tray_area" in marker.region_roles
        assert any("block_marker" in evidence for evidence in marker.evidence_ids)

    def test_anomalous_slot_interpreted_as_bare_slot(self):
        """anomalous 固连槽不按标记解释（4/7 决议 5 + #1331 §七.3）：滑出/偏离
        位置不可信——该槽同色裸槽候选照常直接解释（source=direct_color），滑出
        方块的标记色候选不被标记路径占用、退回独立方块候选。"""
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
        cyan_blocks = [block for block in result.block_candidates if block.color == "CYAN"]
        assert len(cyan_blocks) == 1
        assert cyan_blocks[0].center_xy_m == FAR_AWAY_XY
        assert "block_area" in cyan_blocks[0].region_roles

    def test_registered_instance_color_and_slot_color_coexist(self):
        """已登记实例色 + 槽自身色候选并存：绿槽有红块 CONFIRMED 关系，容差内
        红候选按方块标记候选解释、绿候选按裸槽直接解释——两者不互吞。"""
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
        marker = [block for block in result.block_candidates if block.color == "RED"]
        assert len(marker) == 1
        assert "tray_area" in marker[0].region_roles

    def test_block_only_colors_world_candidates_become_blocks(self):
        """青/粉/棕（CYAN/PINK/BROWN）世界系候选只进物块候选（九色统一走
        detect_observation 世界系候选，#1331 W3 删除像素候选再造块分支）。"""
        workspace = make_workspace()
        slots_in = six_direct_slots()
        far_away = [slot_obs(color, FAR_AWAY_XY) for color in ("CYAN", "PINK", "BROWN")]

        result = _classify(workspace, slots_in + far_away)

        assert result.status == "ok"
        assert all(slot.color in set(SIX_TRAY_COLORS) for slot in result.slots)
        assert {block.color for block in result.block_candidates} == {"CYAN", "PINK", "BROWN"}
        for block in result.block_candidates:
            assert block.region_roles == ("block_area",)
            assert block.center_xy_m == FAR_AWAY_XY  # 世界系候选已解算中心
            assert block.size_mm == top_size_mm_for(block.color)

    def test_pixel_candidates_do_not_create_second_entities(self):
        """像素 color_candidates 不再生成第二实体：快照只有像素候选（无世界系
        槽观测）时无块候选可解释——像素候选只作原始证据，不产生确定实体。"""
        from embodied_agent.vision.models import ColorCandidate

        workspace = make_workspace()
        snapshot = make_snapshot(
            tray_slots=(),
            color_candidates=(
                ColorCandidate(
                    color="CYAN",
                    center_px=(100.0, 100.0),
                    corners_px=(),
                    area_px=2500.0,
                    angle_deg=0.0,
                    quality=0.9,
                    candidate_id="s:1:0",
                ),
            ),
        )

        result = _classify(workspace, (), snapshot=snapshot)

        assert result.status == "ok"
        assert result.block_candidates == ()
        assert all(slot.source == "propagated" for slot in result.slots)

    def test_same_color_two_candidates_in_tolerance_conflict(self):
        """同色两候选都落槽容差内（#1339 W4 决议七：按比赛场景解释为同色槽+同色
        物块）→ 产 SlotBlockConflict：槽 propagated 补全、两候选保留为独立块候选、
        整帧 unresolved——不猜哪个是槽/块（高度判别归 step 层多目消歧）。"""
        workspace = make_workspace()
        orange = TRAY_COLOR_PRIORS["ORANGE"]
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", (orange[0] + 0.008, orange[1])))
        slots_in.append(slot_obs("ORANGE", (orange[0] - 0.008, orange[1])))

        result = _classify(workspace, slots_in)

        assert result.status == "unresolved"
        assert "T_ORANGE" in result.reason
        assert result.ambiguities == ()  # 冲突路径不产 ObservationAmbiguity（消歧尚未到顶）
        assert len(result.conflicts) == 1
        conflict = result.conflicts[0]
        assert conflict.color == "ORANGE"
        assert conflict.slot_id == "T_ORANGE"
        assert conflict.candidate_ids == ()  # 手构帧无像素候选回链（回链见专用用例）
        assert conflict.evidence_ids == ()
        assert "无法区分槽/物块" in conflict.reason
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_ORANGE"].source == "propagated"  # 冲突槽不猜，传播补全
        # 降级路径（无档案）传播槽证据标签保持原格式（不伪造拟合来源）
        assert slot_map["T_ORANGE"].evidence_ids == ("propagated:T_ORANGE",)
        # 两冲突候选保留为独立块候选（不产确定实体——语义解释待多目）
        orange_blocks = [block for block in result.block_candidates if block.color == "ORANGE"]
        assert len(orange_blocks) == 2
        assert all("block_area" in block.region_roles for block in orange_blocks)
        assert all(
            block.center_xy_m in ((orange[0] + 0.008, orange[1]), (orange[0] - 0.008, orange[1]))
            for block in orange_blocks
        )

    def test_one_candidate_hits_two_slots_ambiguous(self):
        """一候选同时命中两槽预测容差 → 真歧义（unresolved + 结构化歧义）。

        85mm 标准网格槽距下两槽容差圆（半径 20mm）不相交，构造紧凑基线
        （30mm 槽距）使歧义几何可达；基线经完整六槽提交包建立（#1339 W2）。"""
        workspace = make_workspace(baseline=False)
        from testkit_data import tray_baseline_submission

        # 紧凑 2×3 网格（30mm 槽距）：T_RED 正上方 30mm 是 T_BLUE，容差圆相交
        submission, profile = tray_baseline_submission(
            {
                "T_RED": (0.30, 0.40),
                "T_ORANGE": (0.33, 0.40),
                "T_YELLOW": (0.36, 0.40),
                "T_BLUE": (0.30, 0.43),
                "T_GREEN": (0.33, 0.43),
                "T_PURPLE": (0.36, 0.43),
            }
        )
        workspace.record_tray_baseline(submission, profile=profile)
        between = (0.30, 0.415)  # 距 T_RED/T_BLUE 均 15mm < 容差 20mm
        slots_in = [slot_obs("RED", between)]

        result = _classify(workspace, slots_in)

        assert result.status == "unresolved"
        assert len(result.ambiguities) == 1
        assert set(result.ambiguities[0].possible_slot_ids) >= {"T_RED", "T_BLUE"}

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
        assert result.block_candidates == ()

    def test_large_board_shift_no_ghost_blocks_unresolved(self):
        """大位移板动（30mm > 槽匹配容差 20mm，#1331 §七.6）：六槽候选全部不命中
        恒等预测容差 → 无锚点、板解释失败 → 槽色候选不进独立块候选（不造幽灵
        方块实体）、以结构化歧义上报、整帧 unresolved（不得虚报 ok）。"""
        workspace = make_workspace()
        slots_in = six_direct_slots(offset_xy=(0.03, 0.0))

        result = _classify(workspace, slots_in)

        assert result.status == "unresolved"
        assert "板解释失败" in result.reason
        assert result.board_transform is None
        assert result.block_candidates == ()  # 六槽位移候选不得解释为独立方块
        assert len(result.ambiguities) == 6  # 每条未解释槽色候选一条歧义证据
        assert all(amb.possible_slot_ids == () for amb in result.ambiguities)
        assert all(slot.source == "propagated" and not slot.visible for slot in result.slots)

    def test_board_unexplained_pure_block_colors_still_independent(self):
        """板解释失败时纯块色（青/粉/棕）候选不受影响：永不对应基线槽，
        照常按独立方块候选解释（解释唯一，无需板基准）。"""
        workspace = make_workspace()
        slots_in = six_direct_slots(offset_xy=(0.03, 0.0))
        slots_in.append(slot_obs("CYAN", FAR_AWAY_XY))

        result = _classify(workspace, slots_in)

        assert result.status == "unresolved"  # 槽色候选降级整帧，但纯块色解释保留
        cyan = [block for block in result.block_candidates if block.color == "CYAN"]
        assert len(cyan) == 1
        assert cyan[0].center_xy_m == FAR_AWAY_XY
        assert all(block.color == "CYAN" for block in result.block_candidates)

    def test_inconsistent_frame_unexplained_slot_colors_not_blocks(self):
        """拟合失败（inconsistent）帧同样不造幽灵块：锚点 ≥3 但框角交叉验证矛盾
        时，未解释槽色候选不进独立块候选（歧义证据上报），整帧 inconsistent。"""
        workspace = make_workspace()
        # 3 槽 direct 命中容差（锚点）但框角集体跳 20°（交叉验证矛盾）+ 3 槽候选偏移 30mm
        slots_in = [
            slot_obs(color, TRAY_COLOR_PRIORS[color], frame_angle_deg=FRAME_ANGLE_DEG + 20.0)
            for color in ("RED", "ORANGE", "YELLOW")
        ]
        for color in ("GREEN", "BLUE", "PURPLE"):
            prior = TRAY_COLOR_PRIORS[color]
            slots_in.append(slot_obs(color, (prior[0] + 0.03, prior[1])))

        result = _classify(workspace, slots_in)

        assert result.status == "inconsistent"
        assert "拟合失败" in result.reason
        # 偏移的绿/蓝/紫候选不得解释为独立方块（幽灵实体），以歧义证据上报
        assert result.block_candidates == ()
        unexplained = {amb.reason.split()[0] for amb in result.ambiguities}
        assert unexplained == {"GREEN", "BLUE", "PURPLE"}

    def test_board_moved_while_block_independent(self):
        """板块同时移动（#1331 §七）：板整体平移 8mm（仍落槽匹配容差内）→ 板先
        拟合恢复 M；远处独立方块候选照常进入块候选。finalize 后产出 board_moved
        板事件（先于块事件）。"""
        workspace = make_workspace()
        offset = (0.008, -0.006)
        slots_in = six_direct_slots(offset_xy=offset)
        slots_in.append(slot_obs("CYAN", FAR_AWAY_XY))

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        assert result.board_transform is not None
        assert result.board_transform.dx_m == pytest.approx(0.008, abs=1e-9)
        assert result.board_transform.dy_m == pytest.approx(-0.006, abs=1e-9)
        assert any(block.color == "CYAN" for block in result.block_candidates)
        # finalize 合并：板事件 board_moved 先于块事件（new）产出
        scene = _finalize(workspace, slots_in)
        kinds = [transition.kind for transition in scene.transitions]
        assert "board_moved" in kinds
        assert kinds[0] == "board_moved"
        assert all(transition.scope == "tray" for transition in scene.transitions if transition.kind == "board_moved")

    def test_static_board_no_board_moved_event(self):
        """板未移动（六槽精确命中）→ 拟合近恒等，不产出 board_moved 板事件。"""
        workspace = make_workspace()

        scene = _finalize(workspace, six_direct_slots())

        assert scene.status == "ok"
        assert all(transition.kind != "board_moved" for transition in scene.transitions)


# ─── SlotBlockConflict：同色槽/物块候选冲突（#1339 W4 决议七，L0 纯函数） ───


class TestSlotBlockConflict:
    """验收句：槽单独、物块单独、槽+同色物块、同高、遮挡（黑框缺失）均在单帧
    归类层表现正确——冲突只产出待消歧证据（SlotBlockConflict），单帧能定则定
    （黑框），不产确定槽/块语义（高度判别归 step 层多目）。"""

    @staticmethod
    def _workspace_with_profile():
        """标准网格基线 + 自洽档案（与 record_tray_baseline 校验同源；供生产
        无容差路径用例——_classify_with_profile 注入）。"""
        workspace = make_workspace()
        submission, profile = tray_baseline_submission(slot_priors())
        workspace.record_tray_baseline(submission, profile=profile)
        return workspace, profile

    def _conflict_frame(self, *, orange_line_quality=None, orange_occlusion=None):
        """六槽其余五色直接 + ORANGE 双候选都落橙槽容差（±8mm）。

        黑框参数决定两候选的槽线证据（默认均无 = 黑框缺失/遮挡场景）。
        """
        workspace = make_workspace()
        orange = TRAY_COLOR_PRIORS["ORANGE"]
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(
            slot_obs(
                "ORANGE",
                (orange[0] + 0.008, orange[1]),
                line_quality=orange_line_quality,
                occlusion_evidence=orange_occlusion,
            )
        )
        slots_in.append(slot_obs("ORANGE", (orange[0] - 0.008, orange[1])))
        return workspace, slots_in

    def test_slot_only_no_conflict(self):
        """验收「槽单独」：六槽各自唯一候选全落容差 → ok、零冲突、零歧义。"""
        workspace = make_workspace()

        result = _classify(workspace, six_direct_slots())

        assert result.status == "ok"
        assert result.conflicts == ()
        assert result.ambiguities == ()

    def test_block_only_no_conflict(self):
        """验收「物块单独」：目标色槽无候选（propagated）+ 远处独立候选 → ok、
        零冲突（物块候选不与槽冲突——单帧已可唯一解释）。"""
        workspace = make_workspace()
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", FAR_AWAY_XY))

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        assert result.conflicts == ()
        assert [block.color for block in result.block_candidates] == ["ORANGE"]
        assert result.block_candidates[0].center_xy_m == FAR_AWAY_XY
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_ORANGE"].source == "propagated"

    def test_black_line_disambiguates_single_frame(self):
        """验收「槽+同色物块且黑框可分」：冲突对恰一个带槽线匹配证据（closed、
        line_quality 达标）→ 单帧即定（构型+黑框 = 决议七第一优先级）：带黑框
        候选 = 槽直接观测、另一候选 = 独立块候选，不产 conflict。"""
        workspace, slots_in = self._conflict_frame(orange_line_quality=0.9, orange_occlusion="closed")
        slots_in = [
            replace(slot, source="direct_line") if slot.occlusion_evidence is not None else slot for slot in slots_in
        ]

        result = _classify(workspace, slots_in)

        assert result.status == "ok"
        assert result.conflicts == ()
        assert result.ambiguities == ()
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_ORANGE"].source == "direct_line"  # 黑框候选透传线证据来源
        assert slot_map["T_ORANGE"].occlusion_evidence == "closed"
        orange_blocks = [block for block in result.block_candidates if block.color == "ORANGE"]
        assert len(orange_blocks) == 1  # 另一候选保留为独立块候选
        assert orange_blocks[0].center_xy_m == pytest.approx(
            (TRAY_COLOR_PRIORS["ORANGE"][0] - 0.008, TRAY_COLOR_PRIORS["ORANGE"][1]), abs=1e-9
        )

    def test_black_line_quality_below_gate_still_conflict(self):
        """验收「遮挡（黑框缺失/质量不足）」：唯一黑框候选 line_quality 低于直接
        观测闸（0.5）→ 黑框不足以单帧即定 → 产 conflict 待多目（黑框不作最终
        结论，决议七「黑框不单独当最终结论」）。"""
        workspace, slots_in = self._conflict_frame(orange_line_quality=0.3, orange_occlusion="partial_line")

        result = _classify(workspace, slots_in)

        assert result.status == "unresolved"
        assert len(result.conflicts) == 1
        assert result.conflicts[0].slot_id == "T_ORANGE"
        assert len([block for block in result.block_candidates if block.color == "ORANGE"]) == 2

    def test_both_candidates_with_black_line_still_conflict(self):
        """两候选都带黑框证据（槽线匹配歧义）→ 无法单帧即定 → 产 conflict
        （恰一个带证据才单帧即定，两个候选中槽线归属不唯一）。"""
        workspace = make_workspace()
        orange = TRAY_COLOR_PRIORS["ORANGE"]
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(
            slot_obs("ORANGE", (orange[0] + 0.008, orange[1]), line_quality=0.9, occlusion_evidence="closed")
        )
        slots_in.append(
            slot_obs("ORANGE", (orange[0] - 0.008, orange[1]), line_quality=0.9, occlusion_evidence="partial_line")
        )

        result = _classify(workspace, slots_in)

        assert result.status == "unresolved"
        assert len(result.conflicts) == 1

    def test_finalize_passes_conflicts_through(self):
        """finalize 透传 conflicts（发布分类携带，供 step 目标确认阶段消费）。"""
        workspace, slots_in = self._conflict_frame()

        scene = _finalize(workspace, slots_in)

        assert scene.status == "unresolved"
        assert len(scene.conflicts) == 1
        assert scene.conflicts[0].slot_id == "T_ORANGE"
        slot_map = {slot.slot_id: slot for slot in scene.slots}
        assert slot_map["T_ORANGE"].source == "propagated"  # 冲突槽不猜

    def test_conflict_candidate_ids_link_pixel_evidence(self):
        """冲突候选 candidate_ids 回链原始像素候选（生产 fuse_tray_slots 保序
        一一对应；空串/缺失则留空不强行拼接）。"""
        from assessment_testkit import pixel_candidate

        workspace = make_workspace()
        orange = TRAY_COLOR_PRIORS["ORANGE"]
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", (orange[0] + 0.008, orange[1])))
        slots_in.append(slot_obs("ORANGE", (orange[0] - 0.008, orange[1])))
        pixels = tuple(
            pixel_candidate("ORANGE", (float(index), 100.0), candidate_id=f"s:1:{index}")
            for index in range(len(slots_in))
        )

        result = _classify(workspace, slots_in, snapshot=make_snapshot(tray_slots=slots_in, color_candidates=pixels))

        assert len(result.conflicts) == 1
        assert result.conflicts[0].candidate_ids == ("s:1:5", "s:1:6")  # 双候选像素回链
        assert result.conflicts[0].evidence_ids == ("s:1:5", "s:1:6")

    def test_profile_path_tight_candidates_stay_unexplained(self):
        """Spec 评审 P3 边界锚：生产无容差路径（profile 在场）下对称紧密双候选
        （距离差 < 槽匹配容差一半）被 ``match_slots_to_profile`` 提前判板解释
        失败——零冲突产出、槽候选不产确定实体、结构化歧义上报、整帧 unresolved
        （#1331 §七.6 不猜测；「同色槽+物块可分离」的冲突窗口要求距离差 ≥ 容差
        一半，本帧是两者中心近重合的物理等价场景）。"""
        workspace, profile = self._workspace_with_profile()
        orange = TRAY_COLOR_PRIORS["ORANGE"]
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", (orange[0] + 0.008, orange[1])))
        slots_in.append(slot_obs("ORANGE", (orange[0] - 0.008, orange[1])))

        result = _classify_with_profile(workspace, slots_in, profile=profile)

        assert result.status == "unresolved"
        assert "档案联合匹配" in result.reason
        assert result.conflicts == ()  # 冲突窗口不达（板解释失败域）
        assert result.block_candidates == ()  # 槽色候选不产确定实体（防幽灵）
        assert len(result.ambiguities) == 2  # 双候选结构化歧义证据
        assert result.board_transform is None


# ─── board_motion_verdict：统计显著性检验（#1380，L0 边界） ───


class TestBoardMotionVerdict:
    def test_identity_not_significant(self):
        """恒等变换（零位移）不显著。"""
        identity = BoardTransform(dx_m=0.0, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        assert board_motion_verdict(identity) is False

    def test_sigma_floor_governs_perfect_fits(self):
        """σ 下限：完美拟合（rms=0）σ 退化到 floor=1mm——亚毫米（1mm）不显著、
        3σ 之上（4mm）显著。"""
        tiny = BoardTransform(dx_m=0.001, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        beyond = BoardTransform(dx_m=0.004, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        assert board_motion_verdict(tiny) is False
        assert board_motion_verdict(beyond) is True

    def test_residual_and_inliers_inflate_sigma(self):
        """拟合证据决定 σ（判定与位移幅值解耦）：rms=10mm/4 inlier → σ≈5mm，
        同为 5mm 平移在完美拟合下显著（上一用例口径）、在弱证据下不显著。"""
        weak_evidence = BoardTransform(dx_m=0.005, dy_m=0.0, rotation_deg=0.0, inlier_count=4, rms_residual_m=0.01)
        assert board_motion_verdict(weak_evidence) is False
        strong_motion = BoardTransform(dx_m=0.02, dy_m=0.0, rotation_deg=0.0, inlier_count=4, rms_residual_m=0.01)
        assert board_motion_verdict(strong_motion) is True

    def test_rotation_significance_physical_oracle(self):
        """旋转显著闸的物理 oracle（评审 S-P1-1/Spec-P1-1）：σ_angle(°) =
        degrees(σ_position / R)。完美拟合（σ=1mm floor、R=80mm）下 3σ≈2.15°——
        检测噪声级旋转（0.5°，workspace _FRAME_ANGLE_TRIGGER_DEG 注释口径）
        不显著；明确真实旋转（4°）显著。"""
        noise_level = BoardTransform(dx_m=0, dy_m=0, rotation_deg=0.5, inlier_count=6, rms_residual_m=0.0)
        real_rotation = BoardTransform(dx_m=0, dy_m=0, rotation_deg=4.0, inlier_count=6, rms_residual_m=0.0)
        assert board_motion_verdict(noise_level) is False
        assert board_motion_verdict(real_rotation) is True

    def test_rotation_boundary_numeric_lock(self):
        """旋转显著边界数值锁定（修正公式手算值，非复刻生产公式）：rms=1mm、
        3 inlier 时 σ_position=1mm（floor 生效，1/√3<1）、σ_angle=0.7162°、
        3σ=2.1486°——2.0° 不显著、2.3° 显著。"""
        at_2deg = BoardTransform(dx_m=0, dy_m=0, rotation_deg=2.0, inlier_count=3, rms_residual_m=0.001)
        at_2_3deg = BoardTransform(dx_m=0, dy_m=0, rotation_deg=2.3, inlier_count=3, rms_residual_m=0.001)
        assert board_motion_verdict(at_2deg) is False
        assert board_motion_verdict(at_2_3deg) is True

    def test_confidence_multiplier_tightens_gate(self):
        """confidence 倍数注入：同一位移（5σ floor）默认 3.0 显著、6.0 不显著。"""
        motion = BoardTransform(dx_m=0.005, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        assert board_motion_verdict(motion) is True
        assert board_motion_verdict(motion, confidence=6.0) is False


# ─── classify 无容差板先拟合路径（#1380/#1373：超容差板动不丢观测位置） ───


class TestClassifyNoTolerancePath:
    """档案联合匹配先行：预测基准 = 档案局部槽经 T₀ 施加——板动任意大幅预测都
    正确；M = relative_transform(T_frame, baseline_transform) 相对基线。"""

    # 超容差板动真值：80mm 平移 + 15° 旋转（远超槽匹配容差 20mm/触发阈值 25mm）
    TRUTH = BoardTransform(dx_m=0.08, dy_m=0.0, rotation_deg=15.0, inlier_count=6, rms_residual_m=0.0)

    def _workspace_with_profile(self):
        """标准网格基线 + 自洽档案（与 record_tray_baseline 校验同源）。"""
        workspace = make_workspace()
        submission, profile = tray_baseline_submission(slot_priors())
        workspace.record_tray_baseline(submission, profile=profile)
        return workspace, profile

    def _moved_slots(self, *, skip_colors=()):
        """基线槽经 TRUTH 刚体变换合成观测候选（框角随旋转折叠）。"""
        return [
            slot_obs(
                color,
                self.TRUTH.apply_point(*TRAY_COLOR_PRIORS[color]),
                frame_angle_deg=wrap_yaw_deviation_deg(FRAME_ANGLE_DEG + self.TRUTH.rotation_deg),
            )
            for color in SIX_TRAY_COLORS
            if color not in skip_colors
        ]

    def test_large_board_motion_six_slots_hit_and_m_relative(self):
        """a. 超容差板动（80mm+15°）后 classify：六槽预测全命中（ok、全 direct）、
        board_transform=M 且 M=真值（精确对应下 M = truth ∘ base⁻¹ = truth）。"""
        workspace, profile = self._workspace_with_profile()

        result = _classify_with_profile(workspace, self._moved_slots(), profile=profile)

        assert result.status == "ok"
        assert result.reason == ""
        assert all(slot.source == "direct_color" and slot.visible for slot in result.slots)
        m = result.board_transform
        assert m is not None
        assert m.dx_m == pytest.approx(self.TRUTH.dx_m, abs=1e-6)
        assert m.dy_m == pytest.approx(self.TRUTH.dy_m, abs=1e-6)
        assert m.rotation_deg == pytest.approx(self.TRUTH.rotation_deg, abs=1e-6)

    def test_large_board_motion_propagates_missing_slots_to_new_pose(self):
        """b. 缺测槽传播到新位姿（#1373 痛点回收：不再恒等传播回基线）：绿/蓝槽
        缺席 → propagated 槽位置 = 真值施加后的槽位（≈80mm 之外），非基线位置。"""
        workspace, profile = self._workspace_with_profile()

        result = _classify_with_profile(workspace, self._moved_slots(skip_colors=("GREEN", "BLUE")), profile=profile)

        assert result.status == "ok"
        slot_map = {slot.slot_id: slot for slot in result.slots}
        for color in ("GREEN", "BLUE"):
            propagated = slot_map[f"T_{color}"]
            assert propagated.source == "propagated"
            assert not propagated.visible
            assert propagated.center_xy_m == pytest.approx(self.TRUTH.apply_point(*TRAY_COLOR_PRIORS[color]), abs=1e-3)
            # 与基线位置显著分离（证明传播到了新位姿而非恒等回基线）
            assert math.dist(propagated.center_xy_m, TRAY_COLOR_PRIORS[color]) > 0.05

    def test_marker_anchors_join_final_fit(self):
        """c. marker 增强锚点：CONFIRMED 关系槽的方块标记候选参与终拟合——
        红/黄/蓝 3 直接槽（match 首轮自洽）+ 绿槽橙块标记（第 4 锚点），
        M.inlier_count==4 且缺测紫槽传播到新位姿。"""
        workspace, profile = self._workspace_with_profile()
        register_instances(workspace, {"INST_ORANGE_1": "ORANGE"})
        occupy_slot(workspace, "INST_ORANGE_1", "GREEN")  # 橙块固连绿槽
        # 板动 40mm（旋转 0，隔离标记锚点变量）：红/黄/蓝直槽 + 橙块标记在移动后绿槽位
        truth = BoardTransform(dx_m=0.04, dy_m=0.0, rotation_deg=0.0, inlier_count=4, rms_residual_m=0.0)
        slots_in = [
            slot_obs("RED", truth.apply_point(*TRAY_COLOR_PRIORS["RED"])),
            slot_obs("YELLOW", truth.apply_point(*TRAY_COLOR_PRIORS["YELLOW"])),
            slot_obs("BLUE", truth.apply_point(*TRAY_COLOR_PRIORS["BLUE"])),
            slot_obs("ORANGE", truth.apply_point(*TRAY_COLOR_PRIORS["GREEN"]), frame_angle_deg=None),
        ]

        result = _classify_with_profile(workspace, slots_in, profile=profile)

        assert result.status == "ok"
        slot_map = {slot.slot_id: slot for slot in result.slots}
        assert slot_map["T_GREEN"].source == "block_marker"
        assert slot_map["T_GREEN"].center_xy_m == pytest.approx(
            truth.apply_point(*TRAY_COLOR_PRIORS["GREEN"]), abs=1e-6
        )
        m = result.board_transform
        assert m is not None
        assert m.dx_m == pytest.approx(0.04, abs=1e-6)
        assert m.rotation_deg == pytest.approx(0.0, abs=1e-6)
        assert m.inlier_count == 4  # 3 direct + 1 marker：标记锚点进入终拟合
        purple = slot_map["T_PURPLE"]
        assert purple.source == "propagated"
        assert purple.center_xy_m == pytest.approx(truth.apply_point(*TRAY_COLOR_PRIORS["PURPLE"]), abs=1e-3)

    def test_profile_match_failure_degrades_per_match_status(self):
        """d. 档案联合匹配失败（半数槽移位 50mm 构型矛盾）→ inconsistent 降级：
        槽色候选不进独立块（防幽灵实体）、结构化歧义上报、board_transform=None。"""
        workspace, profile = self._workspace_with_profile()
        slots_in = self._contradicting_slots()

        result = _classify_with_profile(workspace, slots_in, profile=profile)

        assert result.status == "inconsistent"
        assert result.board_transform is None
        assert result.block_candidates == ()
        assert len(result.ambiguities) == 6

    @staticmethod
    def _contradicting_slots():
        """绿/蓝/紫三槽整体再移 50mm（3v3 对半分裂，不可由同一刚体解释）。"""
        slots = []
        for color in SIX_TRAY_COLORS:
            xy = TestClassifyNoTolerancePath.TRUTH.apply_point(*TRAY_COLOR_PRIORS[color])
            if color in ("GREEN", "BLUE", "PURPLE"):
                xy = (xy[0] + 0.05, xy[1])
            slots.append(slot_obs(color, xy))
        return slots

    def test_full_marker_occlusion_six_slots_recover_board_motion(self):
        """f. 全槽被已确认方块遮挡（零 direct、纯 marker 六槽，#1380 验收「全槽
        遮挡」classify 级）：六 CONFIRMED 关系 + 各槽同色方块标记候选、板动
        50mm——marker 锚点全量参与终拟合，六槽全 block_marker、M=真值、ok。"""
        workspace, profile = self._workspace_with_profile()
        relations = {color: f"INST_{color}_1" for color in SIX_TRAY_COLORS}
        register_instances(workspace, relations)
        for color, instance_id in relations.items():
            occupy_slot(workspace, instance_id, color)  # 同色块固连同色槽
        truth = BoardTransform(dx_m=0.05, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        # 方块标记候选：中心在移动后槽位、不带托盘框角（方案 §6）
        slots_in = [
            slot_obs(color, truth.apply_point(*TRAY_COLOR_PRIORS[color]), frame_angle_deg=None)
            for color in SIX_TRAY_COLORS
        ]

        result = _classify_with_profile(workspace, slots_in, profile=profile)

        assert result.status == "ok"
        assert all(slot.source == "block_marker" and slot.visible for slot in result.slots)
        m = result.board_transform
        assert m is not None
        assert m.dx_m == pytest.approx(0.05, abs=1e-6)
        assert m.rotation_deg == pytest.approx(0.0, abs=1e-6)
        assert m.inlier_count == 6  # 六 marker 锚点全量进入终拟合
        # 标记候选全部为 tray_area 角色块候选（零 direct、无独立块候选）
        assert len(result.block_candidates) == 6
        assert all("tray_area" in block.region_roles for block in result.block_candidates)

    def test_degraded_path_without_profile_stays_legacy(self):
        """e. 降级路径对照（#1373 回收路径）：同一 80mm+15° 板动帧在 context 无
        profile 时走恒等降级——板解释失败 unresolved（既有 §7.6 语义，不迁移）。"""
        workspace, profile = self._workspace_with_profile()
        slots_in = self._moved_slots()

        degraded = _classify(workspace, slots_in)
        enhanced = _classify_with_profile(workspace, slots_in, profile=profile)

        assert degraded.status == "unresolved"
        assert "板解释失败" in degraded.reason
        assert degraded.board_transform is None
        assert enhanced.status == "ok"
        assert enhanced.board_transform is not None


# ─── recheck_board_state：板移动三态复核（#1380，W6 消费入口） ───


class TestRecheckBoardState:
    def _classification(self, *, status="ok", board_transform=None, reason=""):
        return SceneClassification(
            slots=(),
            blocks=(),
            status=status,
            reason=reason,
            board_transform=board_transform,
        )

    def test_inconsistent_status_short_circuits(self):
        """分类 inconsistent → INCONSISTENT（携带 reason，不消费拟合）。"""
        classification = self._classification(status="inconsistent", reason="锚点矛盾", board_transform=None)

        result = recheck_board_state(classification, baseline_transform=None)

        assert result.verdict is BoardMotionVerdict.INCONSISTENT
        assert result.transform is None
        assert "锚点矛盾" in result.reason

    def test_no_fit_is_inconsistent(self):
        """无拟合（board_transform=None，证据不足不可信）→ INCONSISTENT。"""
        classification = self._classification(status="unresolved", board_transform=None)

        result = recheck_board_state(classification, baseline_transform=None)

        assert result.verdict is BoardMotionVerdict.INCONSISTENT

    def test_significant_transform_is_moved_with_transform(self):
        """有拟合且显著（80mm ≫ 3σ）→ MOVED，携带相对基线变换。"""
        m = BoardTransform(dx_m=0.08, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        classification = self._classification(board_transform=m)

        result = recheck_board_state(classification, baseline_transform=None)

        assert result.verdict is BoardMotionVerdict.MOVED
        assert result.transform is m

    def test_insignificant_transform_is_unchanged(self):
        """有拟合但不显著（亚毫米噪声）→ UNCHANGED，transform=None。"""
        m = BoardTransform(dx_m=0.0005, dy_m=0.0, rotation_deg=0.0, inlier_count=6, rms_residual_m=0.0)
        classification = self._classification(board_transform=m)

        result = recheck_board_state(classification, baseline_transform=None)

        assert result.verdict is BoardMotionVerdict.UNCHANGED
        assert result.transform is None


# ─── finalize_scene_classification：合并关联结果与板事件（issue #1331 W3） ───


class TestFinalizeSceneClassification:
    def test_blocks_come_from_association_observations(self):
        """关联确认观测 → 最终 blocks（带实例身份）；歧义候选不产出确定实体。"""
        workspace = make_workspace()
        slots_in = direct_slots_for([color for color in SIX_TRAY_COLORS if color != "ORANGE"])
        slots_in.append(slot_obs("ORANGE", FAR_AWAY_XY))

        scene = _finalize(workspace, slots_in)

        assert scene.status == "ok"
        assert len(scene.blocks) == 1
        block = scene.blocks[0]
        assert block.color == "ORANGE"
        assert len(block.instance_id) == 32  # uuid4().hex 新实例（无历史轨迹）
        assert "block_area" in block.region_roles
        assert scene.ambiguities == ()

    def test_association_ambiguity_degrades_status(self):
        """关联歧义（候选无法唯一关联）→ finalize 后 status 降级 unresolved。"""
        from embodied_agent.agent.observation.models import BlockAssociationResult, ObservationAmbiguity

        candidate_cls = _classify(make_workspace(), six_direct_slots())
        association = associate_block_candidates(
            candidates=(),
            tracks=(),
            relation_hints=(),
            board_transform=None,
            revision=1,
        )
        scene = finalize_scene_classification(
            candidate_cls,
            BlockAssociationResult(
                observations=association.observations,
                ambiguities=(
                    ObservationAmbiguity(
                        candidate_ids=("c1",),
                        possible_instance_ids=("T1", "T2"),
                        possible_slot_ids=(),
                        reason="关联唯一性不足",
                        evidence_ids=("c1",),
                    ),
                ),
                transitions=association.transitions,
                tracks=association.tracks,
            ),
        )

        assert scene.status == "unresolved"
        assert len(scene.ambiguities) == 1

    def test_board_inconsistent_event(self):
        """几何矛盾（inconsistent）→ finalize 产出 board_inconsistent 板事件。"""
        workspace = make_workspace()
        slots_in = six_direct_slots(frame_angle_deg=FRAME_ANGLE_DEG + 20.0)

        scene = _finalize(workspace, slots_in)

        assert scene.status == "inconsistent"
        kinds = [transition.kind for transition in scene.transitions]
        assert "board_inconsistent" in kinds
        assert all(transition.kind != "board_moved" for transition in scene.transitions)


# ─── candidates_by_color：平铺候选按色分组（保留给像素候选消费方） ───


class TestCandidatesByColor:
    def test_groups_by_color_preserving_order(self):
        """按英文色名分组且保持插入序（首现色序 + 组内候选序）。"""
        from assessment_testkit import pixel_candidate

        cands = (
            pixel_candidate("RED", (10.0, 10.0)),
            pixel_candidate("CYAN", (20.0, 20.0)),
            pixel_candidate("RED", (30.0, 30.0)),
            pixel_candidate("PINK", (40.0, 40.0)),
        )

        from embodied_agent.agent.observation import candidates_by_color

        grouped = candidates_by_color(cands)

        assert tuple(grouped) == ("RED", "CYAN", "PINK")
        assert [c.center_px for c in grouped["RED"]] == [(10.0, 10.0), (30.0, 30.0)]
        assert [c.center_px for c in grouped["CYAN"]] == [(20.0, 20.0)]
        assert [c.center_px for c in grouped["PINK"]] == [(40.0, 40.0)]

    def test_empty_input_returns_empty_dict(self):
        from embodied_agent.agent.observation import candidates_by_color

        assert candidates_by_color(()) == {}


# ─── assess_tray_area：托盘区单帧评估（自适应证据闸） ───


class TestAssessTrayArea:
    def test_confirmed_with_full_constellation(self):
        workspace = make_workspace()
        slots_in = six_direct_slots()
        classification = _finalize(workspace, slots_in)

        result = assess_tray_area(make_snapshot(tray_slots=slots_in), classification)

        assert result.status is RegionStatus.CONFIRMED
        assert result.confidence == pytest.approx(1.0)
        assert result.site_ids == ("obs_target",)
        assert result.role == "tray_area"

    def test_candidate_with_partial_evidence(self):
        workspace = make_workspace()
        slots_in = direct_slots_for(["RED", "BLUE"])
        classification = _finalize(workspace, slots_in)

        result = assess_tray_area(make_snapshot(tray_slots=slots_in), classification)

        assert result.status is RegionStatus.CANDIDATE
        assert result.confidence == pytest.approx(2 / 6)

    def test_unresolved_with_zero_anchors(self):
        workspace = make_workspace()
        classification = _finalize(workspace, ())

        result = assess_tray_area(make_snapshot(), classification)

        assert result.status is RegionStatus.UNRESOLVED
        assert "锚点不足" in result.reason

    def test_inconsistent_inherited_from_classification(self):
        workspace = make_workspace()
        slots_in = six_direct_slots(frame_angle_deg=FRAME_ANGLE_DEG + 20.0)
        classification = _finalize(workspace, slots_in)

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
        classification = _finalize(workspace, slots_in)

        result = assess_block_area(make_snapshot(tray_slots=slots_in), classification)

        assert result.status is RegionStatus.CONFIRMED
        assert result.role == "block_area"
        assert result.site_ids == ("obs_target",)

    def test_zero_candidates_unresolved_not_inconsistent(self):
        """单帧零候选不作负语义结论：unresolved，绝不 inconsistent。"""
        workspace = make_workspace()
        classification = _finalize(workspace, ())

        result = assess_block_area(make_snapshot(), classification)

        assert result.status is RegionStatus.UNRESOLVED
        assert result.status is not RegionStatus.INCONSISTENT

    def test_snapshot_only_unresolved(self):
        """classification=None：快照不再携带块观测（issue #1331 W1），无实体可评估 → unresolved。"""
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
