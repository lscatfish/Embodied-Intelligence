# SPDX-License-Identifier: Apache-2.0
"""agent 测试数据单一事实来源（issue #575 首批）。

本模块是 agent 测试数据的单一事实来源：点位名、位姿、fake 子点位只在此定义一次，
装配（step_testkit）与断言（各测试文件）共用同一份符号。数据符号与替身/装配
（step_testkit）分离：替身只负责装配，不各自手写默认数据。

生产拥有的名字从生产常量 import 派生，不重写（两类事实来源）：
- 区主观察位点位名经 `robot_protocol.waypoint_names`（`SOURCE_AREA_OBS`/`TARGET_AREA_OBS`，
  v1 `observation_stations.AREA_MAIN_STATIONS` 已随 #1333 W3b-B3 退役）；
- 生产航点名常量全部经 `robot.waypoint` 派生（issue #578 收 SCENE_OBS 等 4 个、
  issue #618 补 home/spare_*）。
fake 子点位/位姿只在此处定义一次，装配与断言共用。
"""

from __future__ import annotations

from collections.abc import Mapping

from embodied_agent.agent.observation.models import (
    BlockObservation,
    ExplorationSnapshot,
    TrayBaselineSubmission,
)
from embodied_agent.agent.observation.sites import sub_site_name
from embodied_agent.agent.tray_profile.models import (
    TrayConstellationProfile,
    compute_geometry_digest,
    localize_world_slots,
)
from embodied_agent.vision.models import TraySlotObservation
from robot_protocol.colors import to_en
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import (
    HOME as HOME_KEY,
)
from robot_protocol.waypoint_names import (
    SCENE_OBS as SCENE_OBS_KEY,
)
from robot_protocol.waypoint_names import (
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
)
from robot_protocol.waypoint_names import (
    TARGET_CARRY_OBS as TARGET_CARRY_OBS_KEY,
)
from robot_protocol.waypoint_names import (
    TARGET_CARRY_OBS_ALT1 as TARGET_CARRY_OBS_ALT1_KEY,
)
from robot_protocol.waypoint_names import (
    TARGET_CARRY_OBS_ALT2 as TARGET_CARRY_OBS_ALT2_KEY,
)
from robot_protocol.waypoint_names import (
    TASK_CARD_OBS as TASK_CARD_OBS_KEY,
)
from robot_protocol.workspace_keys import constellation_key

# 生产事实派生：区主观察位点位名（"source_area_obs" / "target_area_obs"）
SOURCE_OBS: str = SOURCE_AREA_OBS
TARGET_OBS: str = TARGET_AREA_OBS

# 生产航点名常量派生（issue #578/#618 后 robot.waypoint 为唯一事实来源；测试侧符号名不变）
SCENE_OBS: str = SCENE_OBS_KEY
TASK_CARD_OBS: str = TASK_CARD_OBS_KEY
HOME: str = HOME_KEY
WAYPOINT_SOURCE_OBS: str = SOURCE_AREA_OBS
WAYPOINT_TARGET_OBS: str = TARGET_AREA_OBS
# 目标侧持块观察位（#1398 携带观察独立位）：主位 + 候选位（生产常量派生）
WAYPOINT_CARRY_OBS: str = TARGET_CARRY_OBS_KEY
WAYPOINT_CARRY_OBS_ALT1: str = TARGET_CARRY_OBS_ALT1_KEY
WAYPOINT_CARRY_OBS_ALT2: str = TARGET_CARRY_OBS_ALT2_KEY

# fake 子点位（经生产公式 sub_site_name 派生，#618：自动命名唯一事实来源，随 v2 sites 收敛）
# 装配缺省与断言共用这一份，改公式自动跟随
SOURCE_SUBS: tuple[str, ...] = tuple(sub_site_name("source", n) for n in (1, 2))
TARGET_SUBS: tuple[str, ...] = tuple(sub_site_name("target", n) for n in (1, 2))

# 位姿常量（自 step_testkit 迁入，全测试树单一定义；值必须一字不改）
SOURCE_POSE = RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0)
TARGET_POSE = RobotPose(x=0.3, y=0.4, z=0.15, qw=1.0)
AWAY_POSE = RobotPose(x=0.0, y=0.0, z=0.5, qw=1.0)  # 远离两个观察位（默认初始位姿）

