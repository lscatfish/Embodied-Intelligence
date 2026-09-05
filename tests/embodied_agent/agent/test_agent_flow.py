# SPDX-License-Identifier: Apache-2.0
"""Agent 流程测试：orchestrator + 任务对象 + 服务对象（全 mock，无硬件）。

任务一 happy path 与「唤醒→ASR→意图→执行→完成」事件链已由 L2 联动测试覆盖
（#697 期 2，tests/embodied_agent/e2e/test_task1_linked_flow.py）；任务二
happy path（2 块全流程）已由 L2 联动测试同口径覆盖（#697 期 3，
tests/embodied_agent/e2e/test_task2_linked_flow.py，引擎真值断言强于命令计数）。
本文件保留取消/异常/停止/复位等 L2 不便触发的快速失败路径与 mock 栈专属边界
（托盘占用/块缺失/托盘缺失/六步全流程）。MockAI 与 drive_orchestrator
随期 2 收敛至 step_testkit 共享；任务二观察链路走 FakeExplorer 脚本帧
（#1333 W3b v2：bootstrap 与单步采帧替身，归类/裁决复用生产实现）。
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from embodied_agent.agent.context import AgentContext, CancellationGuard
from embodied_agent.agent.evidence import EvidenceStore
from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
from embodied_agent.agent.height.models import HeightSourceMode
from embodied_agent.agent.height.profile import ManualHeightProfileStore
from embodied_agent.agent.height.service import BlockHeightService
from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.observation.sites import ObservationSiteStore
from embodied_agent.agent.orchestrator import AgentOrchestrator
from embodied_agent.agent.state import AgentState
from embodied_agent.agent.tasks import SceneRecognitionTask
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyTask, UnresolvedAssemblyStep
from embodied_agent.camera.store import CameraModelStore, PlaneArchives
from embodied_agent.config import AppConfig
from embodied_agent.motion.configuration import MotionActionId, MotionConfigurationRepository
from embodied_agent.motion.executor import MotionManager
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.speech.client.announcer import Announcer
from embodied_agent.vision.capture import VmFrameSource
from embodied_agent.vision.models import ColorCandidate, TrayObject, VisionObject
from embodied_agent.vision.multiview import TaskMotionMultiviewAdapter
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend, OpenCVDetectionBatch
from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample
from embodied_agent.vision.service import VisionService
from robot_protocol.colors import ZH_TO_EN, to_en, to_zh
from robot_protocol.pose import RobotPose
from robot_protocol.speed import SpeedGear
from robot_protocol.waypoint_names import TARGET_AREA_OBS

# 复用 step_testkit 的共享 FakeCompensation（tests/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
# speech 目录入 sys.path（speech_testkit 语音替身，issue #682 收敛）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import (  # noqa: E402
    FakeCompensation,
    FakeExplorer,
    FakeMultiview,
    MockAI,
    carried_tray_frame,
    drive_orchestrator,
    make_assembly_runner,
    make_height_stack,
    make_snapshot,
    recheck_frame,
    six_direct_slots,
    slot_obs,
    slot_priors,
    source_block_frame,
    stack_carried_frame,
)
from testkit_data import (  # noqa: E402
    CARRY_POSE,
    HOME,
    SCENE_OBS,
    SOURCE_POSE,
    TARGET_POSE,
    TASK_CARD_OBS,
    WAYPOINT_CARRY_OBS,
    WAYPOINT_CARRY_OBS_ALT1,
    WAYPOINT_CARRY_OBS_ALT2,
    WAYPOINT_SOURCE_OBS,
    WAYPOINT_TARGET_OBS,
    block_instance_snapshot,
    grid_baseline_profile,
    tray_baseline_snapshot,
    tray_baseline_submission,
)

from embodied_agent.agent.tray_profile.store import TrayProfileStore  # noqa: E402
from robot_protocol.workspace_keys import constellation_key  # noqa: E402

# ─── Mock VM（采图客户端 + 区域感知检测状态机；检测消费归 FakeAssemblyBackend） ───


def latest_report(tmp_path) -> dict:
    """读取最近一次任务二证据报告（#1338 §九 三态收口断言用）。"""
    report_files = sorted((tmp_path / "evidence").glob("report_task2_*.json"))
    assert report_files, "无任务二报告落盘"
    return json.loads(report_files[-1].read_text("utf-8"))


# 托盘色 → 行序号（同色一行：红橙黄绿蓝紫依次 +20mm）
_TRAY_INDEX = {en: idx for idx, en in enumerate(ZH_TO_EN.values())}


class MockVm:
    """区域感知的 VM 采图/检测状态 mock（VM 检测退役后：采图走 VmFrameSource，
    检测状态由 FakeAssemblyBackend 消费）。

    region 由机械臂所在拍照位决定（MockRobotClient.move_joint 按目标 y 翻转），
    与真机语义一致：同一颜色查询，在物块区返回方块、在托盘区返回托盘。
    tray_covered=True 时托盘区检测返回空（模拟被方块遮挡）。遮挡按色持续：
    release 遮挡的是本次放置的托盘色（_covered_color），其他颜色托盘仍可见
    （issue #193 双帧确认要求遮挡持续 + issue #188 换序后下一步先查托盘，
    简单的"离开托盘区复位"会把下一步的不同色托盘也误遮）。
    """

    TRAY_SPACING_M = 0.020  # 相邻托盘间距（SixBlockVm 加宽到 0.050 避开消歧阈值边界）

    def __init__(self):
        self.tray_covered = False
        self._covered_color: str | None = None  # None = 遮挡所有色（测试直接置 flag 的旧语义）
        self._last_tray_color: str | None = None
        self._last_block_color: str | None = None  # 最近一次物块区测量的块色（release 固连模拟）
        self._placed: dict[str, int] = {}  # 已放置块色 → 托盘行序号（复检测量口径）
        self.region = "block"

    @property
    def is_connected(self):
        return True

    async def capture_task_card(self):
        return self._image_path

    async def probe(self):
        return True

    def note_block_color(self, color_en: str) -> None:
        """多目测量 seam 同步块色（release 固连模拟的块色来源）。"""
        self._last_block_color = color_en

    def find(self, color_en: str, capture_pose: RobotPose) -> list[VisionObject]:
        """定位检测（find_block/find_tray 消费）：输出绝对坐标米（VM 时代口径）。

        托盘区返回该色托盘自身行；已放置的同色块是另一候选，单候选 mock 不
        模拟双候选（双候选消歧场景由测试显式构造，如 TwoRedVm）。
        """
        if self.region == "block":
            self._last_block_color = color_en
            return [VisionObject(x=capture_pose.x + 0.0402, y=capture_pose.y - 0.0153)]
        if self.tray_covered and (self._covered_color is None or color_en == self._covered_color):
            return []
        self._last_tray_color = color_en  # release 据此确定遮挡的是哪色托盘
        return [self._tray_object(capture_pose, _TRAY_INDEX.get(color_en, 0))]

    def measure(self, color_en: str, capture_pose: RobotPose) -> list[VisionObject]:
        """落槽测量检测（measure_placement 消费）：已放置的块色
        出现在目标槽位行（复检最近点 = 预期槽位）。"""
        if self.region == "block":
            return [VisionObject(x=capture_pose.x + 0.0402, y=capture_pose.y - 0.0153)]
        if self.tray_covered and (self._covered_color is None or color_en == self._covered_color):
            return []
        if color_en in self._placed:
            return [self._tray_object(capture_pose, self._placed[color_en])]
        return [self._tray_object(capture_pose, _TRAY_INDEX.get(color_en, 0))]

    def _tray_object(self, capture_pose: RobotPose, idx: int) -> VisionObject:
        # 不同行托盘返回不同坐标（避免与已放置位置混淆）
        return VisionObject(x=capture_pose.x + 0.0105 + idx * self.TRAY_SPACING_M, y=capture_pose.y + 0.0302)

    def record_release(self) -> None:
        """release 固连模拟：最近测量的块色落到最近查到的托盘色行，托盘色被遮挡。"""
        self.tray_covered = True
        self._covered_color = self._last_tray_color
        if self._last_tray_color is not None and self._last_block_color is not None:
            self._placed[self._last_block_color] = _TRAY_INDEX.get(self._last_tray_color, 0)


class FakeAssemblyBackend(OpenCVDetectBackend):
    """OpenCV 检测后端替身：消费 MockVm 区域状态机输出绝对坐标候选（#1333 注入缝）。"""

    def __init__(self, vm: MockVm, base_dir):
        # 真父类构造：空模型 store + 隔离颜色档案目录（profile_for/建档颜色门走真实实现）
        super().__init__(
            CameraModelStore(Path(base_dir) / "camera_model.json"),
            # 档案目录与测试自建 store（tmp/colors）分开，避免磁盘档案串台
            color_profiles=ColorProfileStore(base_dir=Path(base_dir) / "colors_seeded"),
        )
        self.vm = vm

    def slot_floor_touch_z(self):
        # 测试边界：槽底平面存档恒在（真机由平面标定链存档；本替身无相机模型）
        return 0.06

    def table_plane_touch_z(self):
        # 测试边界：台面接触存档恒在（#1362 装配步高度换算消费，测试台面 z=0）
        return 0.0

    def plane_archives(self):
        """测试边界：平面存档恒在（与 slot/table 接触常数同源，revision 固定 1；
        #1397 动作目标组装按当前支撑平面 + 块高解算，替身无相机模型故直接给存档）。"""
        return PlaneArchives(slot_floor_touch_z=0.06, table_touch_z=0.0, revision=1)

    async def detect_with_evidence(self, color, waypoint, capture_pose, *, plane=None):
        color_en = to_en(color)
        objects = self.vm.find(color_en, capture_pose)
        return self._batch(color_en, objects, capture_pose, plane)

    async def detect_colors(self, colors, waypoint, capture_pose, *, plane=None):
        return {
            color: self._batch(to_en(color), self.vm.measure(to_en(color), capture_pose), capture_pose, plane)
            for color in colors
        }

    def _batch(self, color_en, objects, capture_pose, plane):
        # detections 与 objects 一一对齐（issue #673 生产接缝）
        detections = [
            ColorCandidate(
                color=color_en, center_px=(0.0, 0.0), corners_px=(), area_px=1.0, angle_deg=obj.angle, quality=None
            )
            for obj in objects
        ]
        return OpenCVDetectionBatch(
            objects=objects,
            detections=detections,
            image_path=self.vm._image_path,
            plane=plane,
            capture_pose=capture_pose,
        )


class FlowMultiview(FakeMultiview):
    """把多目测量的块色同步给 VM 状态机（release 固连模拟的块色来源）。"""

    def __init__(self, vm: MockVm):
        super().__init__()
        self.vm = vm

    async def measure_instance(self, *, instance, **kwargs):
        self.vm.note_block_color(to_en(instance.color))
        return await super().measure_instance(instance=instance, **kwargs)


