# SPDX-License-Identifier: Apache-2.0
"""槽位建档与站位过滤测试（issue #341，ADR 0014）。

新语义：建档 = 目标区主观察位一帧六槽同帧全检（位置 + 当帧框角直接建档）；
块侧不建图（块乱动是常态，每次抓取现拍现找）；跨站位平均/发散剔除/圆均值退役。
站位过滤纪律（未示教跳过/重复去重）提为 eligible_stations 公共函数，
建档与视觉搜索共用。

历史背景（#178/#179/#181 诊断）：4 个斜采样位未示教（坐标==home）曾退化出
空走 + 无效大摆臂；底线守卫（无效位姿拒往）在 eligible_stations 中保留。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly.prior import (
    DEFAULT_TRAY_MAPPING_STATION,
    MappingStation,
    eligible_stations,
)
from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.vision.models import TrayObject
from robot_protocol.pose import RobotPose

# tests/agent 目录入 sys.path（孤立运行自足：先 insert 后 import 本地 testkit）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from step_testkit import LogRecorder, make_prior_builder  # noqa: E402
from test_agent_flow import make_ctx  # noqa: E402
from testkit_data import SOURCE_OBS, TARGET_OBS, TARGET_SUBS  # noqa: E402


def _mapping_gotos(robot_client) -> int:
    return robot_client.commands.count("MOVEJ")


class TestSingleStationMapping:
    """单站位槽侧建档（issue #341）：一次 goto、一帧六槽、只建 T_ 槽位。"""

    @pytest.mark.asyncio
    async def test_default_builds_trays_only_in_one_goto(self, tmp_path):
        """缺省 build：只去目标区主观察位一次，建档 6 槽；块侧零建档、零移动。"""
        ctx, _, robot = make_ctx(tmp_path)
        await make_prior_builder(ctx.robot, ctx.vision, ctx.workspace, ctx.log, cancel=ctx.cancel).build(
            motion=await ctx.motion.start_task2()
        )

        assert _mapping_gotos(robot) == 1
        assert ctx.workspace.mapped_count() == 6
        for color in ("红", "橙", "黄", "绿", "蓝", "紫"):
            assert ctx.workspace.prior_positions(WorkspaceObject.tray(color))
            assert not ctx.workspace.prior_positions(WorkspaceObject.block(color))  # 块侧无模型

    @pytest.mark.asyncio
    async def test_tray_frame_angles_recorded_from_single_frame(self, tmp_path):
        """槽框角取当帧读数直接建档（多站位 4θ 圆均值已退役）。"""
        ctx, _, _ = make_ctx(tmp_path)
        await make_prior_builder(ctx.robot, ctx.vision, ctx.workspace, ctx.log, cancel=ctx.cancel).build(
            motion=await ctx.motion.start_task2()
        )

        for color in ("红", "橙", "黄", "绿", "蓝", "紫"):
            assert ctx.workspace.prior_frame_angle(WorkspaceObject.tray(color)) is not None

    @pytest.mark.asyncio
    async def test_full_constellation_built_for_board_follow(self, tmp_path):
        """#1944 不变量：开局建图恒建全六槽——板跟随重建整板刚体位姿至少需要 2 锚，
        「只建本局涉及槽」曾让 1+1 小卡在裁判挪盘后单锚不可重建、整卡 0/2。"""
        ctx, _, robot = make_ctx(tmp_path)

        await make_prior_builder(ctx.robot, ctx.vision, ctx.workspace, ctx.log, cancel=ctx.cancel).build(
            motion=await ctx.motion.start_task2()
        )

        assert _mapping_gotos(robot) == 1
        constellation = ctx.workspace.tray_constellation()
        assert len(constellation) == 6
        assert all(slot.frame_angle_deg is not None for slot in constellation.values())

    @pytest.mark.asyncio
    async def test_custom_station_injected_for_tests(self, tmp_path):
        """stations 参数：注入的第一个槽侧站位取代缺省主站位（测试/诊断用）。"""
        ctx, _, robot = make_ctx(tmp_path)
        custom = MappingStation(TARGET_SUBS[0], TARGET_OBS, "tray")
        obs = ctx.robot.waypoints.get(TARGET_OBS)
        ctx.robot.waypoints.set(TARGET_SUBS[0], RobotPose(x=obs.x + 0.1, y=obs.y, z=obs.z, qw=1.0))

        await make_prior_builder(ctx.robot, ctx.vision, ctx.workspace, ctx.log, cancel=ctx.cancel).build(
            motion=await ctx.motion.start_task2(), stations=(custom,)
        )

        assert _mapping_gotos(robot) == 1
        assert ctx.workspace.mapped_count() == 6

    @pytest.mark.asyncio
    async def test_no_tray_station_in_list_skips_mapping(self, tmp_path):
        """站位清单无槽侧站位：跳过建档不阻断（零 goto）。"""
        ctx, _, robot = make_ctx(tmp_path)
        block_only = (MappingStation(SOURCE_OBS, SOURCE_OBS, "block"),)

        await make_prior_builder(ctx.robot, ctx.vision, ctx.workspace, ctx.log, cancel=ctx.cancel).build(
            motion=await ctx.motion.start_task2(), stations=block_only
        )

        assert _mapping_gotos(robot) == 0
        assert ctx.workspace.mapped_count() == 0

    def test_default_tray_station_is_main_obs(self):
        """缺省建档站位 = 目标区主观察位（自属主）。"""
        assert DEFAULT_TRAY_MAPPING_STATION.waypoint == "target_area_obs"
        assert DEFAULT_TRAY_MAPPING_STATION.calibration_owner == "target_area_obs"
        assert DEFAULT_TRAY_MAPPING_STATION.detects == "tray"