# 持块观察位位姿（#1398 携带观察独立位）：x 横向偏移远离 TARGET_POSE 容差 2cm，
# 主位与候选位互距 >20mm（sites eligible_waypoints 去重口径外）
CARRY_POSE = RobotPose(x=TARGET_POSE.x + 0.10, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)
CARRY_ALT1_POSE = RobotPose(x=TARGET_POSE.x - 0.10, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)
CARRY_ALT2_POSE = RobotPose(x=TARGET_POSE.x + 0.20, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0)

# 子位姿 = 所属区主位 x 偏移（1 号 +0.1、2 号 -0.1），y/z/qw 不变；与旧
# test_visual_search（已随 #1333 W3b-B2 退役）手动展开的四个值完全一致
SOURCE_SUB_POSES: tuple[RobotPose, ...] = (
    RobotPose(x=SOURCE_POSE.x + 0.1, y=SOURCE_POSE.y, z=SOURCE_POSE.z, qw=1.0),
    RobotPose(x=SOURCE_POSE.x - 0.1, y=SOURCE_POSE.y, z=SOURCE_POSE.z, qw=1.0),
)
TARGET_SUB_POSES: tuple[RobotPose, ...] = (
    RobotPose(x=TARGET_POSE.x + 0.1, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0),
    RobotPose(x=TARGET_POSE.x - 0.1, y=TARGET_POSE.y, z=TARGET_POSE.z, qw=1.0),
)

# 六槽托盘整板先验（issue #1120 收敛）：2 行 × 3 列，槽距 85mm，框角建档 5°。
# 测试场景真值——agent 生产侧无镜像常量（物理真相在 simulator，依赖方向禁止 import），
# 只在此定义一次；workspace.py 生产阈值注释以 85mm 槽距为校准基准，槽距一改派生全表跟随。
TRAY_SLOT_PITCH_M = 0.085
FRAME_ANGLE_DEG = 5.0
# 槽心网格锚：红槽 (0.30, 0.40) 为左下角，列 +x / 行 +y 按槽距派生
_TRAY_GRID_ORIGIN_XY = (0.30, 0.40)
_TRAY_GRID = {
    "红": (0, 0),
    "橙": (1, 0),
    "黄": (2, 0),
    "绿": (0, 1),
    "蓝": (1, 1),
    "紫": (2, 1),
}
# 中文色 → 槽心坐标（mm 精度取整消除浮点尾差，与原手抄字面量逐位一致）；
# 英文缝键由消费方经 WorkspaceObject.tray(color).constellation_key 派生（#390/#678）
TRAY_PRIORS: dict[str, tuple[float, float]] = {
    color: (
        round(_TRAY_GRID_ORIGIN_XY[0] + col * TRAY_SLOT_PITCH_M, 6),
        round(_TRAY_GRID_ORIGIN_XY[1] + row * TRAY_SLOT_PITCH_M, 6),
    )
    for color, (col, row) in _TRAY_GRID.items()
}


def fake_waypoint_world(*, with_subs: bool = False) -> dict[str, RobotPose]:
    """fake 世界点位表：两区主观察位（观测站名 + 机器人航点表名并集）。

    正常态两来源同名（source_area_obs/target_area_obs），dict 去重后行为等同
    step_testkit 旧缺省；观察点配置（observation/sites）与运动流
    （assembly_step_order）两侧的 goto 都能命中，改名实验零红。
    with_subs=True 时并入 SOURCE_SUBS/TARGET_SUBS 子点位。
    """
    world = {
        SOURCE_OBS: SOURCE_POSE,
        TARGET_OBS: TARGET_POSE,
        WAYPOINT_SOURCE_OBS: SOURCE_POSE,
        WAYPOINT_TARGET_OBS: TARGET_POSE,
        # 目标侧持块观察位（#1398）：主位 + 候选位，缺省全部已示教
        WAYPOINT_CARRY_OBS: CARRY_POSE,
        WAYPOINT_CARRY_OBS_ALT1: CARRY_ALT1_POSE,
        WAYPOINT_CARRY_OBS_ALT2: CARRY_ALT2_POSE,
    }
    if with_subs:
        world.update(zip(SOURCE_SUBS, SOURCE_SUB_POSES))
        world.update(zip(TARGET_SUBS, TARGET_SUB_POSES))
    return world