class SixBlockVm(MockVm):
    """托盘间距加大到 50mm（默认 20mm 恰好等于消歧阈值边界，浮点误差会误排除）。

    多步全流程（5+0/6+0/5+1）测试共用（原 test_full_six_block_assembly 局部类提升）。"""

    TRAY_SPACING_M = 0.050


# ─── Mock 机械臂客户端（供 RobotService） ───


class MockRobotClient:
    """位姿跟踪 mock：movej/movel 更新当前位姿，get_pose 返回真实所在（issue #188 起
    单步循环按"当前位姿 vs 观察位点位"决定是否跳过 goto，mock 必须反映运动结果）。"""

    _HOME_POSE = RobotPose(x=0.3, y=-0.2, z=0.15)  # 初始位姿 = source 拍照位

    def __init__(self, vm=None, move_delay=0.0):
        self.commands: list[str] = []
        self.movej_speeds: list[SpeedGear | str] = []
        self._vm = vm
        self._move_delay = move_delay
        self._pose = self._HOME_POSE

    @property
    def is_connected(self):
        return True

    async def _rec(self, cmd):
        self.commands.append(cmd)
        if self._move_delay:
            await asyncio.sleep(self._move_delay)
        return True

    async def probe(self):
        return True

    async def movej(self, pose, speed_gear=SpeedGear.MEDIUM):
        self.movej_speeds.append(speed_gear)
        self._pose = pose
        if self._vm is not None:
            self._vm.region = "tray" if pose.y > 0 else "block"  # 区域由机械臂所在拍照位决定
        return await self._rec("MOVEJ")

    async def movel(self, pose, speed_gear=SpeedGear.MEDIUM):
        self._pose = pose
        return await self._rec("MOVEL")

    async def move_rel(self, *a, speed_gear=SpeedGear.MEDIUM):
        return await self._rec("MOVE_REL")

    async def rotate_rel(self, *a, speed_gear=SpeedGear.MEDIUM):
        return await self._rec("ROTATE_REL")

    async def descend(self, d, speed_gear=SpeedGear.MEDIUM):
        return await self._rec("DESCEND")

    async def ascend(self, d, speed_gear=SpeedGear.MEDIUM):
        return await self._rec("ASCEND")

    async def grip(self):
        return await self._rec("GRIP")

    async def release(self):
        if self._vm is not None:
            self._vm.record_release()  # 放下方块后托盘被遮挡 + 块固连到槽位行
        return await self._rec("RELEASE")

    async def light_on(self):
        return await self._rec("LIGHT_ON")

    async def light_off(self):
        return await self._rec("LIGHT_OFF")

    async def get_pose(self):
        return self._pose


# ─── 上下文工厂 ───


def make_ctx(
    tmp_path,
    *,
    intent="task1",
    assembly_tasks=None,
    assembly_unresolved=(),
    move_delay=0.0,
    multiview=None,
    vm=None,
):
    image = tmp_path / "card.jpeg"
    image.write_bytes(b"\xff\xd8\xff")  # 伪 jpeg

    config = AppConfig(_env_file=None)
    config.speech_assets_dir = str(tmp_path)

    vm = vm or MockVm()
    vm._image_path = str(image)
    robot_client = MockRobotClient(vm=vm, move_delay=move_delay)
    workspace = AssemblyWorkspace(FakeCompensation())

    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    # 物块区/托盘区拍照位分开（区域由拍照位决定）：源区 y<0，目标区 y>0
    waypoints.set(SCENE_OBS, SOURCE_POSE)
    waypoints.set(TASK_CARD_OBS, SOURCE_POSE)
    waypoints.set(WAYPOINT_SOURCE_OBS, SOURCE_POSE)
    waypoints.set(WAYPOINT_TARGET_OBS, TARGET_POSE)
    # 目标侧持块观察位（#1398 携带观察独立位）：不默认复用空载 target_area_obs
    waypoints.set(WAYPOINT_CARRY_OBS, CARRY_POSE)
    # 未示教守卫（issue #1027）：HOME 模板已归零占位，复位/收尾 go_home 前须示教
    waypoints.set(HOME, RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0), note="原点")

    backend = FakeAssemblyBackend(vm, tmp_path)
    # 预置九色档案（生产语义：目标观察位档案齐备，position_prior_colors 颜色门全放行）
    sample = ColorSample(ranges=[{"H": (0, 10), "S": (80, 255), "V": (80, 255)}], area=1000)
    for color in ZH_TO_EN.values():
        backend.color_profiles.add_sample(TARGET_AREA_OBS, color, sample)
    robot_service = RobotService(robot_client, waypoints, config)
    speech = FakeSpeechClient()
    vision_service = VisionService(vm, backend, frame_source=VmFrameSource(vm))
    # 高度域组合根接线（#1364）：与生产 cli.py 同构——唯一 store/service/builder +
    # 共享观察域 explorer 注入 ctx；registry 任务工厂只消费不另建（接线锁文件断言
    # 同实例）。builder 的多目运动端口用 TaskMotionMultiviewAdapter 生产口径
    cancel = CancellationGuard()
    sites = ObservationSiteStore(str(tmp_path / "observation_sites.json"))
    height_multiview = multiview if multiview is not None else FlowMultiview(vm)
    explorer = ObservationExplorer(
        robot=robot_service,
        vision=vision_service,
        workspace=workspace,
        sites=sites,
        log=lambda module, action, data: None,
        cancel=cancel,
    )
    height_store = ManualHeightProfileStore(tmp_path / "assembly" / "manual_block_heights.json")
    heights = BlockHeightService(height_store)
    height_builder = BlockHeightCatalogBuilder(
        explorer=explorer,
        multiview=height_multiview,
        heights=heights,
        vision=vision_service,
        sites=sites,
        cancel=cancel,
        log=lambda module, action, data: None,
        multiview_motion_factory=lambda motion: TaskMotionMultiviewAdapter(motion, robot_service, area="source"),
    )
    # 静态托盘构型档案（#1339 W2）：预存与测试网格自洽的六槽档案——runner 侧
    # bootstrap 经 ctx.tray_profiles 校验 FakeExplorer 默认提交包（生产 cli 同构）
    tray_profile_store = TrayProfileStore(tmp_path / "tray_profile")
    tray_profile_store.save(grid_baseline_profile())
    ctx = AgentContext(
        config=config,
        speech=speech,
        announcer=Announcer(speech),
        vision=vision_service,
        robot=robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot_service,
        ),
        ai=MockAI(intent=intent, assembly_tasks=assembly_tasks, assembly_unresolved=assembly_unresolved),
        workspace=workspace,
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        # 观察点配置 v2（#1333 W3b）：默认文档（三主位）；任务二观察链路经它装配
        sites=sites,
        multiview=height_multiview,
        gui=None,
        logger=None,
        cancel=cancel,
        heights=heights,
        height_builder=height_builder,
        explorer=explorer,
        tray_profiles=tray_profile_store,
    )
    return ctx, vm, robot_client


# ─── 颜色映射 ───


class TestColors:
    def test_to_en(self):
        assert to_en("红") == "RED"
        assert to_en("红色") == "RED"
        assert to_en("red") == "RED"
        assert to_en("PURPLE") == "PURPLE"

    def test_to_zh(self):
        assert to_zh("RED") == "红"
        assert to_zh("purple") == "紫"
        assert to_zh("黄") == "黄"
        assert to_zh("绿色") == "绿"


# ─── 任务一 ───


class TestSceneTask:
    @pytest.mark.asyncio
    async def test_cancel_checkpoint(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path)
        ctx.cancel.request_cancel()
        task = SceneRecognitionTask(ctx, ctx.cancel)
        from embodied_agent.agent.context import TaskCancelledError

        with pytest.raises(TaskCancelledError):
            await task.start()


# ─── 任务二 ───


# 六步全流程配对（test_full_six_block_assembly 复检帧脚本按此出帧）
_SIX_STEPS = (("红", "黄"), ("绿", "红"), ("蓝", "绿"), ("紫", "蓝"), ("橙", "紫"), ("黄", "橙"))

# 四步入槽配对（4+0 合法组合，#1338 §二.2：无叠放）
_FOUR_TRAY_STEPS = (("红", "黄"), ("绿", "红"), ("蓝", "绿"), ("紫", "蓝"))


# ─── 整线回归公共断言（#1402：语音/报告/状态机顺序，四套全流程用例共用实现） ───


def _assert_state_machine_order(explorer, step_count: int) -> None:
    """新状态机顺序（#1402）：每步源区定位单帧先于抓取、目标侧携带单帧、复检单帧；
    旧 tray_locate（先拍目标托盘再抓块）帧零调用（#1398 退役，服务端无默认双拍）。"""
    stages = [call[0] for call in explorer.observe_calls]
    assert stages == [
        stage for _ in range(step_count) for stage in ("block_locate", "carried_recheck", "placement_check")
    ]
    assert "tray_locate" not in stages  # 旧「先拍托盘再抓块」定位帧随 #1398 退役


def _assert_report_evidence_projections(report) -> None:
    """#1400 报告投影（成功全流程口径）：每步失败统计/阶段/恢复/prerequisite/证据 ID
    键齐全；零失败零恢复路径证据 ID 为空列表（非空证据链由失败/恢复用例与
    height_catalog 证据承担，见 _assert_height_evidence_ids）。"""
    for record in report["tasks"]:
        assert record["step_failure_count"] == 0
        assert record["failure_stages"] == []
        assert record["recovery"] is None
        assert record["prerequisite_unavailable"] is False
        assert "evidence_ids" in record
        assert record["evidence_ids"] == []


def _assert_height_evidence_ids(tmp_path) -> None:
    """高度证据链（#1402「证据 ID 非空」）：MULTIVIEW 开局建档逐实例测量证据经
    service 记录并随 height_catalog 证据落盘，每条记录 evidence_ids 非空。"""
    files = list((tmp_path / "evidence").glob("height_catalog_*.json"))
    assert len(files) == 1
    catalog = json.loads(files[0].read_text("utf-8"))
    assert catalog["records"], "高度目录证据无记录"
    assert all(record["evidence_ids"] for record in catalog["records"])


def _assert_task_done_announcement(ctx, *, expected: bool) -> None:
    """完成播报（#1402）：COMPLETED 收口播 task_done.wav；非成功收口（skips/failed）不发。"""
    assert any(f.endswith("task_done.wav") for f in ctx.speech.files) is expected


