# SPDX-License-Identifier: Apache-2.0
"""ObservationExplorer 探索编排 L2 行为测试（issue #1333 W3b-A）。

替身只伪造 I/O（capture_observation 回放脚本帧 / RecordingRobot 位姿与点位 /
FakeMotion 调用留痕）；workspace 与 sites 用真实对象（AssemblyWorkspace 补偿
None、ObservationSiteStore 落 tmp_path 默认文档或自写文档），评估与归类数学全部
复用生产实现；断言只走公开接口。托盘几何真值复用 assessment_testkit。
"""

from __future__ import annotations

import dataclasses
import json
import math
from types import SimpleNamespace

import pytest
from assessment_testkit import (
    FAR_AWAY_XY,
    SIX_TRAY_COLORS,
    TRAY_COLOR_PRIORS,
    direct_slots_for,
    make_snapshot,
    make_workspace,
    occupy_slot,
    register_instances,
    six_direct_slots,
    slot_obs,
)
from step_testkit import FailingCompensation, LogRecorder, RecordingRobot, make_cancel
from testkit_data import WAYPOINT_TARGET_OBS, fake_waypoint_world, tray_baseline_submission

from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.observation.models import RegionStatus, RelationState, TrackState
from embodied_agent.agent.observation.sites import (
    OBSERVATION_SITES_SCHEMA_VERSION,
    TARGET_MAIN_SITE_ID,
    ObservationSiteStore,
    sub_site_name,
)
from embodied_agent.agent.tray_profile.store import TrayProfileStore
from embodied_agent.agent.workspace import AssemblyWorkspace, WorkspaceObject
from embodied_agent.vision.models import TraySlotObservation


def _empty_frame():
    """全空帧（无候选无槽观测）——触发空帧复拍路径。"""
    return make_snapshot()


def _hit_frame():
    """六色直接槽观测帧（bootstrap 即确认）。"""
    return make_snapshot(tray_slots=six_direct_slots())


class FakeVision:
    """观察采图替身：按脚本顺序回放帧，记录 (site_id, revision) 调用。

    脚本元素可为异常（采集链路失败模拟）——raise 后由调用方（survey）按真正
    失败处理，不吞异常。
    """

    def __init__(self, frames):
        self._frames = list(frames)
        self.calls: list[tuple[str, int]] = []

    async def capture_observation(self, *, site, stage, capture_pose, session_id, snapshot_revision):
        self.calls.append((site.site_id, snapshot_revision))
        script = self._frames.pop(0)
        if isinstance(script, Exception):
            raise script
        return dataclasses.replace(
            script,
            session_id=session_id,
            snapshot_revision=snapshot_revision,
            site_id=site.site_id,
            waypoint=site.waypoint,
            stage=stage,
        )


class FakeMotion:
    """运动替身：只留痕调用（探索编排消费的三个入口），不移动。"""

    def __init__(self):
        self.calls: list[str] = []

    async def sample_target_prior(self, waypoint):
        self.calls.append(f"sample_target_prior:{waypoint}")
        return True

    async def sample_source_prior(self, waypoint):
        self.calls.append(f"sample_source_prior:{waypoint}")
        return True

    async def move_to_task_card_observation(self):
        self.calls.append("move_to_task_card_observation")
        return True


def write_sites_document(tmp_path, entries) -> ObservationSiteStore:
    """自写观察点文档（schema v2 平铺 sites）后构造仓库。"""
    path = tmp_path / "observation_sites.json"
    path.write_text(
        json.dumps({"schema_version": OBSERVATION_SITES_SCHEMA_VERSION, "sites": entries}, ensure_ascii=False),
        encoding="utf-8",
    )
    return ObservationSiteStore(path)


def make_rig(
    tmp_path,
    frames,
    *,
    baseline=False,
    with_subs=False,
    sites=None,
    failure_limit=3,
    compensation=None,
    tray_profile_store=None,
):
    """探索装配束：真实 workspace/sites + 记录型 robot/vision/motion 替身。

    compensation 非 None 时注入补偿替身（提交失败注入/探针，workspace 侧聚合
    测试职责），基线照常经公开接口建立。tray_profile_store 非 None 时接线
    explorer（#1339 W2 bootstrap_tray 消费）；store 装配助手见
    ``make_tray_profile_store``。
    """
    robot = RecordingRobot(waypoints=fake_waypoint_world(with_subs=with_subs))
    vision = FakeVision(frames)
    if compensation is not None:
        workspace = AssemblyWorkspace(compensation)
        if baseline:
            from assessment_testkit import record_six_slot_baseline

            record_six_slot_baseline(workspace)
    else:
        workspace = make_workspace(baseline=baseline)
    store = sites if sites is not None else ObservationSiteStore(tmp_path / "observation_sites.json")
    log_recorder = LogRecorder()
    motion = FakeMotion()
    explorer = ObservationExplorer(
        robot,
        vision,
        workspace,
        store,
        log_recorder.log,
        make_cancel(),
        failure_limit=failure_limit,
        recapture_delay_s=0.0,
        tray_profile_store=tray_profile_store,
    )
    return SimpleNamespace(
        robot=robot,
        vision=vision,
        workspace=workspace,
        sites=store,
        log_recorder=log_recorder,
        motion=motion,
        explorer=explorer,
    )


def make_tray_profile_store(tmp_path, *, with_profile=True):
    """bootstrap_tray 测试档案 store：默认预存与测试网格自洽的六槽档案。"""
    store = TrayProfileStore(tmp_path / "tray_profile")
    if with_profile:
        store.save(tray_baseline_submission()[1])
    return store


def _events(recorder: LogRecorder) -> list[str]:
    return [action for _module, action, _data in recorder.logs]


