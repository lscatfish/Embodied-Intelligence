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
from types import SimpleNamespace

import pytest
from assessment_testkit import (
    SIX_TRAY_COLORS,
    direct_slots_for,
    make_snapshot,
    make_workspace,
    six_direct_slots,
)
from step_testkit import LogRecorder, RecordingRobot, make_cancel
from testkit_data import WAYPOINT_TARGET_OBS, fake_waypoint_world

from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.observation.models import RegionStatus
from embodied_agent.agent.observation.sites import (
    OBSERVATION_SITES_SCHEMA_VERSION,
    TARGET_MAIN_SITE_ID,
    ObservationSiteStore,
    sub_site_name,
)
from embodied_agent.vision.models import TraySlotObservation


def _empty_frame():
    """全空帧（无候选无槽观测）——触发空帧复拍路径。"""
    return make_snapshot()


def _hit_frame():
    """六色直接槽观测帧（bootstrap 即确认）。"""
    return make_snapshot(tray_slots=six_direct_slots())


class FakeVision:
    """观察采图替身：按脚本顺序回放帧，记录 (site_id, revision) 调用。"""

    def __init__(self, frames):
        self._frames = list(frames)
        self.calls: list[tuple[str, int]] = []

    async def capture_observation(self, *, site, stage, capture_pose, session_id, snapshot_revision):
        self.calls.append((site.site_id, snapshot_revision))
        script = self._frames.pop(0)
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


def make_rig(tmp_path, frames, *, baseline=False, with_subs=False, sites=None, failure_limit=3):
    """探索装配束：真实 workspace/sites + 记录型 robot/vision/motion 替身。"""
    robot = RecordingRobot(waypoints=fake_waypoint_world(with_subs=with_subs))
    vision = FakeVision(frames)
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