class TestAssemblyTask:
    @pytest.mark.asyncio
    async def test_occupied_tray_skipped(self, tmp_path):
        """目标托盘已被占用（前面指令放过）→ 跳过，该条不发抓取命令。

        三态（#1338 §九）：1 完成 + 1 跳过 = COMPLETED_WITH_SKIPS，start() 返回
        False（不伪装完整成功）。"""
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="黄"),  # 黄托盘已被第一条占用
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                # 入槽携带复核（#1338 §6 tray 路径）：目标侧照片确认被携带红块可见
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # COMPLETED_WITH_SKIPS
        # 只有第一条执行了抓放
        assert robot.commands.count("GRIP") == 1
        await ctx.announcer.wait_idle()
        assert any("已占用" in s for s in ctx.speech.spoken)
        report = latest_report(tmp_path)
        assert report["status"] == "completed_with_skips"
        assert [r["status"] for r in report["tasks"]] == ["completed", "skipped"]

    @pytest.mark.asyncio
    async def test_block_missing_skipped(self, tmp_path):
        """托盘定位成功而源区找不到方块 → 播报缺失并跳过（issue #188 换序后先拍托盘）。

        #1362 后源块定位走观察链单帧（不再走多目失败态）：源区无可见块 =
        BLOCK_NOT_FOUND。三态：0 完成 = FAILED，start() 返回 False。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        runner = make_assembly_runner(ctx, explorer=FakeExplorer())  # 源区无块候选
        assert await runner.start() is False  # FAILED
        assert "GRIP" not in robot.commands
        await ctx.announcer.wait_idle()
        assert any("方块缺失" in s for s in ctx.speech.spoken)
        assert latest_report(tmp_path)["status"] == "failed"

    @pytest.mark.asyncio
    async def test_height_unresolved_skipped(self, tmp_path):
        """块定位成功而高度补测不过质量闸 → HEIGHT_UNRESOLVED 跳过（#1362：
        开局建档与抓取前补测都不退回单目/历史高度）。三态：0 完成 = FAILED。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(
            tmp_path,
            intent="task2",
            assembly_tasks=tasks,
            multiview=FakeMultiview(status="unresolved"),
        )
        explorer = FakeExplorer(source_blocks=("RED",))
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # FAILED
        assert "GRIP" not in robot.commands
        await ctx.announcer.wait_idle()
        assert any("高度测量未确定" in s for s in ctx.speech.spoken)
        assert latest_report(tmp_path)["status"] == "failed"

    @pytest.mark.asyncio
    async def test_tray_missing_skipped_after_pick_keeps_lifted(self, tmp_path):
        """目标区找不到托盘 → 播报托盘识别失败并跳过（#1398 新顺序：源区定位 +
        抓取先完成，目标侧携带单帧经 W6 三态闸判板状态不可信 → TRAY_POSE_UNCERTAIN）。

        三态：0 完成 = FAILED，start() 返回 False。"""

        class NoTrayVm(MockVm):
            def find(self, color_en, capture_pose):
                if self.region == "tray":
                    return []
                return super().find(color_en, capture_pose)

        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, vm=NoTrayVm())
        # 目标侧携带单帧无目标色槽观测（空帧）→ W6 三态闸判「无拟合 = 板状态不可信」
        # TRAY_POSE_UNCERTAIN（不消费恒等传播的旧坐标；旧 TRAY_NOT_FOUND 并入闸语义）
        explorer = FakeExplorer(frames={"carried_recheck": [make_snapshot()]}, source_blocks=("RED",))
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # FAILED
        assert "GRIP" in robot.commands  # 源区定位 + 抓取先完成（#1398 新顺序）
        assert "RELEASE" not in robot.commands  # 保持抬升不释放
        # 复检帧未采（携带帧板状态不可信后链路短路）
        assert all(stage != "placement_check" for stage, _site, _session, _roles in explorer.observe_calls)
        await ctx.announcer.wait_idle()
        assert any("位姿不可重建" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_parse_failure_writes_failed_report(self, tmp_path):
        """顶层解析失败（#1338 §九.4）：AI 无任何可归一化步骤 → FAILED，且证据侧
        落三态报告（#1367 评审 P2：early-return 不丢 FAILED 证据）。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=None)  # MockAI success=False
        runner = make_assembly_runner(ctx, explorer=FakeExplorer())
        assert await runner.start() is False  # FAILED
        await ctx.announcer.wait_idle()
        report = latest_report(tmp_path)
        assert report["status"] == "failed"
        assert report["parse_success"] is False
        assert report["success"] is False
        assert report["card_total"] == 0
        assert report["done"] == 0
        assert report["tasks"] == []
        # 报告携带解析所消费的规则 profile（#1368 报告字段；MockAI 不设 profile，
        # 生产经 AIClient 填默认「现行赛制」）
        assert report["rule_profile"] == ""

    @pytest.mark.asyncio
    async def test_bootstrap_tray_profiles_unwired_raises(self, tmp_path):
        """#1339 W2 组合根纪律：ctx.tray_profiles 未接线（None）→ bootstrap 前
        显式 RuntimeError（生产恒接线，测试边界显式报错不兜底）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        ctx.tray_profiles = None
        runner = make_assembly_runner(ctx, explorer=FakeExplorer())

        with pytest.raises(RuntimeError, match="TrayProfileStore"):
            await runner.start()

    @pytest.mark.asyncio
    async def test_bootstrap_failure_writes_failed_report(self, tmp_path):
        """托盘基线失败（#1338 §九.4/#1367 评审 P2）：bootstrap 探索未确认 →
        FAILED，且证据侧落三态报告。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        # snapshot 无 tray_area CONFIRMED 绑定 → 探索未确认（binding_for 返回 None）
        explorer = FakeExplorer(snapshot=tray_baseline_snapshot(slot_priors()))
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # FAILED
        assert "GRIP" not in robot.commands
        await ctx.announcer.wait_idle()
        report = latest_report(tmp_path)
        assert report["status"] == "failed"
        assert report["parse_success"] is True  # 解析正常，托盘基线失败
        assert report["success"] is False
        assert report["done"] == 0

    @pytest.mark.asyncio
    async def test_baseline_submission_validation_failure_writes_failed_report(self, tmp_path):
        """托盘基线提交校验失败（#1339 W2 遗留，Spec item7 P3）：snapshot 已 CONFIRMED
        但提交包非法（缺槽）→ record_tray_baseline 抛 ValueError → 任务优雅失败
        （FAILED 事件 + 报告落盘 + return False），不向 orchestrator 穿透裸 ValueError。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)

        class InvalidSubmissionExplorer(FakeExplorer):
            def tray_baseline_submission(self, session_id):
                sub = super().tray_baseline_submission(session_id)
                if sub is None:
                    return None
                return replace(sub, slots=sub.slots[:-1])  # 缺一槽 = 非法提交包

        explorer = InvalidSubmissionExplorer()
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # FAILED
        assert "GRIP" not in robot.commands
        await ctx.announcer.wait_idle()
        # 与探索未确认同构安全失败：事件播报（AREA_EXPLORATION_FAILED 文案）+ FAILED 报告
        assert any("托盘区探索失败" in s for s in ctx.speech.spoken)
        report = latest_report(tmp_path)
        assert report["status"] == "failed"
        assert report["parse_success"] is True
        assert report["success"] is False
        assert report["done"] == 0
        assert report["tasks"] == []

    @pytest.mark.asyncio
    async def test_full_six_block_assembly(self, tmp_path):
        """6 条装配指令全流程：红→黄, 绿→红, 蓝→绿, 紫→蓝, 橙→紫, 黄→橙。

        验证：
        - 6 次 GRIP + 6 次 RELEASE
        - ctx.workspace 已放置累计 6 条记录
        - 消歧正确：placed_exclusions 递增，后续 find_block/find_tray 不受干扰
        - 证据文件落盘
        """
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
            AssemblyTask(seq=3, block_color="蓝", target_kind="tray", target_color="绿"),
            AssemblyTask(seq=4, block_color="紫", target_kind="tray", target_color="蓝"),
            AssemblyTask(seq=5, block_color="橙", target_kind="tray", target_color="紫"),
            AssemblyTask(seq=6, block_color="黄", target_kind="tray", target_color="橙"),
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, vm=SixBlockVm())
        # 六步复检帧：每步块色候选落在目标槽（bootstrap 基线 = FakeExplorer 确认快照）；
        # 入槽携带复核帧（#1338 §6 tray 路径）：每步目标侧照片确认被携带块可见；
        # source_blocks 六色 = 源区可见块集合（开局建档逐实例一次多目，#1362）
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame(b, t) for b, t in _SIX_STEPS],
                "carried_recheck": [carried_tray_frame(b, t) for b, t in _SIX_STEPS],
            },
            source_blocks=("RED", "GREEN", "BLUE", "PURPLE", "ORANGE", "YELLOW"),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is True

        # 6 轮抓放
        assert robot.commands.count("GRIP") == 6
        assert robot.commands.count("RELEASE") == 6

        # 已放置状态：6 条记录，方块色→托盘色（基线由 bootstrap 快照建立，
        # 实例色由单步 register_instance_color 登记——无需测试侧补装配）
        assert ctx.workspace.placement_of("红") == "黄"
        assert ctx.workspace.placement_of("绿") == "红"
        assert ctx.workspace.placement_of("蓝") == "绿"
        assert ctx.workspace.placement_of("紫") == "蓝"
        assert ctx.workspace.placement_of("橙") == "紫"
        assert ctx.workspace.placement_of("黄") == "橙"
        assert sum(1 for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)) == 6

        # 消歧：placed_exclusions 累计 6 个基坐标（每次放置后递增）
        assert len(ctx.workspace.placed_exclusions()) == 6

        # 总起句 + 6 条步首预告（issue #340）：恰好一句总起含"共 6 步"；
        # 分句每步恰好一次、按任务序完整覆盖 6 条指令（任务书"复述指令内容"）
        await ctx.announcer.wait_idle()
        opening = [s for s in ctx.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 6 步。"]
        previews = [s for s in ctx.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            "第1步，把红方块放到黄托盘上。",
            "第2步，把绿方块放到红托盘上。",
            "第3步，把蓝方块放到绿托盘上。",
            "第4步，把紫方块放到蓝托盘上。",
            "第5步，把橙方块放到紫托盘上。",
            "第6步，把黄方块放到橙托盘上。",
        ]

        # 证据落盘：指令 JSON + 报告
        evidence_files = list((tmp_path / "evidence").glob("*"))
        assert any(f.name.startswith("assembly_") for f in evidence_files)
        assert any(f.name.startswith("report_task2_") for f in evidence_files)
        assert any(f.name.startswith("taskcard2_") for f in evidence_files)

        # 任务报告记录每实例最终高度来源与 revision（#1340 W6/#1362 验收）：
        # 六实例 MULTIVIEW/valid，测量 revision 单调；建档后步骤零补测
        report = json.loads(sorted((tmp_path / "evidence").glob("report_task2_*.json"))[-1].read_text("utf-8"))
        assert report["height_mode"] == "multiview"
        records = {r["instance_id"]: r for r in report["height_records"]}
        assert len(records) == 6
        assert all(r["source"] == "multiview" and r["state"] == "valid" for r in records.values())
        assert all(r["height_m"] == pytest.approx(0.03) for r in records.values())
        revisions = [r["measurement_revision"] for r in records.values()]
        assert revisions == sorted(revisions)

        # #1402 整线回归口径：完成播报（task_done.wav）+ 报告证据（#1400 投影 +
        # 高度证据 ID 非空）+ 新状态机顺序（源区先于抓取、目标侧单帧、无旧定位帧）
        _assert_task_done_announcement(ctx, expected=True)
        _assert_report_evidence_projections(report)
        _assert_height_evidence_ids(tmp_path)
        _assert_state_machine_order(explorer, step_count=6)

    @pytest.mark.asyncio
    async def test_four_zero_full_flow(self, tmp_path):
        """4 条入槽（4+0 合法组合，#1338 §二.2：四步入槽无叠放）全流程 →
        COMPLETED，start() 返回 True。

        #1402 整线回归口径：语音反馈（总起句 + 每步步首预告 + 完成播报）、报告
        证据（#1400 投影字段 + 高度证据 ID 非空落盘）、新状态机顺序（源区先于
        抓取、目标侧单帧、旧 tray_locate 帧零调用）。
        """
        tasks = [
            AssemblyTask(seq=index, block_color=block, target_kind="tray", target_color=tray)
            for index, (block, tray) in enumerate(_FOUR_TRAY_STEPS, start=1)
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, vm=SixBlockVm())
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame(b, t) for b, t in _FOUR_TRAY_STEPS],
                # 入槽携带复核（#1338 §6 tray 路径）：目标侧单帧确认被携带块可见
                "carried_recheck": [carried_tray_frame(b, t) for b, t in _FOUR_TRAY_STEPS],
            },
            source_blocks=("RED", "GREEN", "BLUE", "PURPLE"),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is True  # COMPLETED

        # 4 轮抓放：4 槽被占（红→黄、绿→红、蓝→绿、紫→蓝）
        assert robot.commands.count("GRIP") == 4
        assert robot.commands.count("RELEASE") == 4
        assert ctx.workspace.placement_of("红") == "黄"
        assert ctx.workspace.placement_of("绿") == "红"
        assert ctx.workspace.placement_of("蓝") == "绿"
        assert ctx.workspace.placement_of("紫") == "蓝"
        assert sum(1 for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)) == 4

        # 语音：总起句 + 4 条步首预告 + 完成播报（issue #340 + #1402）
        await ctx.announcer.wait_idle()
        opening = [s for s in ctx.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 4 步。"]
        previews = [s for s in ctx.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            "第1步，把红方块放到黄托盘上。",
            "第2步，把绿方块放到红托盘上。",
            "第3步，把蓝方块放到绿托盘上。",
            "第4步，把紫方块放到蓝托盘上。",
        ]
        _assert_task_done_announcement(ctx, expected=True)

        # 报告：三态 COMPLETED + 实例解析 + #1400 投影 + 高度证据链
        report = latest_report(tmp_path)
        assert report["status"] == "completed"
        assert report["card_total"] == 4
        assert report["done"] == 4
        assert report["skipped"] == 0
        assert len(report["tasks"]) == 4
        assert [record["seq"] for record in report["tasks"]] == [1, 2, 3, 4]
        assert all(
            record["target_ref"] is not None and record["target_ref"]["kind"] == "tray" for record in report["tasks"]
        )
        _assert_report_evidence_projections(report)
        _assert_height_evidence_ids(tmp_path)

        # 新状态机顺序（#1402）：源区先于抓取、目标侧携带单帧、复检单帧
        _assert_state_machine_order(explorer, step_count=4)

    @pytest.mark.asyncio
    async def test_manual_mode_report_records_manual_consumption(self, tmp_path):
        """MANUAL 模式任务报告高度档案（#1362 P2 修复）：每实例最终高度来源
        =manual + 人工值 + 人工配置 revision，报告附 manual_profile_revision。

        MANUAL 全程无视觉记录：逐实例消费经 step 解析登记到 service（公开接口
        ``record_manual_consumption``），报告从会话快照投影（不读私有字段）。
        """
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        # 预填人工档案（红=25mm，revision 1→2），再以同源根组装高度栈并切 MANUAL
        root = tmp_path / "height"
        store = ManualHeightProfileStore(root / "assembly" / "manual_block_heights.json")
        store.save(expected_revision=1, heights_mm={"RED": 25.0})
        heights, builder = make_height_stack(
            root,
            explorer=explorer,
            multiview=ctx.multiview,
            vision=ctx.vision,
            sites=ctx.sites,
            cancel=ctx.cancel,
            log=ctx.log,
            robot=ctx.robot,
        )
        heights.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
        runner = make_assembly_runner(ctx, explorer=explorer, heights=heights, height_builder=builder)
        assert await runner.start() is True

        report = json.loads(sorted((tmp_path / "evidence").glob("report_task2_*.json"))[-1].read_text("utf-8"))
        assert report["height_mode"] == "manual"
        assert report["manual_profile_revision"] == 2
        # MANUAL 不建档不补测：无视觉记录，每实例来源=manual + 值 + profile revision
        assert all(r["source"] != "multiview" for r in report["height_records"])
        manual_records = [r for r in report["height_records"] if r["source"] == "manual"]
        assert len(manual_records) == 1
        record = manual_records[0]
        assert record["color"] == "RED"
        assert record["height_m"] == pytest.approx(0.025)  # 25mm → m
        assert record["source_revision"] == 2

    @pytest.mark.asyncio
    async def test_height_report_records_carry_remeasure_counts(self, tmp_path):
        """任务报告每实例高度记录带 remeasure_count/rebuild_count 键（#1374）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is True
        report = latest_report(tmp_path)
        records = report["height_records"]
        assert records
        for record in records:
            assert "remeasure_count" in record
            assert "rebuild_count" in record
            assert record["remeasure_count"] == 0
            assert record["rebuild_count"] == 0

    @pytest.mark.asyncio
    async def test_source_changes_evidence_written_empty(self, tmp_path):
        """无模式切换会话：finally 仍落 height_source_changes_*.json（changes 空数组，#1369）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is True
        files = list((tmp_path / "evidence").glob("height_source_changes_*_*.json"))
        assert len(files) == 1
        payload = json.loads(files[0].read_text("utf-8"))
        assert "session_id" in payload
        assert payload["changes"] == []  # 本局无模式切换 → 空数组也落盘

    @pytest.mark.asyncio
    async def test_source_changes_evidence_includes_in_game_switch(self, tmp_path, monkeypatch):
        """本局发生模式切换（开局两次语音切换）：finally 落盘证据含本局变更（#1369）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        heights, builder = make_height_stack(
            tmp_path / "height",
            explorer=explorer,
            multiview=ctx.multiview,
            vision=ctx.vision,
            sites=ctx.sites,
            cancel=ctx.cancel,
            log=ctx.log,
            robot=ctx.robot,
        )
        # 开局即模拟两次语音切换（切人工 → 切回视觉），经公开 request_mode 聚合进会话
        orig_start = heights.start_session

        def _start_with_switches(session_id):
            snap = orig_start(session_id)
            heights.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
            heights.request_mode(HeightSourceMode.MULTIVIEW, request_text="切换到视觉测量")
            return snap

        monkeypatch.setattr(heights, "start_session", _start_with_switches)
        runner = make_assembly_runner(ctx, explorer=explorer, heights=heights, height_builder=builder)
        assert await runner.start() is True
        files = list((tmp_path / "evidence").glob("height_source_changes_*_*.json"))
        assert len(files) == 1
        payload = json.loads(files[0].read_text("utf-8"))
        assert [c["requested_mode"] for c in payload["changes"]] == ["manual", "multiview"]
        assert payload["changes"][0]["old_mode"] == "multiview"
        assert all(c["session_id"] == payload["session_id"] for c in payload["changes"])

    @pytest.mark.asyncio
    async def test_evidence_write_failure_still_closes_height_session(self, tmp_path, monkeypatch):
        """证据写盘失败不得跳过高度会话收口（#1364 Spec-P2）：finally 先
        end_session 再 save_height_catalog——写盘抛 OSError 时本局会话不残留
        （残留会令下一局 start_session 直接 RuntimeError），原始异常仍如实传播。
        """
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        heights, builder = make_height_stack(
            tmp_path / "height",
            explorer=explorer,
            multiview=ctx.multiview,
            vision=ctx.vision,
            sites=ctx.sites,
            cancel=ctx.cancel,
            log=ctx.log,
            robot=ctx.robot,
        )
        runner = make_assembly_runner(ctx, explorer=explorer, heights=heights, height_builder=builder)

        def _disk_full(session_id, snapshot):
            raise OSError("磁盘满")

        monkeypatch.setattr(ctx.evidence, "save_height_catalog", _disk_full)
        with pytest.raises(OSError, match="磁盘满"):
            await runner.start()

        # 会话已收口：残留会话会令下一局 start_session 抛 RuntimeError（公开接口断言）
        assert heights.start_session("s2").session_id == "s2"

    @pytest.mark.asyncio
    async def test_height_catalog_failure_still_writes_source_changes(self, tmp_path, monkeypatch):
        """finally 两份证据独立落盘（W4h 评审 SP-04）：save_height_catalog 抛错时
        save_height_source_changes 仍执行落盘，且原始异常仍上抛、会话已收口不残留。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        heights, builder = make_height_stack(
            tmp_path / "height",
            explorer=explorer,
            multiview=ctx.multiview,
            vision=ctx.vision,
            sites=ctx.sites,
            cancel=ctx.cancel,
            log=ctx.log,
            robot=ctx.robot,
        )
        runner = make_assembly_runner(ctx, explorer=explorer, heights=heights, height_builder=builder)

        def _disk_full(session_id, snapshot):
            raise OSError("磁盘满")

        monkeypatch.setattr(ctx.evidence, "save_height_catalog", _disk_full)
        with pytest.raises(OSError, match="磁盘满"):
            await runner.start()

        # catalog 失败不吞另一份：#1369 来源变更证据（空数组也落）仍在 catalog 后落盘
        files = list((tmp_path / "evidence").glob("height_source_changes_*_*.json"))
        assert len(files) == 1
        payload = json.loads(files[0].read_text("utf-8"))
        assert payload["changes"] == []
        # 会话已收口（异常上抛也不残留会话）
        assert heights.start_session("s2").session_id == "s2"

    @pytest.mark.asyncio
    async def test_both_evidence_saves_fail_raise_first_chained_second(self, tmp_path, monkeypatch):
        """finally 双证据都失败（W4h 评审 P3 第一条）：raise 第一个异常并链式携带
        第二个（``__cause__``），保序不颠倒；会话已收口不残留。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, _robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED",),
        )
        heights, builder = make_height_stack(
            tmp_path / "height",
            explorer=explorer,
            multiview=ctx.multiview,
            vision=ctx.vision,
            sites=ctx.sites,
            cancel=ctx.cancel,
            log=ctx.log,
            robot=ctx.robot,
        )
        runner = make_assembly_runner(ctx, explorer=explorer, heights=heights, height_builder=builder)

        def _catalog_fail(session_id, snapshot):
            raise OSError("目录写盘失败")

        def _changes_fail(session_id, changes):
            raise RuntimeError("变更写盘失败")

        monkeypatch.setattr(ctx.evidence, "save_height_catalog", _catalog_fail)
        monkeypatch.setattr(ctx.evidence, "save_height_source_changes", _changes_fail)
        with pytest.raises(OSError, match="目录写盘失败") as excinfo:
            await runner.start()
        # 第二个异常链式携带（第一个为主异常、第二个为 cause）
        assert isinstance(excinfo.value.__cause__, RuntimeError)
        assert str(excinfo.value.__cause__) == "变更写盘失败"
        # 会话已收口（异常上抛也不残留会话）
        assert heights.start_session("s2").session_id == "s2"

    # 五条入槽配对（5+0 / 5+1 复检帧脚本按此出帧）
    _FIVE_TRAY_STEPS = (("红", "黄"), ("绿", "红"), ("蓝", "绿"), ("紫", "蓝"), ("橙", "紫"))

    @pytest.mark.asyncio
    async def test_five_zero_full_flow(self, tmp_path):
        """5 条入槽（5+0 合法组合，#1338 §二.2）全流程 → COMPLETED，start() 返回 True。"""
        tasks = [
            AssemblyTask(seq=index, block_color=block, target_kind="tray", target_color=tray)
            for index, (block, tray) in enumerate(self._FIVE_TRAY_STEPS, start=1)
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, vm=SixBlockVm())
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame(b, t) for b, t in self._FIVE_TRAY_STEPS],
                # 入槽携带复核（#1338 §6 tray 路径）：每步目标侧照片确认被携带块可见
                "carried_recheck": [carried_tray_frame(b, t) for b, t in self._FIVE_TRAY_STEPS],
            },
            source_blocks=("RED", "GREEN", "BLUE", "PURPLE", "ORANGE"),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is True  # COMPLETED
        assert robot.commands.count("GRIP") == 5
        assert robot.commands.count("RELEASE") == 5
        report = latest_report(tmp_path)
        assert report["status"] == "completed"
        assert report["card_total"] == 5
        assert report["done"] == 5
        assert report["skipped"] == 0
        # 报告实例解析字段（#1367 评审 P1）：所有 tray 步 target_ref 非空（执行时
        # 解析，不因执行后槽被占而失真）
        assert len(report["tasks"]) == 5
        assert all(
            record["target_ref"] is not None and record["target_ref"]["kind"] == "tray" for record in report["tasks"]
        )
        assert [record["seq"] for record in report["tasks"]] == [1, 2, 3, 4, 5]

        # #1402 整线回归口径：语音（总起句＋5 条步首预告＋完成播报）+ 报告证据
        # （#1400 投影 + 高度证据 ID 非空）+ 新状态机顺序（源区先于抓取、目标侧单帧）
        await ctx.announcer.wait_idle()
        opening = [s for s in ctx.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 5 步。"]
        previews = [s for s in ctx.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            f"第{index}步，把{block}方块放到{tray}托盘上。"
            for index, (block, tray) in enumerate(self._FIVE_TRAY_STEPS, start=1)
        ]
        _assert_task_done_announcement(ctx, expected=True)
        _assert_report_evidence_projections(report)
        _assert_height_evidence_ids(tmp_path)
        _assert_state_machine_order(explorer, step_count=5)

    @pytest.mark.asyncio
    async def test_five_plus_one_stack_flow(self, tmp_path):
        """5 条入槽 + 1 条叠放（5+1 合法组合，#1338 §二.2）全流程 → COMPLETED。

        第 6 步黄块叠放到橙块上（橙块第 5 步入紫托盘），叠放步按 target_kind
        分派、叠放前重观测承载顶面、建立独立 BlockOnBlockRelation 不伪装成槽
        固连（放置清单不重复派生）。"""
        tasks = [
            AssemblyTask(seq=index, block_color=block, target_kind="tray", target_color=tray)
            for index, (block, tray) in enumerate(self._FIVE_TRAY_STEPS, start=1)
        ]
        tasks.append(AssemblyTask(seq=6, block_color="黄", target_kind="block", target_color="橙"))
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, vm=SixBlockVm())
        explorer = FakeExplorer(
            frames={
                # 前 5 条入槽复检帧 + 第 6 步叠放复检（黄块落在承载橙块顶面 = 紫槽位）
                "placement_check": [recheck_frame(b, t) for b, t in self._FIVE_TRAY_STEPS]
                + [recheck_frame("黄", "紫")],
                # 携带复核：前 5 条入槽目标侧照片确认被携带块可见（#1338 §6 tray
                # 路径），第 6 步叠放帧含承载橙 + 被携带黄（叠放承载重观测在携带帧内）
                "carried_recheck": [carried_tray_frame(b, t) for b, t in self._FIVE_TRAY_STEPS]
                + [stack_carried_frame("黄", "橙", support_slot_color="紫")],
            },
            source_blocks=("RED", "GREEN", "BLUE", "PURPLE", "ORANGE", "YELLOW"),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is True  # COMPLETED
        assert robot.commands.count("GRIP") == 6
        assert robot.commands.count("RELEASE") == 6

        # 5 条槽固连 + 1 条叠放：叠放不伪装成槽固连、放置清单不重复派生
        assert ctx.workspace.placement_of("红") == "黄"
        assert ctx.workspace.placement_of("绿") == "红"
        assert ctx.workspace.placement_of("蓝") == "绿"
        assert ctx.workspace.placement_of("紫") == "蓝"
        assert ctx.workspace.placement_of("橙") == "紫"
        assert ctx.workspace.placement_of("黄") is None  # 被叠块不算放入托盘
        assert len(ctx.workspace.placed_blocks()) == 5  # 放置清单只含槽固连
        assert sum(1 for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)) == 5

        # 叠放关系：第 6 步报告 source_instance_id → 工作区独立 BlockOnBlockRelation
        report = latest_report(tmp_path)
        assert report["status"] == "completed"
        stack_record = next(record for record in report["tasks"] if record["seq"] == 6)
        assert stack_record["target_kind"] == "block"
        assert stack_record["target_ref"]["kind"] == "block"
        top_id = stack_record["source_instance_id"]
        assert top_id is not None
        assert ctx.workspace.block_on_block_relation(top_id) is not None
        assert ctx.workspace.block_on_block_relation(top_id).established_by == "stacking_action"
        assert ctx.workspace.relation_for_block(top_id) is None  # 不伪装成槽固连

        # 第 6 步播报为叠放分型（#1338 §八.3）
        await ctx.announcer.wait_idle()
        assert any("第6步，把黄方块叠放到橙方块上。" in s for s in ctx.speech.spoken)

        # #1402 整线回归口径：总起句＋6 条步首预告＋完成播报、报告证据（#1400
        # 投影 + 高度证据 ID 非空）、新状态机顺序（源区先于抓取、目标侧单帧；
        # 叠放承载重观测在携带帧内，无额外 tray_locate 支撑帧）
        opening = [s for s in ctx.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 6 步。"]
        # 步首预告逐字锁定（与其余三套同口径）：前 5 条入槽 + 第 6 条叠放分型
        previews = [s for s in ctx.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            f"第{index}步，把{block}方块放到{tray}托盘上。"
            for index, (block, tray) in enumerate(self._FIVE_TRAY_STEPS, start=1)
        ] + ["第6步，把黄方块叠放到橙方块上。"]
        _assert_task_done_announcement(ctx, expected=True)
        _assert_report_evidence_projections(report)
        _assert_height_evidence_ids(tmp_path)
        _assert_state_machine_order(explorer, step_count=6)

    @pytest.mark.asyncio
    async def test_middle_step_unresolved_keeps_others(self, tmp_path):
        """中间步骤解析未决（#1338 §三.2/§5.4）：该步直接 STEP_SKIPPED 不调用
        运动、保留原序号播报，其余完整步骤照常执行 → COMPLETED_WITH_SKIPS。"""
        unresolved = UnresolvedAssemblyStep(
            array_index=2,
            raw={"seq": 3, "block_color": "蓝", "target_kind": "stack", "target_color": "绿"},
            reason="target_kind 非法",
            raw_seq=3,
        )
        tasks = [
            AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
            AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
            AssemblyTask(seq=4, block_color="紫", target_kind="tray", target_color="蓝"),
            AssemblyTask(seq=5, block_color="橙", target_kind="tray", target_color="紫"),
            AssemblyTask(seq=6, block_color="黄", target_kind="tray", target_color="橙"),
        ]
        ctx, vm, robot = make_ctx(
            tmp_path,
            intent="task2",
            assembly_tasks=tasks,
            assembly_unresolved=(unresolved,),
            vm=SixBlockVm(),
        )
        five_valid = (("红", "黄"), ("绿", "红"), ("紫", "蓝"), ("橙", "紫"), ("黄", "橙"))
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame(b, t) for b, t in five_valid],
                # 入槽携带复核（#1338 §6 tray 路径）：每步目标侧照片确认被携带块可见
                "carried_recheck": [carried_tray_frame(b, t) for b, t in five_valid],
            },
            source_blocks=("RED", "GREEN", "BLUE", "PURPLE", "ORANGE", "YELLOW"),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # COMPLETED_WITH_SKIPS
        # 未决步不调用运动；其余 5 步照常执行
        assert robot.commands.count("GRIP") == 5
        await ctx.announcer.wait_idle()
        assert any("第3步任务指令解析未决" in s for s in ctx.speech.spoken)
        report = latest_report(tmp_path)
        assert report["status"] == "completed_with_skips"
        assert report["card_total"] == 6
        assert report["executable_total"] == 5
        assert report["unresolved_total"] == 1
        assert report["unresolved_steps"][0]["raw_seq"] == 3
        assert report["unresolved_steps"][0]["reason"] == "target_kind 非法"
        # 事件与报告按任务卡数组顺序（#1367 评审 P2）：unresolved 就地归位 seq 3，
        # 报告 tasks 不再按「unresolved 先行」错排
        assert [record["seq"] for record in report["tasks"]] == [1, 2, 3, 4, 5, 6]
        assert [record["status"] for record in report["tasks"]] == [
            "completed",
            "completed",
            "unresolved",
            "completed",
            "completed",
            "completed",
        ]
        # 播报顺序还原任务卡原始顺序：seq 3 跳过句在第 2 步预告之后、第 4 步预告
        # 之前（不再整批前置），步首预告按任务序排列
        preview_steps = [int(s[1 : s.index("步")]) for s in ctx.speech.spoken if s.startswith("第") and "放到" in s]
        assert preview_steps == [1, 2, 4, 5, 6]
        skip_index = next(i for i, s in enumerate(ctx.speech.spoken) if "第3步任务指令解析未决" in s)
        step2_index = next(i for i, s in enumerate(ctx.speech.spoken) if s.startswith("第2步，把"))
        step4_index = next(i for i, s in enumerate(ctx.speech.spoken) if s.startswith("第4步，把"))
        assert step2_index < skip_index < step4_index

    @pytest.mark.asyncio
    async def test_dependency_blocked_stack_skipped(self, tmp_path):
        """叠放前置依赖未满足（承载未落槽）：该步跳过（PREREQUISITE_UNAVAILABLE、
        不调用运动），无依赖的其他步骤继续执行（#1338 §七.3）→ COMPLETED_WITH_SKIPS。"""
        tasks = [
            AssemblyTask(seq=1, block_color="蓝", target_kind="block", target_color="红"),  # 依赖红块已落槽（未满足）
            AssemblyTask(seq=2, block_color="红", target_kind="tray", target_color="黄"),  # 无依赖，照常执行
        ]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            frames={
                "placement_check": [recheck_frame("红", "黄")],
                # 入槽携带复核（#1338 §6 tray 路径）：第 2 步目标侧照片确认被携带红块可见
                "carried_recheck": [carried_tray_frame("红", "黄")],
            },
            source_blocks=("RED", "BLUE"),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # COMPLETED_WITH_SKIPS
        # 只有第 2 步执行了抓放（第 1 步依赖阻断，不调用运动）
        assert robot.commands.count("GRIP") == 1
        await ctx.announcer.wait_idle()
        assert any("前置条件未满足" in s for s in ctx.speech.spoken)
        # #1402：非 COMPLETED 收口不发完成播报（task_done 只在三态 completed 时播）
        _assert_task_done_announcement(ctx, expected=False)
        report = latest_report(tmp_path)
        assert report["status"] == "completed_with_skips"
        assert [record["status"] for record in report["tasks"]] == ["skipped", "completed"]
        assert report["tasks"][0]["failure_reason"] == "prerequisite_unavailable"
        # 依赖索引记录到报告（block 步依赖已确认承载实例）
        assert report["tasks"][0]["dependency"]["support"] == "红"
        assert report["tasks"][0]["dependency"]["support_instance_id"] is None
        # #1400 报告投影：显式 prerequisite_unavailable 标记（依赖步骤失败/未满足），
        # 依赖阻断步骤无失败统计（步未进入状态机）
        assert report["tasks"][0]["prerequisite_unavailable"] is True
        assert report["tasks"][0]["step_failure_count"] == 0
        assert report["tasks"][0]["failure_stages"] == []
        assert report["tasks"][0]["recovery"] is None
        assert report["tasks"][0]["evidence_ids"] == []
        # 无依赖执行的步骤照常投影为空统计（成功路径）
        assert report["tasks"][1]["prerequisite_unavailable"] is False
        assert report["tasks"][1]["step_failure_count"] == 0

    @pytest.mark.asyncio
    async def test_report_projects_failure_stats_and_recovery(self, tmp_path):
        """失败统计/阶段/恢复结果报告投影（#1400）：携带复核全程未确认达到本步失败
        次数上限（STEP_MAX_FAILURES，非 wall-clock 超时）→ 恢复链明确掉落；报告
        逐字段投影 step_failure_count/failure_stages/recovery（kind+cause 全透出，
        dropped 时 cause 为 None）/证据 ID（复拍失败与恢复帧证据透传，恒空已被
        评审判定为证据链缺口——见 .scratch/reviews/1400-review.md P2-1）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        explorer = FakeExplorer(
            # 全阶段默认帧（带证据标记）：携带复核无被携带块（UNCONFIRMED×上限）；
            # 恢复帧源区块在原位 = 明确掉落（不释放、实例连续性失效）
            default=lambda: replace(recheck_frame("红", "黄", block_on_slot=False), evidence_ids=("ev-carry",)),
            source_blocks=("RED",),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # FAILED（0 完成）
        report = latest_report(tmp_path)
        assert report["status"] == "failed"
        record = report["tasks"][0]
        assert record["status"] == "skipped"
        assert record["failure_reason"] == "carried_unconfirmed"
        assert record["step_failure_count"] == 3
        assert record["failure_stages"] == ["carry_confirm", "carry_confirm", "carry_confirm"]
        # 恢复结果（kind+cause）随报告投影：dropped 无 cause 细分
        assert record["recovery"] is not None
        assert record["recovery"]["kind"] == "dropped"
        assert record["recovery"]["cause"] is None
        assert record["recovery"]["instance_id"] is not None
        assert record["recovery"]["snapshot_revision"] is not None
        assert record["prerequisite_unavailable"] is False
        # 复拍失败证据（观察帧）与恢复帧证据（同帧工厂 "ev-carry"）保序去重投影
        assert record["evidence_ids"] == ["ev-carry"]

    @pytest.mark.asyncio
    async def test_report_projects_failure_stages_across_phases(self, tmp_path):
        """跨阶段失败累计报告投影（#1400）：复拍未确认（CARRY_CONFIRM）+ 目标侧
        空帧板状态不可信（BOARD_RECHECK 单次安全失败）→ 步失败收口统一进恢复链
        （终审 Spec P2-1：抓取后一切失败收口都先恢复——恢复帧源区红块在原位 =
        明确掉落不释放）；失败计数跨阶段累计、阶段序列保序、恢复为 dropped、
        证据 ID 随记录投影。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        # 备选持块观察位示教（生产配置三候选；make_ctx 只预置主位，用例补齐 ALT 位
        # 使换点后第二次复核真正采帧消费空帧——否则换点不可达按失败次数换点自身收口）
        ctx.robot.waypoints.set(WAYPOINT_CARRY_OBS_ALT1, CARRY_POSE)
        ctx.robot.waypoints.set(WAYPOINT_CARRY_OBS_ALT2, CARRY_POSE)
        explorer = FakeExplorer(
            frames={
                "carried_recheck": [
                    # 携带未确认（带证据标记）：复拍失败证据随记录透传
                    replace(recheck_frame("红", "黄", block_on_slot=False), evidence_ids=("ev-unconfirmed",)),
                    # 空帧（带证据标记）：无拟合 = 板状态不可信（三态闸判 INCONSISTENT）
                    replace(make_snapshot(), evidence_ids=("ev-board-inconsistent",)),
                ],
            },
            source_blocks=("RED",),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # FAILED（0 完成）
        await ctx.announcer.wait_idle()
        report = latest_report(tmp_path)
        record = report["tasks"][0]
        assert record["status"] == "skipped"
        assert record["failure_reason"] == "tray_pose_uncertain"
        assert record["step_failure_count"] == 2
        assert record["failure_stages"] == ["carry_confirm", "board_recheck"]
        # 恢复链收口（终审 Spec P2-1）：恢复帧源区红块在原位 → 明确掉落不释放
        assert record["recovery"] is not None
        assert record["recovery"]["kind"] == "dropped"
        assert record["recovery"]["cause"] is None
        assert record["prerequisite_unavailable"] is False
        # 两阶段失败证据 ID 保序去重投影（CARRY_CONFIRM 的 ev-unconfirmed +
        # BOARD_RECHECK 的 ev-board-inconsistent）
        assert record["evidence_ids"] == ["ev-unconfirmed", "ev-board-inconsistent"]

    @pytest.mark.asyncio
    async def test_report_projects_completed_step_with_failures(self, tmp_path):
        """已完成步骤带失败计数的报告投影（#1400）：复拍一次未确认后换点确认 →
        步完成，报告如实投影 count=1/failure_stages（成功路径不吞失败事实）；
        recovery 为 None（未进入恢复链）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        ctx.robot.waypoints.set(WAYPOINT_CARRY_OBS_ALT1, CARRY_POSE)
        ctx.robot.waypoints.set(WAYPOINT_CARRY_OBS_ALT2, CARRY_POSE)
        explorer = FakeExplorer(
            frames={
                "carried_recheck": [
                    replace(recheck_frame("红", "黄", block_on_slot=False), evidence_ids=("ev-unconfirmed",)),
                    carried_tray_frame("红", "黄"),  # 换点后确认 → 完成
                ],
            },
            source_blocks=("RED",),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is True  # COMPLETED
        report = latest_report(tmp_path)
        assert report["status"] == "completed"
        record = report["tasks"][0]
        assert record["status"] == "completed"
        assert record["step_failure_count"] == 1
        assert record["failure_stages"] == ["carry_confirm"]
        assert record["recovery"] is None
        assert record["prerequisite_unavailable"] is False
        assert record["evidence_ids"] == ["ev-unconfirmed"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("kind", "recovery_frames", "recovery_config"),
        [
            # 原位放回：恢复帧原位无实体（块被携带）→ returned_to_origin
            ("returned_to_origin", [make_snapshot()], None),
            # 安全释放：原位被 BLUE 占用 + 预配置安全释放位 → recovery_released
            (
                "recovery_released",
                [make_snapshot(tray_slots=[slot_obs("BLUE", (0.10, -0.20))] + list(six_direct_slots()))],
                [[0.30, -0.30]],
            ),
        ],
    )
    async def test_report_projects_recovery_kind_and_cause(self, tmp_path, kind, recovery_frames, recovery_config):
        """恢复结果种类报告投影（#1400 P2 修复）：returned_to_origin 与
        recovery_released 两种恢复结果（kind+cause 全透出；两 kind 均为成功恢复，
        cause 为 None）经报告逐字段投影；恢复状态只记录不建立放置关系。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks)
        if recovery_config is not None:
            ctx.config.recovery_safe_release_xy_m = recovery_config
        explorer = FakeExplorer(
            frames={
                # 源区定位帧（source_blocks 关闭自动追加：恢复帧静态回放同色会误判掉落）
                "block_locate": [source_block_frame("RED")],
                "carried_recheck": [
                    replace(recheck_frame("红", "黄", block_on_slot=False), evidence_ids=("ev-unconfirmed",))
                    for _ in range(3)
                ],
                "recovery_check": recovery_frames,
            },
            source_blocks=(),
        )
        runner = make_assembly_runner(ctx, explorer=explorer)
        assert await runner.start() is False  # FAILED（0 完成 1 跳过）
        report = latest_report(tmp_path)
        record = report["tasks"][0]
        assert record["status"] == "skipped"
        assert record["failure_reason"] == "carried_unconfirmed"
        assert record["step_failure_count"] == 3
        assert record["recovery"] is not None
        assert record["recovery"]["kind"] == kind
        assert record["recovery"]["cause"] is None  # 成功恢复无 cause 细分
        assert record["recovery"]["instance_id"] is not None
        assert record["recovery"]["snapshot_revision"] is not None