class TestDiscover:
    @pytest.mark.asyncio
    async def test_bootstrap_confirms_with_direct_slots(self, tmp_path):
        """bootstrap：六色直接槽观测 → CONFIRMED，实体全为六槽色槽观测，
        快照即 workspace 当前探索，运动收到 target 区先验采样调用。"""
        rig = make_rig(tmp_path, [_hit_frame()])
        snapshot = await rig.explorer.discover(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        binding = snapshot.binding_for("tray_area")
        assert binding.status is RegionStatus.CONFIRMED
        assert snapshot.entities and all(
            isinstance(entity, TraySlotObservation) and entity.color in SIX_TRAY_COLORS for entity in snapshot.entities
        )
        assert rig.workspace.current_exploration() is snapshot
        assert f"sample_target_prior:{WAYPOINT_TARGET_OBS}" in rig.motion.calls

    @pytest.mark.asyncio
    async def test_empty_frame_recaptures_once(self, tmp_path):
        """空帧原地复拍一次：首帧全空、次帧有槽 → CONFIRMED，采图 2 次且
        两次 revision 不同，复拍走日志事件。"""
        rig = make_rig(tmp_path, [_empty_frame(), _hit_frame()])
        snapshot = await rig.explorer.discover(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        assert snapshot.binding_for("tray_area").status is RegionStatus.CONFIRMED
        assert len(rig.vision.calls) == 2
        assert rig.vision.calls[0][1] != rig.vision.calls[1][1]
        assert "explore_empty_recapture" in _events(rig.log_recorder)

    @pytest.mark.asyncio
    async def test_falls_back_to_next_site(self, tmp_path):
        """备用点切换：首 site 两帧全空（复拍后仍空只记 1 条失败）、次 site 命中 →
        CONFIRMED，绑定只含命中 site。"""
        rig = make_rig(tmp_path, [_empty_frame(), _empty_frame(), _hit_frame()], with_subs=True)
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)
        snapshot = await rig.explorer.discover(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        binding = snapshot.binding_for("tray_area")
        assert binding.status is RegionStatus.CONFIRMED
        assert binding.site_ids == (sub_site_name("target", 1),)
        assert len(snapshot.failures) == 1
        assert snapshot.failures[0].site_id == TARGET_MAIN_SITE_ID

    @pytest.mark.asyncio
    async def test_failure_limit_stops_traversal(self, tmp_path):
        """失败上限：全部 site 全空（failure_limit=2）→ 绑定 UNRESOLVED、失败
        恰达上限、不再移动到剩余 site。"""
        rig = make_rig(
            tmp_path,
            [_empty_frame() for _ in range(4)],
            with_subs=True,
            failure_limit=2,
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)
        snapshot = await rig.explorer.discover(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        assert snapshot.binding_for("tray_area").status is RegionStatus.UNRESOLVED
        assert len(snapshot.failures) == 2
        assert len(rig.motion.calls) == 2

    @pytest.mark.asyncio
    async def test_new_session_resets_state(self, tmp_path):
        """会话生命周期：新 session_id 隐式重置（A 的失败不进 B 快照）；
        snapshot(旧 session) 返回 None；capture_at_current 旧 session 抛 ValueError。"""
        rig = make_rig(tmp_path, [_empty_frame(), _empty_frame(), _hit_frame()])
        await rig.explorer.discover(session_id="A", required_role="tray_area", stage="assembly", motion=rig.motion)
        snapshot_b = await rig.explorer.discover(
            session_id="B", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        assert snapshot_b.failures == ()
        assert rig.explorer.snapshot("A") is None
        site = rig.sites.sites_for("tray_area")[0]
        with pytest.raises(ValueError):
            await rig.explorer.capture_at_current(site=site, stage="check", session_id="A")

    @pytest.mark.asyncio
    async def test_invalidated_role_becomes_unresolved(self, tmp_path):
        """invalidate：确认后按 role 失效 → 新快照 UNRESOLVED 且 reason 透传、
        revision 递增、workspace 当前探索更新。"""
        rig = make_rig(tmp_path, [_hit_frame()])
        confirmed = await rig.explorer.discover(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        invalidated = rig.explorer.invalidate(session_id="s1", roles=("tray_area",), reason="世界系不可信")
        binding = invalidated.binding_for("tray_area")
        assert binding.status is RegionStatus.UNRESOLVED
        assert binding.reason == "世界系不可信"
        assert invalidated.revision > confirmed.revision
        assert rig.workspace.current_exploration() is invalidated

    @pytest.mark.asyncio
    async def test_untaught_waypoint_site_skipped(self, tmp_path):
        """站位过滤：未示教 waypoint 的 site 被跳过——不产生运动调用、不记
        失败、走 explore_skip_site 日志，后续 site 正常确认。"""
        sites = write_sites_document(
            tmp_path,
            [
                {
                    "site_id": "ghost",
                    "waypoint": "ghost_wp",
                    "priority": 5,
                    "enabled": True,
                    "candidate_roles": ["tray_area"],
                },
                {
                    "site_id": "hit",
                    "waypoint": WAYPOINT_TARGET_OBS,
                    "priority": 10,
                    "enabled": True,
                    "candidate_roles": ["tray_area"],
                },
            ],
        )
        rig = make_rig(tmp_path, [_hit_frame()], sites=sites)
        snapshot = await rig.explorer.discover(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        assert snapshot.binding_for("tray_area").status is RegionStatus.CONFIRMED
        assert rig.motion.calls == [f"sample_target_prior:{WAYPOINT_TARGET_OBS}"]
        assert snapshot.failures == ()
        skips = [data for _m, action, data in rig.log_recorder.logs if action == "explore_skip_site"]
        assert any("ghost_wp" in data for data in skips)

    @pytest.mark.asyncio
    async def test_baseline_built_path_classifies_scene(self, tmp_path):
        """基线已建路径：走 classify_scene_candidates——4 个直接观测锚定构型，
        实体集六槽完整（含 propagated 补全成员）。"""
        rig = make_rig(
            tmp_path,
            [make_snapshot(tray_slots=direct_slots_for(SIX_TRAY_COLORS[:4]))],
            baseline=True,
        )
        snapshot = await rig.explorer.discover(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        assert snapshot.binding_for("tray_area").status is RegionStatus.CONFIRMED
        assert len(snapshot.entities) == 6
        assert any(
            isinstance(entity, TraySlotObservation) and entity.source == "propagated" for entity in snapshot.entities
        )


class TestCaptureAtCurrent:
    @pytest.mark.asyncio
    async def test_no_motion_and_revision_increases(self, tmp_path):
        """capture_at_current：不产生运动调用，返回帧 revision 逐次递增。"""
        rig = make_rig(tmp_path, [_hit_frame(), _empty_frame(), _empty_frame()])
        await rig.explorer.discover(session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion)
        motion_calls_before = len(rig.motion.calls)
        site = rig.sites.sites_for("tray_area")[0]
        first = await rig.explorer.capture_at_current(site=site, stage="slot_check", session_id="s1")
        second = await rig.explorer.capture_at_current(site=site, stage="slot_check", session_id="s1")
        assert len(rig.motion.calls) == motion_calls_before
        assert second.snapshot_revision == first.snapshot_revision + 1


def _block_frame(block_color: str, block_xy: tuple[float, float]):
    """六槽直接观测 + 指定独立方块候选（世界系 tray_slots 帧，issue #1331 W4）。"""
    slots = list(six_direct_slots())
    slots.append(slot_obs(block_color, block_xy))
    return make_snapshot(tray_slots=slots)


def _multi_block_frame(*blocks: tuple[str, tuple[float, float]]):
    """六槽直接观测 + 多个独立方块候选（世界系 tray_slots 帧）。"""
    slots = list(six_direct_slots())
    slots.extend(slot_obs(color, xy) for color, xy in blocks)
    return make_snapshot(tray_slots=slots)


async def _observe(rig, *, session_id: str = "s1", roles: tuple[str, ...] = ("block_area",)):
    """observe_at_current 薄包装：取 tray_area 主观察位采一帧走完整管线。"""
    site = rig.sites.sites_for("tray_area")[0]
    return await rig.explorer.observe_at_current(site=site, stage="survey", session_id=session_id, roles=roles)


class TestObserveAtCurrent:
    @pytest.mark.asyncio
    async def test_track_continues_across_stations(self, tmp_path):
        """跨观察位延续：同一独立方块两帧观测 → 全局关联合并同一 instance_id
        （stable 延续），轨迹保留，快照 revision 单调递增。"""
        rig = make_rig(
            tmp_path, [_block_frame("ORANGE", FAR_AWAY_XY), _block_frame("ORANGE", FAR_AWAY_XY)], baseline=True
        )

        first = await _observe(rig)
        second = await _observe(rig)

        first_block = first.active_blocks(color="ORANGE")
        assert len(first_block) == 1
        instance_id = first_block[0].instance_id
        assert second.block_for(instance_id) is not None
        assert second.track_for(instance_id).state is TrackState.ACTIVE
        assert second.revision > first.revision
        assert {t.kind for t in second.transitions if t.instance_id == instance_id} == {"stable"}

    @pytest.mark.asyncio
    async def test_block_lifecycle_events(self, tmp_path):
        """轨迹生命周期：NEW → MOVED → OCCLUDED → REAPPEARED 分事件分别处理，
        轨迹随事件推进（遮挡保留轨迹待重现、重现唯一关联重建 ID）。"""
        moved_to = (0.16, -0.20)  # 距 FAR_AWAY 位移 60mm ≫ 3σ（联合 σ≈11mm）
        rig = make_rig(
            tmp_path,
            [
                _block_frame("ORANGE", FAR_AWAY_XY),  # NEW
                _block_frame("ORANGE", moved_to),  # MOVED
                make_snapshot(tray_slots=six_direct_slots()),  # OCCLUDED
                _block_frame("ORANGE", FAR_AWAY_XY),  # REAPPEARED
            ],
            baseline=True,
        )
        s1 = await _observe(rig)
        instance_id = s1.active_blocks(color="ORANGE")[0].instance_id
        assert {t.kind for t in s1.transitions} == {"new"}

        s2 = await _observe(rig)
        assert s2.block_for(instance_id) is not None
        assert {t.kind for t in s2.transitions} == {"moved"}
        assert s2.track_for(instance_id).last_center_xy_m == moved_to

        s3 = await _observe(rig)
        assert s3.block_for(instance_id) is None  # 遮挡帧无确认观测
        assert s3.track_for(instance_id).state is TrackState.OCCLUDED
        assert {t.kind for t in s3.transitions} == {"occluded"}

        s4 = await _observe(rig)
        assert s4.block_for(instance_id) is not None
        assert s4.track_for(instance_id).state is TrackState.ACTIVE
        assert {t.kind for t in s4.transitions} == {"reappeared"}

    @pytest.mark.asyncio
    async def test_ambiguous_candidates_do_not_reuse_id(self, tmp_path):
        """AMBIGUOUS：两候选竞争同一轨迹且唯一性不足 → 歧义（不复用旧 ID、
        不推进轨迹），快照无确认观测、transitions 含 ambiguous。"""
        far = FAR_AWAY_XY
        near = (far[0] + 0.008, far[1])  # 8mm 间距（联合 σ≈11mm 内，多解）
        rig = make_rig(
            tmp_path, [_block_frame("RED", far), _multi_block_frame(("RED", far), ("RED", near))], baseline=True
        )

        s1 = await _observe(rig)
        instance_id = s1.active_blocks(color="RED")[0].instance_id

        s2 = await _observe(rig)
        assert s2.active_blocks(color="RED") == ()  # 歧义不产出确定实体
        assert {t.kind for t in s2.transitions} == {"ambiguous"}
        assert s2.track_for(instance_id).state is TrackState.ACTIVE  # 轨迹保留现状
        assert s2.track_for(instance_id).last_center_xy_m == far

    @pytest.mark.asyncio
    async def test_multiple_events_in_same_frame(self, tmp_path):
        """多事件共存：同帧 ORANGE moved + CYAN occluded（一帧允许多个 transition）。"""
        far = FAR_AWAY_XY
        cyan_xy = (0.12, -0.20)
        moved_to = (0.16, -0.20)
        rig = make_rig(
            tmp_path,
            [
                _multi_block_frame(("ORANGE", far), ("CYAN", cyan_xy)),
                _block_frame("ORANGE", moved_to),
            ],
            baseline=True,
        )
        s1 = await _observe(rig)
        orange_id = s1.active_blocks(color="ORANGE")[0].instance_id
        cyan_id = s1.active_blocks(color="CYAN")[0].instance_id

        s2 = await _observe(rig)
        kinds = {t.kind for t in s2.transitions}
        assert kinds == {"moved", "occluded"}
        by_id = {t.instance_id for t in s2.transitions}
        assert by_id == {orange_id, cyan_id}

    @pytest.mark.asyncio
    async def test_invalidate_instances_ends_only_specified(self, tmp_path):
        """局部实例失效：只结束指定轨迹（ENDED），无关实例轨迹与区域绑定保留。"""
        far = FAR_AWAY_XY
        cyan_xy = (0.12, -0.20)
        rig = make_rig(tmp_path, [_multi_block_frame(("ORANGE", far), ("CYAN", cyan_xy))], baseline=True)
        s1 = await _observe(rig)
        tracks = {track.color: track for track in s1.tracks}
        orange_id = tracks["ORANGE"].instance_id
        cyan_id = tracks["CYAN"].instance_id

        invalidated = rig.explorer.invalidate_instances(
            session_id="s1", instance_ids=(orange_id,), reason="世界系局部不可信"
        )

        assert invalidated.track_for(orange_id).state is TrackState.ENDED
        assert invalidated.track_for(cyan_id).state is TrackState.ACTIVE
        assert invalidated.revision > s1.revision
        assert invalidated.binding_for("block_area") is not None  # 区域绑定不清空

    @pytest.mark.asyncio
    async def test_ended_track_excluded_from_association(self, tmp_path):
        """ENDED 轨迹不参与关联匹配（#1331 W4 失效即终结）：失效实例同位置重观测
        不再匹配/复用旧 ID（不产 moved——否则复检帧会把「源区→槽内」判为独立
        moved、CONFIRMED 关系被误标 ANOMALOUS），以新 ID 重生（NEW 事件）。"""
        far = FAR_AWAY_XY
        rig = make_rig(tmp_path, [_block_frame("ORANGE", far), _block_frame("ORANGE", far)], baseline=True)
        s1 = await _observe(rig)
        instance_id = s1.active_blocks(color="ORANGE")[0].instance_id

        rig.explorer.invalidate_instances(session_id="s1", instance_ids=(instance_id,), reason="placement_action")
        s2 = await _observe(rig)

        blocks = s2.active_blocks(color="ORANGE")
        assert len(blocks) == 1
        assert blocks[0].instance_id != instance_id  # 新观测身份（不继承旧 ID）
        assert all(t.kind != "moved" for t in s2.transitions)  # 无 moved 误伤
        assert {t.kind for t in s2.transitions} == {"new"}
        assert s2.track_for(blocks[0].instance_id).state is TrackState.ACTIVE

    @pytest.mark.asyncio
    async def test_ended_track_retained_for_history(self, tmp_path):
        """ENDED 轨迹从关联入参排除但仍在轨迹表留存（历史追溯）：失效后的帧
        tracks 同时包含 ENDED 旧轨迹与新实例 ACTIVE 轨迹，旧 ID 不再出现在关联
        与实体中。"""
        far = FAR_AWAY_XY
        rig = make_rig(tmp_path, [_block_frame("ORANGE", far), _block_frame("ORANGE", far)], baseline=True)
        s1 = await _observe(rig)
        instance_id = s1.active_blocks(color="ORANGE")[0].instance_id

        rig.explorer.invalidate_instances(session_id="s1", instance_ids=(instance_id,), reason="placement_action")
        s2 = await _observe(rig)

        # 旧轨迹以 ENDED 保留（未被关联结果覆盖、不删除）
        old_track = s2.track_for(instance_id)
        assert old_track is not None
        assert old_track.state is TrackState.ENDED
        # 新实例的 ACTIVE 轨迹与旧 ENDED 轨迹共存于同一快照
        new_id = s2.active_blocks(color="ORANGE")[0].instance_id
        assert new_id != instance_id
        assert s2.track_for(new_id).state is TrackState.ACTIVE
        assert len([track for track in s2.tracks if track.color == "ORANGE"]) == 2

    @pytest.mark.asyncio
    async def test_new_session_clears_tracks(self, tmp_path):
        """新会话清空轨迹：survey 新 session 隐式重置，实例身份重新生成。"""
        rig = make_rig(
            tmp_path, [_block_frame("ORANGE", FAR_AWAY_XY), _block_frame("ORANGE", FAR_AWAY_XY)], baseline=True
        )
        s1 = await _observe(rig)
        old_id = s1.active_blocks(color="ORANGE")[0].instance_id

        snap_b = await rig.explorer.survey(
            session_id="s2", required_role="tray_area", stage="assembly", motion=rig.motion
        )
        new_id = snap_b.active_blocks(color="ORANGE")[0].instance_id

        assert new_id != old_id
        assert rig.explorer.snapshot("s1") is None  # 旧会话快照不再可查


class TestSurvey:
    @pytest.mark.asyncio
    async def test_survey_merges_same_block_across_stations(self, tmp_path):
        """survey 多站合并：同一独立方块在全部观察位出现 → 全局关联合并同一
        instance_id（稳定延续），轨迹跨站保留；遍历全部观察位（不止确认即返）。"""
        block_frame = _block_frame("ORANGE", FAR_AWAY_XY)
        rig = make_rig(tmp_path, [block_frame, block_frame], with_subs=True, baseline=True)
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        snapshot = await rig.explorer.survey(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )

        blocks = snapshot.active_blocks(color="ORANGE")
        assert len(blocks) == 1  # 两站全局关联合并同一物理实体
        assert len({track.instance_id for track in snapshot.tracks if track.color == "ORANGE"}) == 1
        assert len(rig.motion.calls) == 2  # 全部有效观察点都被移动访问
        assert snapshot.binding_for("tray_area").status is RegionStatus.CONFIRMED

    @pytest.mark.asyncio
    async def test_survey_capture_failure_counts_failure(self, tmp_path):
        """survey 采集失败：某站采图抛异常 → 记会话失败（真正失败），继续遍历
        其余站；正常帧不记失败；终态仍有成功帧快照与轨迹。"""
        block_frame = _block_frame("ORANGE", FAR_AWAY_XY)
        rig = make_rig(
            tmp_path,
            [block_frame, ValueError("camera link down"), block_frame],
            with_subs=True,
            baseline=True,
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        snapshot = await rig.explorer.survey(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )

        assert len(snapshot.failures) == 1
        assert "采集失败" in snapshot.failures[0].reason
        assert snapshot.active_blocks(color="ORANGE")  # 成功站轨迹仍在
        assert snapshot.binding_for("tray_area").status is RegionStatus.CONFIRMED

    @pytest.mark.asyncio
    async def test_survey_all_stations_failed_unresolved(self, tmp_path):
        """survey 全部观察点采集失败 → 终态 UNRESOLVED（不作负语义结论）。"""
        rig = make_rig(
            tmp_path,
            [RuntimeError("cam down"), RuntimeError("cam down")],
            with_subs=True,
            baseline=True,
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        snapshot = await rig.explorer.survey(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )

        assert snapshot.binding_for("tray_area").status is RegionStatus.UNRESOLVED
        assert len(snapshot.failures) == 2
        assert snapshot.tracks == ()

    @pytest.mark.asyncio
    async def test_survey_does_not_count_occlusion_as_failure(self, tmp_path):
        """遮挡不算失败：某站无块候选（正常遮挡）→ 仍成功观察（occluded 事件），
        不上涨失败计数。"""
        far = FAR_AWAY_XY
        rig = make_rig(
            tmp_path,
            [_block_frame("ORANGE", far), make_snapshot(tray_slots=six_direct_slots())],
            with_subs=True,
            baseline=True,
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        snapshot = await rig.explorer.survey(
            session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion
        )

        assert snapshot.failures == ()
        assert {t.kind for t in snapshot.transitions} == {"occluded"}


class TestCommitFailureAtomicity:
    """帧级提交失败（applied=False）的端到端原子性（#1331 整线评审 Standards-P1）：
    explorer 消费 ``ObservationCommitResult``，失败帧不更新轨迹、不发布快照。"""

    @pytest.mark.asyncio
    async def test_board_persist_failure_frame_not_published(self, tmp_path):
        """板动帧（board_moved 事件）补偿持久化失败 → observe_at_current 显式抛错；
        该帧未发布（snapshot 为 None）、板基线未动；后续正常帧照常提交发布。"""
        # 六槽整体偏移 8mm：命中槽匹配容差（板可拟合）且超板动显著门槛（5mm）→ 产出 board_moved
        moved_frame = make_snapshot(tray_slots=six_direct_slots(offset_xy=(0.008, 0.0)))
        rig = make_rig(
            tmp_path,
            [moved_frame, make_snapshot(tray_slots=six_direct_slots())],
            baseline=True,
            compensation=FailingCompensation(),
        )
        site = rig.sites.sites_for("tray_area")[0]

        with pytest.raises(RuntimeError, match="提交失败"):
            await rig.explorer.observe_at_current(site=site, stage="slot_check", session_id="s1", roles=("tray_area",))

        assert rig.explorer.snapshot("s1") is None  # 失败帧未发布（不携带未提交的 board_moved）
        # 板基线未动（workspace 实态与发布快照一致停在旧世界）
        assert rig.workspace.prior_positions(WorkspaceObject.tray("黄")) == (TRAY_COLOR_PRIORS["YELLOW"],)

        # 后续正常帧（无板事件，不触补偿提交）照常发布
        recovered = await rig.explorer.observe_at_current(
            site=site, stage="slot_check", session_id="s1", roles=("tray_area",)
        )
        assert recovered.binding_for("tray_area").status is RegionStatus.CONFIRMED

    @pytest.mark.asyncio
    async def test_survey_pipeline_error_not_swallowed_as_capture_failure(self, tmp_path):
        """survey 异常口径只覆盖采集链路：观察管线错误（帧提交失败）直接上抛，
        不记为「survey 采集失败」静默消化（#1331 整线评审 Standards-P2-4）。"""
        moved_frame = make_snapshot(tray_slots=six_direct_slots(offset_xy=(0.008, 0.0)))
        rig = make_rig(tmp_path, [moved_frame], baseline=True, compensation=FailingCompensation())

        with pytest.raises(RuntimeError, match="提交失败"):
            await rig.explorer.survey(session_id="s1", required_role="tray_area", stage="assembly", motion=rig.motion)

        # 观察管线错误不是采集失败：无失败记录、无快照发布
        assert rig.explorer.snapshot("s1") is None


class TestBootstrapTray:
    """bootstrap_tray（#1339 W2 / issue #1377）：单帧完整直接建基线 + 多观察点
    部分槽观测经重合锚点闸合并；档案 NOT_READY 不采帧；不重试、不猜。"""

    @staticmethod
    def _partial_frame(colors, *, image_path=None, offset_by_color=None):
        """部分色直接槽观测帧（网格先验，可按色偏移/换证据路径）。"""
        frame = make_snapshot(tray_slots=direct_slots_for(colors))
        if offset_by_color:
            frame = dataclasses.replace(
                frame,
                tray_slots=tuple(
                    slot_obs(
                        slot.color,
                        (
                            slot.center_xy_m[0] + offset_by_color.get(slot.color, (0.0, 0.0))[0],
                            slot.center_xy_m[1] + offset_by_color.get(slot.color, (0.0, 0.0))[1],
                        ),
                    )
                    for slot in frame.tray_slots
                ),
            )
        if image_path is not None:
            frame = dataclasses.replace(frame, image_path=image_path)
        return frame

    @pytest.mark.asyncio
    async def test_single_frame_six_slots_confirmed(self, tmp_path):
        """a. 单帧六槽完整 → CONFIRMED + submission 产出 + record 前置数据齐
        （提交包经 workspace 校验原子写入基线）。"""
        store = make_tray_profile_store(tmp_path)
        rig = make_rig(tmp_path, [_hit_frame()], tray_profile_store=store)

        snapshot = await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

        assert snapshot.binding_for("tray_area").status is RegionStatus.CONFIRMED
        assert "单帧六槽完整" in snapshot.binding_for("tray_area").reason
        submission = rig.explorer.tray_baseline_submission("s1")
        assert submission is not None
        assert len(submission.slots) == 6
        assert len(submission.anchor_slot_ids) == 6
        assert submission.profile_revision == 1
        assert set(submission.slots) == set(snapshot.entities)
        # record 前置数据齐：提交包 + 档案过 workspace 校验（基线从未建到六槽可查）
        rig.workspace.record_tray_baseline(submission, profile=store.load())
        assert rig.workspace.prior_positions(WorkspaceObject.tray("红")) == (TRAY_COLOR_PRIORS["RED"],)

    @pytest.mark.asyncio
    async def test_merge_accumulates_to_six_direct_confirmed(self, tmp_path):
        """b. 跨帧合并凑齐六直接槽：帧1 三槽 → 帧2 并入两新槽（共同 RED 一致）→
        帧3 并入末槽（共同 RED/GREEN 一致）→ 遍历中终拟合过闸组包，证据 = 三帧
        证据帧并集（验收原文「3槽→4槽且稳定重合锚点合并成功」的合并路径）。

        注：第二帧直接槽 ≥4 时走单帧路径直交（见 test_single_frame_five_direct），
        故本用例各帧均 <4 直接槽，锁定「跨帧累积凑齐六直接槽」语义。
        """
        rig = make_rig(
            tmp_path,
            [
                self._partial_frame(("RED", "ORANGE", "YELLOW"), image_path="data/evidence/f1.jpg"),
                self._partial_frame(("RED", "GREEN", "BLUE"), image_path="data/evidence/f2.jpg"),
                self._partial_frame(("RED", "GREEN", "PURPLE"), image_path="data/evidence/f3.jpg"),
            ],
            with_subs=True,
            tray_profile_store=make_tray_profile_store(tmp_path),
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        snapshot = await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

        binding = snapshot.binding_for("tray_area")
        assert binding.status is RegionStatus.CONFIRMED
        assert "合并六槽完整" in binding.reason
        submission = rig.explorer.tray_baseline_submission("s1")
        assert submission is not None
        assert len(submission.anchor_slot_ids) == 6
        assert submission.evidence_ids == ("data/evidence/f1.jpg", "data/evidence/f2.jpg", "data/evidence/f3.jpg")
        assert submission.board_transform is not None
        assert all(slot.source == "direct_color" for slot in submission.slots)

    @pytest.mark.asyncio
    async def test_single_frame_five_direct_propagates_missing(self, tmp_path):
        """h. 单帧 5 direct + 1 全帧不可见（部分遮挡）→ 传播补全后 CONFIRMED 提交，
        提交包六槽完整、传播槽标记正确（#1339 W2 评审 Spec-P2-1）。"""
        rig = make_rig(
            tmp_path,
            [self._partial_frame(("RED", "ORANGE", "YELLOW", "GREEN", "BLUE"))],
            tray_profile_store=make_tray_profile_store(tmp_path),
        )

        snapshot = await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

        binding = snapshot.binding_for("tray_area")
        assert binding.status is RegionStatus.CONFIRMED
        assert "5 直接命中 + 1 槽传播补全" in binding.reason
        submission = rig.explorer.tray_baseline_submission("s1")
        assert submission is not None
        assert len(submission.slots) == 6
        assert len(submission.anchor_slot_ids) == 5
        propagated = [slot for slot in submission.slots if slot.slot_id == "T_PURPLE"]
        assert len(propagated) == 1
        assert propagated[0].source == "propagated"
        assert propagated[0].visible is False
        assert propagated[0].evidence_ids == ("propagated:T_PURPLE:rev1:rms0.0mm",)  # 逐槽记录（Spec-P3 决议五.3）
        assert propagated[0].center_xy_m == pytest.approx(TRAY_COLOR_PRIORS["PURPLE"], abs=1e-3)
        assert all(slot.source == "direct_color" for slot in submission.slots if slot.slot_id != "T_PURPLE")

    @pytest.mark.asyncio
    async def test_merge_finalizes_with_propagation(self, tmp_path):
        """i. 合并路径传播补全：帧1 三槽 + 帧2 并入两新槽（共同 RED 一致）→ 遍历
        结束缓存 5 直接槽 ≥ 闸值 → 终拟合过闸后缺槽传播补全组包 CONFIRMED
        （Spec-P2-1；某槽在全部观察点都不可见仍能建立完整逻辑基线）。"""
        rig = make_rig(
            tmp_path,
            [
                self._partial_frame(("RED", "ORANGE", "YELLOW"), image_path="data/evidence/f1.jpg"),
                self._partial_frame(("RED", "GREEN", "BLUE"), image_path="data/evidence/f2.jpg"),
            ],
            with_subs=True,
            tray_profile_store=make_tray_profile_store(tmp_path),
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        snapshot = await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

        binding = snapshot.binding_for("tray_area")
        assert binding.status is RegionStatus.CONFIRMED
        assert "5 直接命中 + 1 槽传播补全" in binding.reason
        submission = rig.explorer.tray_baseline_submission("s1")
        assert submission is not None
        assert len(submission.slots) == 6
        assert len(submission.anchor_slot_ids) == 5
        assert submission.evidence_ids == ("data/evidence/f1.jpg", "data/evidence/f2.jpg")
        propagated = {slot.slot_id: slot for slot in submission.slots if slot.source == "propagated"}
        assert set(propagated) == {"T_PURPLE"}
        assert propagated["T_PURPLE"].visible is False
        assert propagated["T_PURPLE"].center_xy_m == pytest.approx(TRAY_COLOR_PRIORS["PURPLE"], abs=1e-3)

    @pytest.mark.asyncio
    async def test_three_direct_not_submitted(self, tmp_path):
        """j. 3 direct（= MIN_FIT_ANCHORS 可拟合但无冗余）不提交：不传播补全、
        换观察点无果后安全失败 CANDIDATE 3/6（提交闸值 4 的下界行为）。"""
        rig = make_rig(
            tmp_path,
            [self._partial_frame(("RED", "ORANGE", "YELLOW"))],
            tray_profile_store=make_tray_profile_store(tmp_path),
        )

        snapshot = await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

        binding = snapshot.binding_for("tray_area")
        assert binding.status is RegionStatus.CANDIDATE
        assert "3/6" in binding.reason
        assert rig.explorer.tray_baseline_submission("s1") is None

    @pytest.mark.asyncio
    async def test_no_common_slots_not_merged(self, tmp_path):
        """c. 无共同槽键两帧 → 不得拼接（跳过本帧不合并），终态 CANDIDATE 3/6。"""
        rig = make_rig(
            tmp_path,
            [
                self._partial_frame(("RED", "ORANGE", "YELLOW")),
                self._partial_frame(("GREEN", "BLUE", "PURPLE")),
            ],
            with_subs=True,
            tray_profile_store=make_tray_profile_store(tmp_path),
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        snapshot = await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

        binding = snapshot.binding_for("tray_area")
        assert binding.status is RegionStatus.CANDIDATE
        assert "3/6" in binding.reason
        assert "无共同槽键" in snapshot.failures[-1].reason
        slot_ids = {entity.slot_id for entity in snapshot.entities}
        assert slot_ids == {"T_RED", "T_ORANGE", "T_YELLOW"}  # 缓存保持首帧
        assert rig.explorer.tray_baseline_submission("s1") is None

    @pytest.mark.asyncio
    async def test_common_slot_shift_resets_cache(self, tmp_path):
        """d. 共同槽位置差 > 容差（两帧间整板平移 30mm）→ 丢弃全部缓存，以本帧
        direct 槽重立基准（不许跨板位姿拼接）。

        注：单槽移位场景由拟合离群剔除 + 预测容差消歧消化（槽观测不入锚点，
        见 test_assessment L0），重合闸防御的是帧间整板位移。
        """
        shift = {"RED": (0.03, 0.0), "ORANGE": (0.03, 0.0), "YELLOW": (0.03, 0.0)}
        rig = make_rig(
            tmp_path,
            [
                self._partial_frame(("RED", "ORANGE", "YELLOW")),
                self._partial_frame(("RED", "ORANGE", "YELLOW"), offset_by_color=shift),
            ],
            with_subs=True,
            tray_profile_store=make_tray_profile_store(tmp_path),
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        snapshot = await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

        assert snapshot.binding_for("tray_area").status is RegionStatus.CANDIDATE
        assert "tray_bootstrap_cache_reset" in _events(rig.log_recorder)
        # 缓存重立：实体来自第二帧（RED 在偏移位置），不是首帧缓存
        red = next(entity for entity in snapshot.entities if entity.slot_id == "T_RED")
        assert red.center_xy_m[0] == pytest.approx(TRAY_COLOR_PRIORS["RED"][0] + 0.03)

    @pytest.mark.asyncio
    async def test_profile_not_ready_no_capture(self, tmp_path):
        """e. 档案 NOT_READY（store 空目录）→ UNRESOLVED 且不采帧不移动。"""
        rig = make_rig(
            tmp_path,
            [_hit_frame()],
            tray_profile_store=make_tray_profile_store(tmp_path, with_profile=False),
        )

        snapshot = await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

        binding = snapshot.binding_for("tray_area")
        assert binding.status is RegionStatus.UNRESOLVED
        assert "NOT_READY" in binding.reason
        assert rig.vision.calls == []  # 不采帧
        assert rig.motion.calls == []  # 不移动
        assert snapshot.entities == ()

    @pytest.mark.asyncio
    async def test_store_unwired_raises(self, tmp_path):
        """f. store 未接线 → RuntimeError（组合根必须注入 TrayProfileStore）。"""
        rig = make_rig(tmp_path, [_hit_frame()])

        with pytest.raises(RuntimeError, match="未接线"):
            await rig.explorer.bootstrap_tray(session_id="s1", stage="assembly_bootstrap", motion=rig.motion)

    @pytest.mark.asyncio
    async def test_new_session_clears_merge_cache(self, tmp_path):
        """g. 会话重置：新 session 隐式清空合并缓存——B 会话的缓存实体是新帧
        槽色（若 A 缓存泄漏，B 终态实体将是 A 的旧槽色）。"""
        rig = make_rig(
            tmp_path,
            [
                self._partial_frame(("RED", "ORANGE", "YELLOW")),  # 会话 A 两帧：缓存 {R,O,Y}
                self._partial_frame(("RED", "ORANGE", "YELLOW")),
                self._partial_frame(("GREEN", "BLUE", "PURPLE")),  # 会话 B 两帧：与 A 槽色无交集
                self._partial_frame(("GREEN", "BLUE", "PURPLE")),
            ],
            with_subs=True,
            tray_profile_store=make_tray_profile_store(tmp_path),
        )
        rig.sites.add_sub_site(TARGET_MAIN_SITE_ID)

        first = await rig.explorer.bootstrap_tray(session_id="A", stage="assembly_bootstrap", motion=rig.motion)
        assert first.binding_for("tray_area").status is RegionStatus.CANDIDATE
        assert rig.explorer.tray_baseline_submission("A") is None

        second = await rig.explorer.bootstrap_tray(session_id="B", stage="assembly_bootstrap", motion=rig.motion)

        # B 缓存清空后按自身帧重建（若 A 缓存泄漏：B 帧与 {R,O,Y} 无共同槽键，
        # 全部跳过，终态实体将是 A 的旧槽色）
        assert second.binding_for("tray_area").status is RegionStatus.CANDIDATE
        assert {entity.slot_id for entity in second.entities} == {"T_GREEN", "T_BLUE", "T_PURPLE"}
        assert len(rig.vision.calls) == 4  # A 2 帧 + B 2 帧
        assert rig.explorer.snapshot("A") is None
        assert rig.explorer.tray_baseline_submission("B") is None


class TestBoardAndFixedBlockSimultaneousMove:
    """>2cm 板动 + 固连块随板走端到端（#1331 §七「板和方块同时移动」，整线评审
    Spec-P1-1/P1-2 共同上游切面的验收）：板动超槽匹配容差（20mm）时无锚点、
    板解释失败 → 六槽候选与固连块候选全部不猜实体（无幽灵 NEW、无误判 moved），
    固连关系保持 CONFIRMED，板基线不猜测传播。"""

    @pytest.mark.asyncio
    async def test_large_shift_fixed_block_follows_no_ghost_no_anomalous(self, tmp_path):
        offset = (0.03, 0.0)  # 板整体平移 30mm（>20mm 槽匹配容差，>25mm 位置偏离触发同级）
        slots = six_direct_slots(offset_xy=offset)  # 六槽候选随板偏移
        green = TRAY_COLOR_PRIORS["GREEN"]
        # 红块固连在绿槽上、随板走（候选位于偏移后的绿槽位）
        slots.append(slot_obs("RED", (green[0] + offset[0], green[1] + offset[1])))
        rig = make_rig(tmp_path, [make_snapshot(tray_slots=slots)], baseline=True)
        register_instances(rig.workspace, {"INST_RED_1": "RED"})
        occupy_slot(rig.workspace, "INST_RED_1", "GREEN")

        snapshot = await _observe(rig, roles=("tray_area",))

        # 板解释失败：整帧 unresolved（不虚报 ok），无板事件提交（不猜测传播基线）
        assert snapshot.binding_for("tray_area").status is RegionStatus.UNRESOLVED
        assert all(t.kind != "board_moved" for t in snapshot.transitions)
        # 无幽灵 NEW（六槽位移候选不解释为独立方块）、固连块不误判 moved
        assert all(t.kind not in ("new", "moved") for t in snapshot.transitions)
        # 固连块轨迹保留（候选不猜实体 → occluded 保留轨迹，不撤销固连）
        track = snapshot.track_for("INST_RED_1")
        assert track is not None and track.state is TrackState.OCCLUDED
        # 固连关系不被错标 ANOMALOUS、板基线未动
        assert rig.workspace.relation_for_block("INST_RED_1").state is RelationState.CONFIRMED
        assert rig.workspace.prior_positions(WorkspaceObject.tray("绿")) == (TRAY_COLOR_PRIORS["GREEN"],)


class _CountingProfileStore:
    """档案 store 计数替身：只伪造 load 计数（I/O 观测），load 复用真实 store。"""

    def __init__(self, inner: TrayProfileStore):
        self._inner = inner
        self.loads = 0

    def load(self):
        self.loads += 1
        return self._inner.load()


class TestPublishedClassificationAndProfileCache:
    """#1380/#1373：完整观察管线发布快照携带 finalize 场景分类；会话档案缓存
    只在会话绑定后 load 一次（不每帧读盘）。"""

    @pytest.mark.asyncio
    async def test_observe_publishes_classification(self, tmp_path):
        """observe_at_current 发布快照携带场景分类（#1373 直消费入口）：六槽完整、
        板变换非 None（档案在场走无容差板先拟合）、板未动 M≈恒等。"""
        rig = make_rig(
            tmp_path,
            [make_snapshot(tray_slots=six_direct_slots())],
            baseline=True,
            tray_profile_store=make_tray_profile_store(tmp_path),
        )

        snapshot = await _observe(rig, roles=("tray_area",))

        classification = snapshot.classification
        assert classification is not None
        assert classification.status == "ok"
        assert len(classification.slots) == 6
        transform = classification.board_transform
        assert transform is not None
        assert math.hypot(transform.dx_m, transform.dy_m) < 1e-6
        assert transform.rotation_deg == pytest.approx(0.0, abs=1e-6)

    @pytest.mark.asyncio
    async def test_non_pipeline_publishes_carry_no_classification(self, tmp_path):
        """非完整管线发布（invalidate 区域级失效）不携带分类（classification=None）。"""
        rig = make_rig(tmp_path, [make_snapshot(tray_slots=six_direct_slots())], baseline=True)

        await _observe(rig, roles=("tray_area",))
        invalidated = rig.explorer.invalidate(session_id="s1", roles=("tray_area",), reason="世界系不可信（测试）")

        assert invalidated.classification is None

    @pytest.mark.asyncio
    async def test_profile_cache_loads_once_per_session(self, tmp_path):
        """会话档案缓存：同一会话多帧只 load 一次；换会话重 load（#1380）。"""
        counting = _CountingProfileStore(make_tray_profile_store(tmp_path))
        frames = [make_snapshot(tray_slots=six_direct_slots()) for _ in range(3)]
        rig = make_rig(tmp_path, frames, baseline=True, tray_profile_store=counting)

        await _observe(rig, session_id="s1", roles=("tray_area",))
        await _observe(rig, session_id="s1", roles=("tray_area",))
        assert counting.loads == 1

        await _observe(rig, session_id="s2", roles=("tray_area",))
        assert counting.loads == 2


class _RaisingProfileStore:
    """档案 store 抛错替身：load 恒抛（损坏/手改档案「读取即抛」的等价 I/O 注入）。"""

    def __init__(self):
        self.loads = 0

    def load(self):
        self.loads += 1
        raise RuntimeError("档案损坏（测试注入）")


class TestProfileLoadFailurePropagates:
    """档案 load 失败显式上抛（评审 S-P2-1）：损坏档案是配置错误必须暴露——
    observe 显式失败、不静默降级恒等路径；缓存标记未置位（后续帧重试继续
    显式失败，不吸收成 None）。"""

    @pytest.mark.asyncio
    async def test_corrupted_archive_raises_instead_of_degrading(self, tmp_path):
        store = _RaisingProfileStore()
        rig = make_rig(
            tmp_path,
            [make_snapshot(tray_slots=six_direct_slots()) for _ in range(2)],
            baseline=True,
            tray_profile_store=store,
        )

        with pytest.raises(RuntimeError, match="档案损坏"):
            await _observe(rig, roles=("tray_area",))
        assert store.loads == 1  # 首帧 load 抛错即上抛（不捕获成降级）

        with pytest.raises(RuntimeError, match="档案损坏"):
            await _observe(rig, roles=("tray_area",))
        assert store.loads == 2  # 缓存标记在 load 成功后才置位：后续帧重试继续显式失败


class TestLargeShiftRecoveryWithProfile:
    """30mm 板动 + 档案在场（无容差路径）端到端恢复（#1380/#1373，与
    ``TestBoardAndFixedBlockSimultaneousMove`` 的降级安全锁成对照）：六槽预测
    命中、M 显著 → board_moved 原子提交基线传播，固连块随板走判 stable。"""

    @pytest.mark.asyncio
    async def test_large_shift_commits_board_moved_and_keeps_fixed_block(self, tmp_path):
        from step_testkit import RecordingCompensation

        offset = (0.03, 0.0)  # 板整体平移 30mm（>20mm 槽匹配容差）
        slots = six_direct_slots(offset_xy=offset)
        green = TRAY_COLOR_PRIORS["GREEN"]
        # 红块固连在绿槽上、随板走（候选位于偏移后的绿槽位）
        slots.append(slot_obs("RED", (green[0] + offset[0], green[1])))
        rig = make_rig(
            tmp_path,
            [make_snapshot(tray_slots=slots)],
            baseline=True,
            compensation=RecordingCompensation(),
            tray_profile_store=make_tray_profile_store(tmp_path),
        )
        register_instances(rig.workspace, {"INST_RED_1": "RED"})
        occupy_slot(rig.workspace, "INST_RED_1", "GREEN")

        snapshot = await _observe(rig, roles=("tray_area",))

        # 无容差板先拟合：六槽命中 → ok（不降级 unresolved）
        classification = snapshot.classification
        assert classification is not None and classification.status == "ok"
        transform = classification.board_transform
        assert transform is not None
        assert transform.dx_m == pytest.approx(0.03, abs=1e-6)
        # M 显著 → board_moved 事件经原子提交传播基线（绿槽先验指向新位置）
        assert any(t.kind == "board_moved" for t in snapshot.transitions)
        assert rig.workspace.prior_positions(WorkspaceObject.tray("绿"))[0] == pytest.approx(
            (green[0] + offset[0], green[1]), abs=1e-9
        )
        # 固连块随板走：板归一化坐标不变 → stable（不误判 moved、关系保持 CONFIRMED）
        assert all(t.kind not in ("new", "moved") for t in snapshot.transitions)
        assert rig.workspace.relation_for_block("INST_RED_1").state is RelationState.CONFIRMED