class TestMappingUniquenessGuard:
    """同色多候选守卫（issue #1864）：有先验取最近，无先验不记且其余槽照常（诚实不猜）。

    现场教训：空蓝托盘的阴影误检面积 > 真紫盘，objects[0]（面积降序第一）把紫先验
    记到蓝托盘位，第 4 步 85mm position_deviation 中止整卡。
    """

    @staticmethod
    def _fake_detect(candidates: dict[str, list[tuple[float, float]]]):
        """检测边界替身：按色返回预设基坐标候选（几何用真实 TrayObject，不复制生产数学）。"""

        async def detect(colors, pose, *, waypoint):
            return {
                color: [
                    TrayObject(x=x, y=y, z=0.23, angle=0.0, capture_pose=pose) for x, y in candidates.get(color, [])
                ]
                for color in colors
            }

        return detect

    async def _build(self, ctx, recorder: LogRecorder) -> None:
        await make_prior_builder(ctx.robot, ctx.vision, ctx.workspace, recorder.log, cancel=ctx.cancel).build(
            motion=await ctx.motion.start_task2()
        )

    @pytest.mark.asyncio
    async def test_single_candidate_recorded_as_before(self, tmp_path, monkeypatch):
        """单候选槽：照常记录该候选，无歧义告警。"""
        ctx, _, _ = make_ctx(tmp_path)
        monkeypatch.setattr(ctx.vision, "detect_trays_multi", self._fake_detect({"红": [(0.45, 0.30)]}))
        recorder = LogRecorder()

        await self._build(ctx, recorder)

        assert ctx.workspace.prior_positions(WorkspaceObject.tray("红")) == ((0.45, 0.30),)
        assert not any(action == "mapping_ambiguous_slot" for _module, action, _msg in recorder.logs)

    @pytest.mark.asyncio
    async def test_multi_candidate_picks_nearest_to_existing_prior(self, tmp_path, monkeypatch):
        """多候选 + 既有先验：取距先验最近者，不按面积/列表序取第一个。"""
        ctx, _, _ = make_ctx(tmp_path)
        ctx.workspace.record_mapping(WorkspaceObject.tray("红"), (0.10, 0.10))
        # 第一个是远点（模拟面积最大的阴影误检），最近点在列表末位
        monkeypatch.setattr(ctx.vision, "detect_trays_multi", self._fake_detect({"红": [(0.60, 0.40), (0.12, 0.11)]}))
        recorder = LogRecorder()

        await self._build(ctx, recorder)

        assert ctx.workspace.prior_positions(WorkspaceObject.tray("红")) == ((0.12, 0.11),)
        assert not any(action == "mapping_ambiguous_slot" for _module, action, _msg in recorder.logs)

    @pytest.mark.asyncio
    async def test_multi_candidate_without_prior_skips_slot_only(self, tmp_path, monkeypatch):
        """多候选且无先验：该槽不记录（不猜）并记 warning，其余槽不受影响。"""
        ctx, _, _ = make_ctx(tmp_path)
        monkeypatch.setattr(
            ctx.vision,
            "detect_trays_multi",
            self._fake_detect({"红": [(0.60, 0.40), (0.12, 0.11)], "绿": [(0.55, 0.35)]}),
        )
        recorder = LogRecorder()

        await self._build(ctx, recorder)

        assert ctx.workspace.prior_positions(WorkspaceObject.tray("红")) == ()
        assert ctx.workspace.prior_positions(WorkspaceObject.tray("绿")) == ((0.55, 0.35),)
        assert ctx.workspace.mapped_count() == 1
        ambiguous = [msg for _module, action, msg in recorder.logs if action == "mapping_ambiguous_slot"]
        assert len(ambiguous) == 1
        assert "红" in ambiguous[0] and "2" in ambiguous[0]

    @pytest.mark.asyncio
    async def test_multi_candidate_inferred_from_nominal_grid(self, tmp_path, monkeypatch):
        """多候选无先验 + 已建 ≥2 槽在名义网格上（issue #1948）：刚体推断该槽位置
        就近选择——跨局残块同色冒充不再让歧义槽建不上图（下游无 hint 曾静默双叠）。"""
        ctx, _, _ = make_ctx(tmp_path)
        # 名义网格整体平移 (+0.40,+0.10)：橙 (0,+0.0425)→(0.400,0.1425)、
        # 绿 (−0.085,−0.0425)→(0.315,0.0575)；红预测位 (−0.085,+0.0425)+偏移
        # = (0.315,0.1425)（真袋），残块在黄槽位 (0.485,0.1425)
        monkeypatch.setattr(
            ctx.vision,
            "detect_trays_multi",
            self._fake_detect(
                {
                    "橙": [(0.400, 0.1425)],
                    "绿": [(0.315, 0.0575)],
                    "红": [(0.485, 0.1425), (0.315, 0.1425)],  # 首位=残块（面积大者在前）
                }
            ),
        )
        recorder = LogRecorder()

        await self._build(ctx, recorder)

        assert ctx.workspace.prior_positions(WorkspaceObject.tray("红")) == ((0.315, 0.1425),)
        inferred = [msg for _module, action, msg in recorder.logs if action == "mapping_inferred_hint"]
        assert len(inferred) == 1 and "红" in inferred[0]
        assert not any(action == "mapping_ambiguous_slot" for _module, action, _msg in recorder.logs)

    @pytest.mark.asyncio
    async def test_multi_candidate_inference_rejected_on_grid_mismatch(self, tmp_path, monkeypatch):
        """已建槽偏离名义网格（RMS 超门）：推断不放行，维持诚实跳过（不猜）。"""
        ctx, _, _ = make_ctx(tmp_path)
        monkeypatch.setattr(
            ctx.vision,
            "detect_trays_multi",
            self._fake_detect(
                {
                    "橙": [(0.400, 0.1425)],
                    "绿": [(0.365, 0.0575)],  # 绿偏离网格 50mm → 拟合 RMS 超门
                    "红": [(0.485, 0.1425), (0.315, 0.1425)],
                }
            ),
        )
        recorder = LogRecorder()

        await self._build(ctx, recorder)

        assert ctx.workspace.prior_positions(WorkspaceObject.tray("红")) == ()
        assert any(action == "mapping_ambiguous_slot" for _module, action, _msg in recorder.logs)