# ─── 同色消歧（基坐标） ───


class TestDisambiguation:
    @pytest.mark.asyncio
    async def test_excludes_placed_position(self, tmp_path):
        """已放置位置附近的同色物体被排除（基坐标系比较）。"""

        class TwoRedVm(MockVm):
            def find(self, color_en, capture_pose):
                return [
                    VisionObject(x=capture_pose.x + 0.050, y=capture_pose.y + 0.050),  # 真红托盘（远处 → 绝对 0.35m）
                    VisionObject(
                        x=capture_pose.x + 0.0106, y=capture_pose.y + 0.0301
                    ),  # 已放置红块（→ 0.3106m，近 placed）
                ]

        ctx, vm, robot = make_ctx(tmp_path, vm=TwoRedVm())
        pose = RobotPose(x=0.3, y=-0.2, z=0.15)

        placed_tray = TrayObject(x=0.31, y=-0.17, color="yellow", capture_pose=pose)
        # 已放置排除集（issue #1333 固连派生）：基线槽坐标 = 放置时观测位置
        slot_key = constellation_key("tray", placed_tray.color)
        submission, profile = tray_baseline_submission({slot_key: ctx.vision.base_position(placed_tray)})
        ctx.workspace.record_tray_baseline(submission, profile=profile)
        ctx.workspace.publish_exploration(block_instance_snapshot({"B_RED_1": "RED"}))
        ctx.workspace.record_block_on_slot(instance_id="B_RED_1", slot_id=slot_key, reason="placement_action")

        result = await ctx.vision.find_tray_detailed(
            "红", pose, waypoint=WAYPOINT_TARGET_OBS, exclude_near=list(ctx.workspace.placed_exclusions())
        )
        found = result.selected
        assert found is not None
        assert found.x == pytest.approx(0.35)  # 选中的是远处的真托盘（绝对坐标米）