def goto(name: str) -> str:
    """RecordingRobot.calls 的 goto 留痕格式，单一拼接实现。"""
    return f"goto:{name}"


# ─── 探索快照工厂（issue #1333 workspace 关系/基线链路的测试数据） ───


def tray_baseline_snapshot(
    slots: Mapping[str, tuple[float, float]],
    *,
    frame_angle_deg: float | None = FRAME_ANGLE_DEG,
) -> ExplorationSnapshot:
    """托盘基线实体快照（探索快照 fixtures；实体为槽观测，槽位即建图先验）。"""
    entities = tuple(
        TraySlotObservation(
            slot_id=slot_id,
            color=slot_id.removeprefix("T_"),
            center_xy_m=xy,
            frame_angle_deg=frame_angle_deg,
            source="direct_color",
            visible=True,
            line_quality=None,
            evidence_ids=(),
        )
        for slot_id, xy in slots.items()
    )
    return ExplorationSnapshot(
        session_id="test-baseline",
        revision=1,
        regions=(),
        observations=(),
        entities=entities,
        relations=(),
        failures=(),
    )


# 六槽网格槽键 → 槽心（TRAY_PRIORS 的英文缝键形态，基线提交包工厂的补全基准）
GRID_SLOT_XY: dict[str, tuple[float, float]] = {
    constellation_key("tray", to_en(color)): xy for color, xy in TRAY_PRIORS.items()
}


def tray_baseline_submission(
    slots: Mapping[str, tuple[float, float]] | None = None,
    *,
    frame_angle_deg: float | None = FRAME_ANGLE_DEG,
    revision: int = 1,
) -> tuple[TrayBaselineSubmission, TrayConstellationProfile]:
    """六槽基线提交包 + 配套静态构型档案（#1339 W2 record_tray_baseline 测试数据）。

    ``slots`` 可给部分槽（未给出的槽按 85mm 标准网格 ``GRID_SLOT_XY`` 补全）。
    档案局部构型经生产 ``localize_world_slots`` 从六槽世界坐标派生（提交与档案
    自洽，天然过 record_tray_baseline 的刚体校验），指纹经 ``compute_geometry_digest``
    ——测试侧不复制构型数学。
    """
    world = dict(GRID_SLOT_XY)
    world.update(slots or {})
    local = localize_world_slots([(slot_id, xy[0], xy[1], frame_angle_deg) for slot_id, xy in world.items()])
    profile = TrayConstellationProfile(
        profile_id="test-tray-profile",
        revision=revision,
        model_id="TEST_TRAY",
        slots=local,
        created_at="2026-09-04T00:00:00+00:00",
        evidence_ids=(),
        geometry_digest=compute_geometry_digest(local),
    )
    submission = TrayBaselineSubmission(
        slots=tray_baseline_snapshot(world, frame_angle_deg=frame_angle_deg).entities,
        profile_revision=revision,
        board_transform=None,
        anchor_slot_ids=tuple(world),
        evidence_ids=(),
    )
    return submission, profile


def grid_baseline_profile(*, revision: int = 1) -> TrayConstellationProfile:
    """标准网格六槽档案（make_ctx/e2e 预置 store 用，与 ``tray_baseline_submission``
    同一派生口径）。"""
    return tray_baseline_submission(revision=revision)[1]


def block_instance_snapshot(instances: Mapping[str, str]) -> ExplorationSnapshot:
    """实例色登记快照：instance_id → 英文色。

    供 ``workspace.publish_exploration`` 登记实例色的测试数据工厂
    （生产由 explorer 接线，本批过渡窗口测试侧补登记）。
    """
    entities = tuple(
        BlockObservation(
            instance_id=instance_id,
            color=color,
            size_mm=30.0,
            center_xy_m=None,
            top_contact_z_m=None,
            angle_deg=None,
            region_roles=("block_area",),
            evidence_ids=(),
        )
        for instance_id, color in instances.items()
    )
    return ExplorationSnapshot(
        session_id="test-instances",
        revision=1,
        regions=(),
        observations=(),
        entities=entities,
        relations=(),
        failures=(),
    )