class TestEligibleStations:
    """站位过滤纪律（issue #341 提公共）：未示教跳过、重复去重、互异保留。"""

    def _poses(self, mapping: dict[str, RobotPose | None]):
        return lambda name: mapping.get(name)

    def test_invalid_zero_pose_station_skipped(self):
        """底线：四元数无效的占位零位姿（模板默认值）拒绝——真走 (0,0,0) 会撞基座。"""
        stations = (
            MappingStation("a", "owner", "block"),
            MappingStation("b", "owner", "block"),
        )
        poses = self._poses(
            {"a": RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), "b": RobotPose(x=0.0, y=0.0, z=0.0, qw=0.0)}
        )

        eligible, skipped = eligible_stations(stations, poses)

        assert [station.waypoint for station in eligible] == ["a"]
        assert [station.waypoint for station, _reason in skipped] == ["b"]

    def test_untaught_station_skipped(self):
        """点位未示教（waypoint_pose 返回 None）跳过。"""
        stations = (MappingStation("ghost", "owner", "tray"),)
        eligible, skipped = eligible_stations(stations, self._poses({}))
        assert eligible == []
        assert len(skipped) == 1

    def test_duplicate_stations_deduped_not_closed(self):
        """位姿重复（<20mm）去重只留首个；回退策略是去重而非关闭（issue #187 口径）。"""
        stations = (
            MappingStation("obs", "owner", "block"),
            MappingStation("left", "owner", "block"),
            MappingStation("right", "owner", "block"),
        )
        home = RobotPose(x=-0.643, y=-0.208, z=0.440, qw=1.0)
        poses = self._poses({"obs": RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), "left": home, "right": home})

        eligible, skipped = eligible_stations(stations, poses)

        assert [station.waypoint for station in eligible] == ["obs", "left"]
        assert [station.waypoint for station, _reason in skipped] == ["right"]

    def test_distinct_stations_all_kept(self):
        """互异站位全保留（去重不误伤）。"""
        stations = (
            MappingStation("obs", "owner", "tray"),
            MappingStation("left", "owner", "tray"),
            MappingStation("right", "owner", "tray"),
        )
        poses = self._poses(
            {
                "obs": RobotPose(x=0.3, y=0.4, z=0.15, qw=1.0),
                "left": RobotPose(x=0.4, y=0.4, z=0.15, qw=1.0),
                "right": RobotPose(x=0.2, y=0.4, z=0.15, qw=1.0),
            }
        )

        eligible, skipped = eligible_stations(stations, poses)

        assert len(eligible) == 3
        assert skipped == []