# ─── Orchestrator ───


class TestOrchestrator:
    @pytest.mark.asyncio
    async def test_unknown_intent(self, tmp_path):
        ctx, vm, robot = make_ctx(tmp_path, intent="unknown")
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("今天天气不错")
            assert any("not_clear.wav" in f for f in ctx.speech.files)
            assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_stop_cancels_running_task(self, tmp_path, wait_until):
        """执行中喊停止 → 任务取消 + 机器人复位 + 回 IDLE。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            assert orch.state == AgentState.EXECUTING_TASK2
            # 等任务开跑：首个运动命令落 mock 记录 = 任务正卡在 move_delay 慢速运动里
            await wait_until(lambda: len(robot.commands) >= 1)

            await orch.handle_stop()
            assert orch.state == AgentState.IDLE
            assert any("stopped.wav" in f for f in ctx.speech.files)

    @pytest.mark.asyncio
    async def test_stop_recovery_keeps_task_start_revision(self, tmp_path, wait_until):
        ctx, _vm, robot = make_ctx(tmp_path, intent="task1", move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("启动场景识别")
            # 等任务开跑（首个运动命令落记录），改动配置时任务仍在执行中
            await wait_until(lambda: len(robot.commands) >= 1)

            current = ctx.motion.load_configuration()
            assignments = dict(current.assignments)
            assignments[MotionActionId.RECOVERY_AGENT_HOME.value] = "MEDIUM"
            ctx.motion.save_configuration(assignments, expected_revision=current.revision)

            await orch.handle_stop()

            assert robot.movej_speeds[-1] == "SLOW"

    @pytest.mark.asyncio
    async def test_stop_intent_during_execution(self, tmp_path, wait_until):
        """执行中 ASR"停止"走 fuzzy 快速匹配触发停止。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            # 等任务开跑：首个运动命令落记录 = 任务正卡在慢速运动里
            await wait_until(lambda: len(robot.commands) >= 1)

            await ctx.speech.emit_asr("停止")
            assert orch.state == AgentState.IDLE

    @pytest.mark.asyncio
    async def test_asr_ignored_when_idle(self, tmp_path):
        """未唤醒时的 ASR 被忽略。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_asr("启动场景识别")
            assert orch.state == AgentState.IDLE
            assert orch.current_task is None

    @pytest.mark.asyncio
    async def test_asr_failed_logs_error_and_returns_to_idle(self, tmp_path):
        """ASR 引擎失败事件（issue #1058）：error 级日志留痕 + 从 WAITING 复位回 IDLE，不播「没听清」。

        与正常空识别（asr.final 空串 → not_clear.wav）区分：失败不触发空意图 LLM 调用与误导播报。
        """

        class _FakeLogger:
            def __init__(self):
                self.entries = []

            def log(self, module, action, data, level="info"):
                self.entries.append({"module": module, "action": action, "data": data, "level": level})

        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        fake_logger = _FakeLogger()
        ctx.logger = fake_logger
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            assert orch.state == AgentState.WAITING

            await ctx.speech.emit_asr_failed(
                {"error_code": "ASR_ENGINE_UNAVAILABLE", "message": "Qwen3ASR engine not loaded", "retryable": True}
            )

            assert orch.state == AgentState.IDLE
            # 失败不触发「没听清」空意图播报（区别于正常空识别）
            assert not any("not_clear.wav" in f for f in ctx.speech.files)
            assert any(e["action"] == "asr_failed" and e["level"] == "error" for e in fake_logger.entries)

    @pytest.mark.asyncio
    async def test_wakeup_after_all_done_starts_new_round(self, tmp_path):
        """ALL_DONE 后唤醒 = 开新一轮：完成标记与放置状态复位，转 WAITING。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")
        orch = AgentOrchestrator(ctx)
        orch.state = AgentState.ALL_DONE
        orch.mark_task_done("task1")
        orch.mark_task_done("task2")
        ctx.workspace.record_block_on_slot(instance_id="MV-fake-RED0001", slot_id="T_YELLOW", reason="placement_action")

        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()

            assert orch.state == AgentState.WAITING
            assert not orch.completed_tasks
            assert {c for c in ("红", "橙", "黄", "绿", "蓝", "紫") if ctx.workspace.is_tray_occupied(c)} == set()

    @pytest.mark.asyncio
    async def test_reset_intent_full_flow(self, tmp_path):
        """WAITING 下语音"复位"：机器人复位 + 状态复位 + 播报 + 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="reset")
        orch = AgentOrchestrator(ctx)
        orch.mark_task_done("task1")
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("复位")

            assert "MOVEJ" in robot.commands
            assert not orch.completed_tasks
            assert orch.state == AgentState.IDLE
            assert any("已复位" in s for s in ctx.speech.spoken)

    @pytest.mark.asyncio
    async def test_reset_during_execution(self, tmp_path, wait_until):
        """执行中喊"重置"（fuzzy）：取消任务 + 复位回 IDLE。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            # 等任务开跑：首个运动命令落记录 = 任务正卡在慢速运动里
            await wait_until(lambda: len(robot.commands) >= 1)

            await ctx.speech.emit_asr("重置")
            assert orch.state == AgentState.IDLE
            # 复位路径打断播报（issue #340）：清未播队列 + 掐在途
            assert ctx.speech.cancel_count >= 1

    @pytest.mark.asyncio
    async def test_text_reset_during_execution(self, tmp_path, wait_until):
        """执行中文字"重置"（issue #1019）：与语音复位同一收尾序列（取消任务 +
        打断播报 + 机器人复位 + 一轮状态清空），差异仅不播报（现行为锁定）。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        orch = AgentOrchestrator(ctx)
        orch.mark_task_done("task1")
        ctx.workspace.record_block_on_slot(instance_id="MV-fake-RED0001", slot_id="T_YELLOW", reason="placement_action")
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            await wait_until(lambda: len(robot.commands) >= 1)

            await orch.handle_text_command("重置")
            assert orch.state == AgentState.IDLE
            assert not orch.completed_tasks  # 一轮完成标记清空
            assert not ctx.workspace.is_tray_occupied("黄")  # 放置状态清空
            assert ctx.speech.cancel_count >= 1  # 打断播报与语音复位同语义
            assert not any("已复位" in s for s in ctx.speech.spoken)  # 文字复位不播报

    @pytest.mark.asyncio
    async def test_task_exception_speaks_error_and_recovers(self, tmp_path):
        """任务异常路径（issue #206）：出错语音反馈 + 机器人复位 + 回 IDLE。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")

        class BoomAI(MockAI):
            async def analyze_scene(self, image_path):
                raise TimeoutError("AI 调用超时")

        ctx.ai = BoomAI()
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("启动场景识别")
            await orch.current_task

            assert any("任务执行出错" in s for s in ctx.speech.spoken)
            assert "MOVEJ" in robot.commands
            assert orch.state == AgentState.IDLE
            assert orch.current_task is None

    @pytest.mark.asyncio
    async def test_task_exception_speak_failure_does_not_block_recovery(self, tmp_path):
        """出错播报本身失败不得阻塞复位（issue #206）。"""
        ctx, vm, robot = make_ctx(tmp_path, intent="task1")

        class BoomAI(MockAI):
            async def analyze_scene(self, image_path):
                raise TimeoutError("AI 调用超时")

        class MuteSpeech(FakeSpeechClient):
            async def speak(self, text):
                raise ConnectionError("语音服务离线")

        ctx.ai = BoomAI()
        ctx.announcer = Announcer(MuteSpeech())  # 播报唯一入口（issue #340）：替换须作用于 announcer 的客户端
        orch = AgentOrchestrator(ctx)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("启动场景识别")
            await orch.current_task

            assert "MOVEJ" in robot.commands
            assert orch.state == AgentState.IDLE
            assert orch.current_task is None


class TestFuzzyStopPriority:
    """停止关键词优先（review #8）："停止装配"不能被"装配"截胡。"""

    def test_stop_with_object(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("停止装配") == "stop"
        assert fuzzy_match("停止抓取") == "stop"
        assert fuzzy_match("取消任务") == "stop"
        assert fuzzy_match("别动了") == "stop"

    def test_task_keywords_still_work(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("开始装配") == "task2"
        assert fuzzy_match("场景识别") == "task1"

    def test_reset_keywords(self):
        from embodied_agent.agent.intent import fuzzy_match

        assert fuzzy_match("复位") == "reset"
        assert fuzzy_match("重置一下") == "reset"
        assert fuzzy_match("重新开始") == "reset"  # 含"开始"但必须先命中 reset
        assert fuzzy_match("再来一轮") == "reset"


# ─── 高度来源命令（issue #1363） ───


class _CountingAI(MockAI):
    """记录 recognize_intent 调用次数：验证本地高度命令不落大模型。"""

    def __init__(self):
        super().__init__(intent="unknown")
        self.recognize_calls = 0

    async def recognize_intent(self, text):
        self.recognize_calls += 1
        return await super().recognize_intent(text)


class TestHeightSourceCommand:
    """本地高度来源命令：唤醒→命令→反馈完整链路、stop/reset 优先级、执行中 pending、未识别反馈。

    高度服务用真实 BlockHeightService + ManualHeightProfileStore（tmp_path），
    orchestrator 经构造参数注入（B6 组合根接线前的测试侧接线）；fake 只伪造 I/O。
    """

    @staticmethod
    def _make_height_service(tmp_path) -> BlockHeightService:
        store = ManualHeightProfileStore(tmp_path / "height" / "manual_block_heights.json")
        return BlockHeightService(store)

    @pytest.mark.asyncio
    async def test_wakeup_command_feedback_full_chain(self, tmp_path):
        """唤醒 →「使用人工高度」→ 立即生效 + 成功反馈；本地命令不调大模型、不启动任务。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        ctx.ai = _CountingAI()
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            assert orch.state == AgentState.WAITING

            await ctx.speech.emit_asr("使用人工高度")
            await ctx.announcer.wait_idle()

            assert orch.state == AgentState.WAITING
            assert service.snapshot("s1").mode == HeightSourceMode.MANUAL
            assert "已切换为人工高度。" in ctx.speech.spoken
            assert ctx.ai.recognize_calls == 0  # 本地命令不走大模型
            assert orch.current_task is None

    @pytest.mark.asyncio
    async def test_switch_to_multiview_feedback(self, tmp_path):
        """切回视觉测量：反馈文案为「已切换为视觉测量高度。」。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        service = self._make_height_service(tmp_path)
        service.request_mode(HeightSourceMode.MANUAL, request_text="使用人工高度")
        service.start_session("s1")
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("切换到视觉测量")
            await ctx.announcer.wait_idle()

            assert service.snapshot("s1").mode == HeightSourceMode.MULTIVIEW
            assert "已切换为视觉测量高度。" in ctx.speech.spoken

    @pytest.mark.asyncio
    async def test_text_command_uses_same_handler(self, tmp_path):
        """文字入口与语音共用处理函数：handle_text_command 同样立即生效并播报。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        ctx.ai = _CountingAI()
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            assert orch.state == AgentState.IDLE  # 文字入口 IDLE 也接受：先切 WAITING 再走同一流程
            await orch.handle_text_command("使用人工高度")
            await ctx.announcer.wait_idle()

            assert orch.state == AgentState.WAITING
            assert service.snapshot("s1").mode == HeightSourceMode.MANUAL
            assert "已切换为人工高度。" in ctx.speech.spoken
            assert ctx.ai.recognize_calls == 0

    @pytest.mark.asyncio
    async def test_executing_registers_pending_deferred(self, tmp_path):
        """执行中（步骤进行中）请求：只登记 pending、当前模式不变、播报延迟生效反馈。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        service.begin_step(session_id="s1", step=1)
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            orch.state = AgentState.EXECUTING_TASK2
            await ctx.speech.emit_asr("使用人工高度")
            await ctx.announcer.wait_idle()

            snap = service.snapshot("s1")
            assert snap.mode == HeightSourceMode.MULTIVIEW  # 当前步骤仍用旧模式
            assert snap.pending_mode == HeightSourceMode.MANUAL  # 下一步生效
            assert "当前步骤正在执行，切换将在下一步前生效" in ctx.speech.spoken

    @pytest.mark.asyncio
    async def test_text_command_executing_registers_pending(self, tmp_path):
        """文字入口在执行中同样登记 pending（两入口共用同一处理函数）。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        service.begin_step(session_id="s1", step=1)
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            orch.state = AgentState.EXECUTING_TASK2
            await orch.handle_text_command("切换到人工测量")
            await ctx.announcer.wait_idle()

            snap = service.snapshot("s1")
            assert snap.mode == HeightSourceMode.MULTIVIEW
            assert snap.pending_mode == HeightSourceMode.MANUAL

    @pytest.mark.asyncio
    async def test_executing_other_commands_still_ignored(self, tmp_path):
        """执行中非 stop/reset/高度命令仍忽略（不播报、不落大模型）。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        ctx.ai = _CountingAI()
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        service.begin_step(session_id="s1", step=1)
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            orch.state = AgentState.EXECUTING_TASK2
            await ctx.speech.emit_asr("今天天气不错")
            await ctx.announcer.wait_idle()

            snap = service.snapshot("s1")
            assert snap.mode == HeightSourceMode.MULTIVIEW
            assert snap.pending_mode is None
            assert not ctx.speech.spoken  # 普通指令执行中静默忽略
            assert ctx.ai.recognize_calls == 0

    @pytest.mark.asyncio
    async def test_executing_near_synonym_announces_unrecognized(self, tmp_path):
        """执行中近义高度命令（含高度词但未命中明确短语）：播报未识别、不登记 pending、不落大模型。

        评审 P3-①：执行态疑似高度命令不得静默忽略（#1340 §五.7 来源不明播「未识别…」）。
        """
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        ctx.ai = _CountingAI()
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        service.begin_step(session_id="s1", step=1)
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            orch.state = AgentState.EXECUTING_TASK2
            await ctx.speech.emit_asr("改用人工高度")
            await ctx.announcer.wait_idle()

            snap = service.snapshot("s1")
            assert snap.mode == HeightSourceMode.MULTIVIEW
            assert snap.pending_mode is None  # 未登记 pending
            assert "未识别高度来源，当前设置保持不变" in ctx.speech.spoken
            assert ctx.ai.recognize_calls == 0  # 不落大模型

    @pytest.mark.asyncio
    async def test_step_gap_switch_announces_next_step(self, tmp_path):
        """任务执行中、步骤间隙（active_step=None）切换成功：播成功反馈并追加「下一步生效」。

        现有 pending 用例均先 begin_step，本用例专门覆盖执行态无活动步骤的间隙场景
        （评审 P2，#1340 §五.6「两步之间切换时追加『下一步生效』」）。
        """
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        ctx.ai = _CountingAI()
        service = self._make_height_service(tmp_path)
        service.start_session("s1")  # 会话已开但未 begin_step → active_step=None
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            orch.state = AgentState.EXECUTING_TASK2
            await ctx.speech.emit_asr("使用人工高度")
            await ctx.announcer.wait_idle()

            assert service.snapshot("s1").mode == HeightSourceMode.MANUAL  # 间隙立即生效
            assert "已切换为人工高度。下一步抓取/放置时生效。" in ctx.speech.spoken
            assert ctx.ai.recognize_calls == 0

    @pytest.mark.asyncio
    async def test_reaffirm_current_mode_reports_already(self, tmp_path):
        """重申当前模式（模式未变化）：如实播报「当前已是…」，不虚报「已切换」（评审 P3-⑤）。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("使用人工高度")
            await ctx.announcer.wait_idle()
            assert "已切换为人工高度。" in ctx.speech.spoken

            await ctx.speech.emit_asr("使用人工高度")  # 重申当前模式
            await ctx.announcer.wait_idle()

            assert service.snapshot("s1").mode == HeightSourceMode.MANUAL
            assert ctx.speech.spoken[-1] == "当前已是人工高度，设置保持不变"
            assert not any("已切换" in s for s in ctx.speech.spoken[1:])  # 重申后不再称「已切换」

    @pytest.mark.asyncio
    async def test_waiting_stop_combo_not_intercepted(self, tmp_path):
        """WAITING 态「取消 + 高度词」组合：stop 优先级最高，不被高度命令闸门截胡（评审 P3-②）。

        不播「未识别高度来源」、高度模式不变、不登记 pending、不落大模型，走停止流程。
        """
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        ctx.ai = _CountingAI()
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            assert orch.state == AgentState.WAITING
            await ctx.speech.emit_asr("取消使用人工高度")
            await ctx.announcer.wait_idle()

            assert orch.state == AgentState.IDLE  # 走停止流程
            assert service.snapshot("s1").mode == HeightSourceMode.MULTIVIEW
            assert service.snapshot("s1").pending_mode is None
            assert "未识别高度来源，当前设置保持不变" not in ctx.speech.spoken
            assert ctx.ai.recognize_calls == 0

    @pytest.mark.asyncio
    async def test_stop_priority_not_intercepted(self, tmp_path, wait_until):
        """stop/reset 优先级不被高度命令截胡：「停止使用人工高度」触发停止而非切换。"""
        tasks = [AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄")]
        ctx, _vm, robot = make_ctx(tmp_path, intent="task2", assembly_tasks=tasks, move_delay=0.3)
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("开始装配")
            assert orch.state == AgentState.EXECUTING_TASK2
            await wait_until(lambda: len(robot.commands) >= 1)

            await ctx.speech.emit_asr("停止使用人工高度")
            assert orch.state == AgentState.IDLE
            # 高度模式未被切换
            assert service.snapshot("s1").mode == HeightSourceMode.MULTIVIEW
            assert service.snapshot("s1").pending_mode is None

    @pytest.mark.asyncio
    async def test_unrecognized_keeps_old_mode(self, tmp_path):
        """WAITING 下未命中明确短语的高度命令：播报未识别反馈、模式不变、不落大模型。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        ctx.ai = _CountingAI()
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("改用人工高度")
            await ctx.announcer.wait_idle()

            assert orch.state == AgentState.WAITING
            assert service.snapshot("s1").mode == HeightSourceMode.MULTIVIEW
            assert "未识别高度来源，当前设置保持不变" in ctx.speech.spoken
            assert ctx.ai.recognize_calls == 0  # 不落大模型自由解释

    @pytest.mark.asyncio
    async def test_no_service_skips_height_handling(self, tmp_path):
        """未接线 BlockHeightService（B6 组合根前默认）：高度命令走原链路不拦截（落大模型）。"""
        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        orch = AgentOrchestrator(ctx)  # 不传 height_service
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("使用人工高度")
            await ctx.announcer.wait_idle()

            assert orch.state == AgentState.IDLE  # 空意图 → not_clear 回 IDLE
            assert not any("已切换" in s for s in ctx.speech.spoken)
            assert any("not_clear.wav" in f for f in ctx.speech.files)

    @pytest.mark.asyncio
    async def test_height_change_record_logged(self, tmp_path):
        """每次变更产生 HeightSourceChange 记录并经日志通道留档（复用 #1359 models）。"""

        class _FakeLogger:
            def __init__(self):
                self.entries = []

            def log(self, module, action, data, level="info"):
                self.entries.append({"module": module, "action": action, "data": data, "level": level})

        ctx, _vm, _robot = make_ctx(tmp_path, intent="unknown")
        fake_logger = _FakeLogger()
        ctx.logger = fake_logger
        service = self._make_height_service(tmp_path)
        service.start_session("s1")
        orch = AgentOrchestrator(ctx, height_service=service)
        async with drive_orchestrator(orch):
            await ctx.speech.emit_wakeup()
            await ctx.speech.emit_asr("使用人工高度")
            await ctx.announcer.wait_idle()

        entry = next(e for e in fake_logger.entries if e["action"] == "height_mode_change")
        assert "session=s1" in entry["data"]  # 评审 P3-④：#1340 §五.8 每次变更记录 session_id
        assert "旧=multiview" in entry["data"]
        assert "新=manual" in entry["data"]
        assert "applied=True" in entry["data"]
