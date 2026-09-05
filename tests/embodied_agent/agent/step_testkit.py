# SPDX-License-Identifier: Apache-2.0
"""agent step 级共享测试工具（issue #429 装配接线锁配套）。

窄依赖真对象装配单点：生产深模块（AssemblyStepExecutor / BoardPoseFollower）
直接用真实构造签名组装；记录型替身只伪造 I/O，不重写业务算法；StepEnv 只承载
测试数据与装配，不复刻 AgentContext。

注意：本模块命名为 step_testkit 而非 conftest，避免被根目录 tests/conftest.py
遮蔽（pytest 会把 tests/ 与 tests/agent/ 同时插进 sys.path）。

数据符号（点位名/位姿/fake 子点位）见 testkit_data（issue #575 首批），
本模块只做替身与装配，不各自手写默认数据。

issue #682 起，会话级 fake 家族一并收敛至此（行为分叉保留、类名加域前缀）：
- 补偿会话四件套 FakeCompensation*（自 test_compensation_session.py 迁入，
  场景常量 CAPTURE/TRAY_XY 等随迁）；
- 放置校正会话四件套 FakePlacement*（自 test_placement_session.py 迁入，
  场景位姿用 PLACEMENT_ 前缀——与 testkit_data 的 SOURCE_POSE/TARGET_POSE 值不同）；
- FakeRobotService（自 test_motion_flows.py 迁入；其 FakeLogger 与既有
  LogRecorder 同签名同留痕形状，统一复用 LogRecorder）。

#697 期 2 起，orchestrator 级共享件自 test_agent_flow 迁入：
- MockAI（AI 客户端 fake，意图/场景/装配解析预设返回）；
- drive_orchestrator（run() 后台任务 + FakeSpeechClient.emit_* 事件链驱动）。

#1333 W3b-B2 起，观察域替身与工厂收敛至此：
- FakeExplorer（ObservationExplorer I/O 替身：bootstrap_tray / survey /
  observe_at_current / capture_at_current 脚本回放；observe_at_current 返回
  发布态快照，分类/关联复用生产实现，绑定 workspace 后以真实基线/关系口径发布）；
- make_sites_store（观察点配置默认文档仓库）；
- 托盘几何/快照工厂自 observation/assessment_testkit 复用导出（单一事实源）。
"""

from __future__ import annotations

import asyncio
import math
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

# speech 目录入 sys.path（speech_testkit 符号；issue #682 语音替身收敛处）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
# 本目录入 sys.path（孤立被 import 时自足，camera_model_testkit 同款先例，issue #695）
sys.path.insert(0, str(Path(__file__).resolve().parent))
# observation 子目录入 sys.path（assessment_testkit 托盘几何/快照工厂单一事实源）
sys.path.insert(0, str(Path(__file__).resolve().parent / "observation"))

# 托盘几何/快照/槽观测工厂复用导出（assessment_testkit 单一事实源，#1333 W3b-B2）
from assessment_testkit import (  # noqa: E402
    TRAY_COLOR_PRIORS,
    make_snapshot,
    six_direct_slots,
    slot_obs,
    slot_priors,
)
from speech_testkit import FakeSpeechClient  # noqa: E402
from testkit_data import (  # noqa: E402
    AWAY_POSE,
    FRAME_ANGLE_DEG,
    HOME,
    WAYPOINT_CARRY_OBS,
    WAYPOINT_SOURCE_OBS,
    fake_waypoint_world,
    goto,
    grid_baseline_profile,
    tray_baseline_snapshot,
    tray_baseline_submission,
)

from embodied_agent.agent.context import CancellationGuard
from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
from embodied_agent.agent.height.profile import ManualHeightProfileStore
from embodied_agent.agent.height.service import BlockHeightService
from embodied_agent.agent.observation.assessment import (
    SceneAssessmentContext,
    classify_scene_candidates,
    finalize_scene_classification,
)
from embodied_agent.agent.observation.association import associate_block_candidates
from embodied_agent.agent.observation.explorer import ObservationExplorer
from embodied_agent.agent.observation.models import (
    ExplorationSnapshot,
    RegionStatus,
    SceneClassification,
    SemanticRegionBinding,
    TrackState,
    TrayBaselineSubmission,
)
from embodied_agent.agent.observation.sites import (  # noqa: E402
    SOURCE_MAIN_SITE_ID,
    TARGET_MAIN_SITE_ID,
    ObservationSiteStore,
)
from embodied_agent.agent.tasks.assembly.step import AssemblyStepExecutor
from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
from embodied_agent.agent.tray_profile.models import TrayConstellationProfile
from embodied_agent.agent.workspace import AssemblyWorkspace
from embodied_agent.ai.models import AssemblyResult, IntentResult, SceneResult
from embodied_agent.calibration.board.pose import SlotObservation
from embodied_agent.robot.placement.composition import PlacementCorrectionStack, compose_place_pose
from embodied_agent.speech.client.announcer import Announcer
from embodied_agent.vision.models import (
    BlockMeasurement,
    BlockObject,
    HeightQuality,
    ObservationSnapshot,
    TrayObject,
)
from embodied_agent.vision.multiview import TaskMotionMultiviewAdapter
from embodied_agent.vision.service import (
    PlacementMeasurement,
    assemble_pick_target,
    assemble_place_in_slot_target,
    assemble_place_on_block_target,
    assemble_recovery_target,
    select_candidates,
)
from robot_protocol.colors import to_en, to_zh
from robot_protocol.compensation_math import apply_world_compensation
from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion


class MockAI:
    """AI 客户端 fake（合法 I/O 边界替身）：意图/场景/装配解析全部走预设返回。

    自 test_agent_flow 迁入（#697 期 2：联动 L2 跨目录复用，收敛 testkit 不复制）。
    ``assembly_unresolved`` 注入解析层未决步骤（#1338 W1/W3：中间步骤 unresolved
    场景，计数与结果结构同生产口径）。
    """

    model_name = "mock-model"

    def __init__(self, intent="task1", assembly_tasks=None, assembly_unresolved=()):
        self._intent = intent
        self._assembly_tasks = assembly_tasks or []
        self._assembly_unresolved = tuple(assembly_unresolved)

    async def recognize_intent(self, text):
        return IntentResult(intent=self._intent, confidence=0.9, raw_text=text)

    async def analyze_scene(self, image_path):
        return SceneResult(description="桌面上有一个红色苹果", objects=["苹果"], success=True, raw="raw-scene")

    async def parse_assembly(self, image_path):
        if not self._assembly_tasks:
            return AssemblyResult(success=False, error="mock 无指令", raw="raw-empty")
        return AssemblyResult(
            tasks=self._assembly_tasks,
            unresolved_steps=self._assembly_unresolved,
            card_total=len(self._assembly_tasks) + len(self._assembly_unresolved),
            executable_total=len(self._assembly_tasks),
            unresolved_total=len(self._assembly_unresolved),
            success=True,
            raw="raw-assembly",
        )


@asynccontextmanager
async def drive_orchestrator(orchestrator):
    """驱动主控走真实事件链：起 run() 后台任务完成回调注册后，经 FakeSpeechClient.emit_* 触发。

    自 test_agent_flow 迁入（#697 期 2：联动 L2 跨目录复用）。
    """
    run_task = asyncio.create_task(orchestrator.run())
    await asyncio.sleep(0)  # 让 run() 先完成语音回调注册（注册后才会挂起常驻）
    try:
        yield
    finally:
        run_task.cancel()
        with suppress(asyncio.CancelledError):
            await run_task


class RecordingRobot:
    """记录运动序列的机械臂 mock：goto 跟踪位姿，pick/place 只留痕（不改位姿）。

    抓放后真实臂停在目标上方 hover（≠ 观察位），mock 保持 goto 位姿同样 ≠ 另一观察位，
    跳过判定结论一致。pick_at/place_at 的目标留痕（picks/places，板跟随裁决
    路径断言放置坐标用）。
    """

    def __init__(self, pose: RobotPose = AWAY_POSE, waypoints: dict | None = None):
        self._pose = pose
        self._waypoints = waypoints if waypoints is not None else fake_waypoint_world()
        self.calls: list[str] = []
        self.picks: list = []
        self.places: list = []

    def waypoint_pose(self, name):
        return self._waypoints.get(name)

    async def get_pose(self):
        return self._pose

    async def goto_waypoint(self, name, speed_gear=None):
        self.calls.append(goto(name))  # 记录侧复用 testkit_data.goto 单一拼接实现
        pose = self._waypoints.get(name)
        if pose is None:
            raise KeyError(name)
        self._pose = pose
        return True

    async def go_home(self, speed_gear=None):
        self.calls.append("go_home")
        return True

    async def light(self, enabled):
        pass

    async def pick_at(self, target, speeds=None):
        self.calls.append("pick")
        self.picks.append(target)
        return True

    async def place_at(self, target, speeds=None, *, tray_key=None):
        self.calls.append("place")
        self.places.append(target)
        return True


class FakeCompensation:
    """补偿服务 fake：记录跟随与锚点调用（只伪造 I/O，不重写业务算法）。

    任务二工作区 aggregate(issue #311)的协作接缝:commit_board_follow 的
    持久化调用与 align_at_game_start 的锚点读取都经此 fake 留痕。
    """

    def __init__(self, anchor=None):
        self._anchor = anchor
        self.follows: list = []
        self.anchor_calls: list = []

    @property
    def board_anchor(self):
        return self._anchor

    async def set_board_anchor(self, anchor, *, reason):
        self._anchor = anchor
        self.anchor_calls.append(reason)

    async def apply_board_follow(self, transform, observed_anchor):
        self.follows.append(transform)
        self._anchor = observed_anchor


class FailingCompensation:
    """补偿持久化 failure injection：写盘永远失败（磁盘满/文件占用等价物）。

    自 test_workspace.py / test_transition_commit.py 的逐字重复处收敛
    （#1331 整线评审 Standards-P2-2，tests/AGENTS.md 纪律 4 同目录不复制）。
    """

    def __init__(self):
        self.attempts = 0

    async def apply_board_follow(self, transform, observed_anchor):
        self.attempts += 1
        raise RuntimeError("disk full")


class RecordingCompensation:
    """补偿持久化 fake：记录板跟随，可在持久化瞬间经 probe 回调抓取工作区状态。

    probe(workspace) 在 apply_board_follow（即持久化提交点）发生的瞬间同步调用，
    供测试断言提交顺序（写盘时刻内存先验/固连关系必须还是旧值——「板先、块后」
    与「先写盘后发布」两类顺序断言共用本 fake）；workspace 由测试装配后绑定。
    自 test_workspace.py / test_transition_commit.py 的近重复处收敛
    （#1331 整线评审 Standards-P2-2）。
    """

    def __init__(self, probe: Callable[[object], object] | None = None):
        self.follows: list = []
        self.workspace: AssemblyWorkspace | None = None
        self._probe = probe
        self.probe_results: list = []

    async def apply_board_follow(self, transform, observed_anchor):
        if self._probe is not None and self.workspace is not None:
            self.probe_results.append(self._probe(self.workspace))
        self.follows.append(transform)


class LogRecorder:
    """日志留痕替身：log 可绑定注入（窄签名 module/action/data 三参，不带 level；非 LoggerProtocol 全量），logs 供断言。"""

    def __init__(self):
        self.logs: list[tuple[str, str, str]] = []

    def log(self, module: str, action: str, data: str) -> None:
        self.logs.append((module, action, data))

    def skip_logs(self) -> list[str]:
        return [message for module, action, message in self.logs if action == "obs_skip"]


class StepEnv:
    """step 级测试装配束：真实 workspace/announcer/sites + 注入的记录型 robot/vision/explorer。

    只承载测试数据与窄依赖组装，不复刻 AgentContext（issue #429）。
    """

    def __init__(self, robot, vision, *, gui=None, sites=None, explorer=None, multiview=None):
        self.robot = robot
        self.vision = vision
        # config 缺省 None：AssemblyStepExecutor 不施加吸取下压（生产经 ctx.config 注入）
        self.config = None
        self.compensation = FakeCompensation()
        self.log_recorder = LogRecorder()
        self.log = self.log_recorder.log  # 窄依赖注入用日志入口（LoggerProtocol 同签名）
        self.workspace = AssemblyWorkspace(self.compensation, log=self.log)
        self.speech = FakeSpeechClient()  # auto_finish=True：即发即完（原 MockSpeech 行为）
        self.announcer = Announcer(self.speech)  # 播报唯一入口（issue #340）
        self.gui = gui
        # 观察点配置（#1333 W3b v2）：缺省落进程临时目录写默认文档（三主位 + 持块观察位 I/O）
        self.sites = sites if sites is not None else make_sites_store(tempfile.mkdtemp(prefix="obs-sites-"))
        # 观察域替身（#1333 W3b v2）：缺省六槽直接观测帧 + 确认快照
        self.explorer = explorer if explorer is not None else FakeExplorer()
        # 多目测量替身（issue #1332/#1362）：默认恒 valid；失败场景由用例注入
        # （#1362 起 executor 不再直接消费多目——它是 builder 补测的测量来源，
        # 注入必须先于高度栈组装，故作为构造参数）
        self.multiview = multiview if multiview is not None else FakeMultiview()
        # 高度域装配（#1362）：runner/executor 高度栈（service + builder 成对，
        # builder 绑定同一 explorer 与 multiview——补测消费与定位相同的发布快照）
        self.heights, self.height_builder = make_height_stack(
            tempfile.mkdtemp(prefix="height-stack-"),
            explorer=self.explorer,
            multiview=self.multiview,
            vision=vision,
            sites=self.sites,
            log=self.log,
            robot=robot,
        )


def make_cancel() -> CancellationGuard:
    """未被取消的守卫实例（step 级测试用）。"""
    return CancellationGuard()


def make_follower(workspace) -> BoardPoseFollower:
    """真实 BoardPoseFollower 窄构造装配（#1333 W3b v2：仅 workspace 单依赖）。"""
    return BoardPoseFollower(workspace)


def make_sites_store(root) -> ObservationSiteStore:
    """观察点配置仓库（默认文档：三主位 + 目标侧持块观察位全部 enabled；文件
    I/O 落 root）。"""
    return ObservationSiteStore(Path(root) / "observation_sites.json")


# ─── 观察域替身（#1333 W3b v2：FakeExplorer + 确认快照工厂） ───


def confirmed_tray_snapshot() -> ExplorationSnapshot:
    """bootstrap 确认快照：六槽基线实体 + tray_area CONFIRMED 绑定（默认脚本）。"""
    binding = SemanticRegionBinding(
        role="tray_area",
        status=RegionStatus.CONFIRMED,
        site_ids=(TARGET_MAIN_SITE_ID,),
        evidence_ids=("data/test/frame.jpg",),
        confidence=1.0,
        reason="六槽构型匹配 6 个（直接观测 + 方块标记），拟合一致",
    )
    return replace(tray_baseline_snapshot(slot_priors()), regions=(binding,))


def default_tray_frame() -> ObservationSnapshot:
    """缺省观察帧：六色直接槽观测落在基线先验（归类即 ok、无触发）。"""
    return make_snapshot(tray_slots=six_direct_slots())


def recheck_frame(
    block_color: str, tray_color: str, *, offset_xy: tuple[float, float] = (0.0, 0.0), block_on_slot: bool = True
) -> ObservationSnapshot:
    """复检帧工厂（#1333 复检四档）：六槽直接观测 + 目标槽位置的可选块色候选。

    ``block_on_slot=True`` 时在 tray_color 槽心（可偏移）追加 block_color 色的
    世界候选（块盖在槽上的 detect 形态——slot_id 随块色，缝键 T_<BLOCK>）；
    ``block_on_slot=False`` 帧内无块色候选（遮挡/漏检档，纯块色块场景）。
    """
    slots = six_direct_slots()
    if block_on_slot:
        base = TRAY_COLOR_PRIORS[to_en(tray_color)]
        slots.append(slot_obs(to_en(block_color), (base[0] + offset_xy[0], base[1] + offset_xy[1])))
    return make_snapshot(tray_slots=slots)


def stack_carried_frame(
    carried_color: str,
    support_color: str,
    *,
    support_slot_color: str,
    carried_offset_xy: tuple[float, float] = (0.01, 0.0),
) -> ObservationSnapshot:
    """叠放携带复核帧（#1338 §6）：六槽 + 承载方块（落在 support_slot_color 槽位）
    + 目标侧可见的被携带方块（近承载顶面，offset 区分两候选）。

    承载块色 = support_color、被携带块色 = carried_color；两者中心分开避免
    active_blocks 同色计数干扰（叠放路径不要求同色叠放，两色天然不同）。
    """
    slots = six_direct_slots()
    base = TRAY_COLOR_PRIORS[to_en(support_slot_color)]
    slots.append(slot_obs(to_en(support_color), (base[0], base[1])))
    slots.append(slot_obs(to_en(carried_color), (base[0] + carried_offset_xy[0], base[1] + carried_offset_xy[1])))
    return make_snapshot(tray_slots=slots)


def carried_tray_frame(
    carried_color: str,
    tray_color: str,
    *,
    carried_offset_xy: tuple[float, float] = (0.0, 0.0),
) -> ObservationSnapshot:
    """入槽携带复核帧（#1338 §6 tray 路径）：六槽直接观测 + 目标侧可见的被携带
    方块（近目标槽位，机械臂抬块悬停形态）。

    块候选走生产归类管线进发布块实体（active_blocks），供携带状态确认消费
    （CARRIED_CONFIRMED = 目标侧照片可见被携带块）；目标槽择主不受候选颜色
    干扰（被携带色 ≠ 目标槽色）。与复检帧同构（六槽 + 目标槽位块候选），
    语义按携带复核命名，构造复用 ``recheck_frame`` 单一实现。
    """
    return recheck_frame(carried_color, tray_color, offset_xy=carried_offset_xy)


def same_color_carried_frame(
    color: str,
    *,
    carried_offset_xy: tuple[float, float] = (0.022, 0.0),
) -> ObservationSnapshot:
    """同色携带复核帧（#1338 §6 tray 路径，block_color == target_color）：目标色
    直槽缺测（被携带块遮罩），被携带块候选偏移目标槽心。

    同色场景目标侧照片无法把「被携带块」与「同色槽」分开（0 偏移的候选合并进
    槽观测），块物理上悬停于目标槽上方略偏——偏移量取「> 槽匹配容差 20mm 成
    独立块候选、< 位置触发 25mm 不触发板跟随」之间，active_blocks 恰一个目标色
    候选供携带确认，``_locate_tray`` 择主不受干扰（同色候选不叠加计数）。
    """
    slots = [s for s in six_direct_slots() if s.color != to_en(color)]
    base = TRAY_COLOR_PRIORS[to_en(color)]
    slots.append(slot_obs(to_en(color), (base[0] + carried_offset_xy[0], base[1] + carried_offset_xy[1])))
    return make_snapshot(tray_slots=slots)


# 源区独立块候选排布基点（远离托盘网格 >0.5m，任何槽容差之外）与横向步距
_SOURCE_BLOCK_BASE_XY = (0.10, -0.20)
_SOURCE_BLOCK_STEP_M = 0.05


def source_block_frame(*colors: str) -> ObservationSnapshot:
    """源区独立块候选帧（#1340 §三/#1362）：六槽直接观测 + 各色源区世界候选。

    候选走生产归类管线（远离基线槽网格 → 独立方块候选 → 全局关联出块实体），
    fake 只伪造采帧数据。颜色接受中/英文色名。
    """
    slots = six_direct_slots()
    for index, color in enumerate(colors):
        slots.append(
            slot_obs(
                to_en(color),
                (
                    _SOURCE_BLOCK_BASE_XY[0] + index * _SOURCE_BLOCK_STEP_M,
                    _SOURCE_BLOCK_BASE_XY[1],
                ),
            )
        )
    return make_snapshot(tray_slots=slots)


class FakeExplorer(ObservationExplorer):
    """ObservationExplorer I/O 替身（#1333 W3b v2 + #1331 W6/#1358 + #1362 + #1339 W2）：
    覆写 bootstrap_tray / survey / observe_at_current / capture_at_current。

    测试替身边界：父类构造的 robot/vision/workspace/sites 传 None 占位——真实
    I/O 编排入口已被本替身全部覆写，不会被触达；归类/裁决/工作区状态全部复用
    生产实现（帧只提供观测数据，不重演归类数学）。``observe_at_current`` 经
    ``bind_workspace`` 绑定真实 workspace 后以 ``observation_context()`` 口径
    发布分类（未绑定则回退测试网格真值），entities = 发布分类槽 + 分类块。

    - ``frames``：按 stage 脚本化帧队列（Mapping[stage, list]，先入先出）；
    - ``default``：stage 无脚本（或队列耗尽）时的回放帧工厂，缺省六槽直接观测帧；
    - ``snapshot``：survey/bootstrap 返回的探索快照，缺省 bootstrap 确认快照；
    - ``source_blocks``：源区独立块色集（英文色名，#1362 高度链路）——block_area
      侧观察（survey/block_locate）的回放帧自动追加源区独立候选，开局建档与
      单步定位共用同一物理方块集合（轨迹经生产关联跨帧延续，实例 ID 稳定）；
    - ``classify_profile``：classify 档案入参（#1380/#1373）——缺省标准网格档案
      = 生产「store 已接线」形态，已绑定 workspace 的发布分类走无容差板先拟合
      路径；显式传 None = 生产「store 未接线」形态，走恒等降级路径（两条路径
      的行为对照由 assessment 层 test_degraded_path_without_profile_stays_legacy
      锁定，step 级用例按需显式声明前提）；
    - ``tracks_state``：替身持有的会话轨迹（观察链状态归 explorer，算法归生产
      ``associate_block_candidates``）——跨帧同一物理块延续同一 instance_id，
      与生产 explorer 会话语义一致；ENDED 轨迹不参与关联匹配（对齐生产
      ``_observe_frame`` 口径）但保留在表中供历史追溯。
    """

    def __init__(
        self,
        *,
        frames: Mapping[str, Sequence[ObservationSnapshot]] | None = None,
        default: Callable[[], ObservationSnapshot] | None = None,
        snapshot: ExplorationSnapshot | None = None,
        source_blocks: Sequence[str] = (),
        classify_profile: TrayConstellationProfile | None = None,
    ):
        super().__init__(
            robot=None,
            vision=None,
            workspace=None,
            sites=None,
            log=lambda *_args: None,
            cancel=make_cancel(),
        )
        self._frames: dict[str, list[ObservationSnapshot]] = {
            stage: list(queue) for stage, queue in (frames or {}).items()
        }
        self._default = default if default is not None else default_tray_frame
        self._snapshot = snapshot if snapshot is not None else confirmed_tray_snapshot()
        self._source_blocks = tuple(source_blocks)
        # 会话静态档案（#1380/#1373）：缺省标准网格档案 = 生产「store 已接线」形态
        # （classify 走无容差板先拟合）；显式传 None = 降级恒等路径场景
        self._classify_profile = classify_profile if classify_profile is not None else grid_baseline_profile()
        self._tracks_state: tuple = ()
        self._published: ExplorationSnapshot | None = None
        self._observe_revision = 1
        self.survey_calls: list[tuple[str, str, str]] = []  # (session_id, required_role, stage)
        self.observe_calls: list[tuple[str, str, str, tuple[str, ...]]] = []  # (stage, site_id, session_id, roles)
        self.capture_calls: list[tuple[str, str, str]] = []  # (stage, site_id, session_id)
        self.invalidate_calls: list[tuple[str, tuple[str, ...], str]] = []  # (session_id, instance_ids, reason)
        self.bootstrap_calls: list[tuple[str, str]] = []  # (session_id, stage)
        # #1339 W2：bootstrap 默认提交包与 make_ctx 预存档案（grid_baseline_profile
        # revision=1）同一网格自洽——runner 经 ctx.tray_profiles 校验提交
        self._baseline_submission: TrayBaselineSubmission = tray_baseline_submission()[0]
        self._baseline_session: str | None = None

    async def bootstrap_tray(self, *, session_id: str, stage: str, motion) -> ExplorationSnapshot:
        """覆写 bootstrap_tray（#1339 W2）：返回脚本快照；快照含 tray_area
        CONFIRMED 绑定时登记基线提交包（默认测试网格六槽全 direct）。"""
        self.bootstrap_calls.append((session_id, stage))
        binding = self._snapshot.binding_for("tray_area")
        if binding is not None and binding.status is RegionStatus.CONFIRMED:
            self._baseline_session = session_id
        return self._snapshot

    def tray_baseline_submission(self, session_id: str) -> TrayBaselineSubmission | None:
        """本会话 bootstrap 提交包（生产 explorer 同口径查询）。"""
        if session_id != self._baseline_session:
            return None
        return self._baseline_submission

    async def survey(self, *, session_id: str, required_role: str, stage: str, motion) -> ExplorationSnapshot:
        """覆写 survey（#1362 高度建档）：单帧回放归类发布（多站合并的替身简化）。

        required_role=block_area 时回放帧追加 ``source_blocks`` 源区独立候选，
        发布 entities/tracks/transitions 与 observe_at_current 同口径（生产
        survey 语义 = 遍历全部观察点全局合并，替身以一帧等价表达可见集）。
        """
        self.survey_calls.append((session_id, required_role, stage))
        frame = self._next_frame(stage)
        if required_role == "block_area":
            frame = self._with_source_blocks(frame)
        frame = replace(frame, site_id=SOURCE_MAIN_SITE_ID, stage=stage, session_id=session_id)
        return self._publish_frame(frame, session_id)

    async def observe_at_current(
        self, *, site, stage: str, session_id: str, roles: tuple[str, ...]
    ) -> ExplorationSnapshot:
        """覆写 observe_at_current：脚本帧回放 → 发布态快照（#1331 W6/#1358）。

        只伪造采图 I/O；归类/关联/发布态复用生产实现（``classify_scene_candidates``
        + ``associate_block_candidates`` + ``finalize_scene_classification``），
        entities = 发布分类槽 + 分类块，与真实 explorer 发布的实体口径一致。轨迹
        跨帧延续（``tracks_state``），同一物理块延续同一 instance_id。不做
        workspace 提交（那是 test_explorer/test_transition_commit 的职责）。
        """
        self.observe_calls.append((stage, site.site_id, session_id, tuple(roles)))
        frame = self._next_frame(stage)
        if "block_area" in roles:
            frame = self._with_source_blocks(frame)
        frame = replace(frame, site_id=site.site_id, stage=stage, session_id=session_id)
        return self._publish_frame(frame, session_id)

    async def capture_at_current(self, *, site, stage: str, session_id: str) -> ObservationSnapshot:
        self.capture_calls.append((stage, site.site_id, session_id))
        return replace(self._next_frame(stage), site_id=site.site_id, stage=stage, session_id=session_id)

    def snapshot(self, session_id: str) -> ExplorationSnapshot | None:
        """覆写 snapshot：返回最近发布快照（替身按单会话使用，#1362 补测链路消费）。"""
        return self._published

    def invalidate_instances(
        self, *, session_id: str, instance_ids: tuple[str, ...], reason: str
    ) -> ExplorationSnapshot:
        """覆写 invalidate_instances：指定实例轨迹置 ENDED（与生产语义一致，
        只结束指定轨迹；替身单会话，不做 session 校验）。生产调用方
        （step 放置后失效）经 snapshot 非 None 守卫，此处必有已发布快照。
        失效轨迹经 ``_classify_frame`` 的 ENDED 排除不再参与关联匹配（新观测
        以新 ID 重现），但保留在表中供历史追溯。"""
        ended = set(instance_ids)
        self._tracks_state = tuple(
            replace(track, state=TrackState.ENDED) if track.instance_id in ended else track
            for track in self._tracks_state
        )
        self.invalidate_calls.append((session_id, tuple(instance_ids), reason))
        assert self._published is not None
        return self._published

    def bind_workspace(self, workspace) -> None:
        """绑定真实 AssemblyWorkspace（测试装配缝：#1331 W6 后 observe_at_current
        发布态快照以 ``workspace.observation_context()`` 为准，基线/关系状态与
        生产一致；未绑定则回退测试网格真值上下文）。"""
        self._workspace = workspace

    def _next_frame(self, stage: str) -> ObservationSnapshot:
        """按 stage 取脚本帧（队列耗尽回退 default 工厂）。"""
        queue = self._frames.get(stage)
        return queue.pop(0) if queue else self._default()

    def _with_source_blocks(self, frame: ObservationSnapshot) -> ObservationSnapshot:
        """block_area 侧回放帧追加源区独立候选（``source_blocks`` 物理方块集）。"""
        if not self._source_blocks:
            return frame
        extra = [
            slot_obs(
                color,
                (
                    _SOURCE_BLOCK_BASE_XY[0] + index * _SOURCE_BLOCK_STEP_M,
                    _SOURCE_BLOCK_BASE_XY[1],
                ),
            )
            for index, color in enumerate(self._source_blocks)
        ]
        return replace(frame, tray_slots=tuple(frame.tray_slots) + tuple(extra))

    def _publish_frame(self, frame: ObservationSnapshot, session_id: str) -> ExplorationSnapshot:
        """生产归类 + 轨迹延续关联 → 发布态快照（替身只伪造 I/O，复用生产数学）。"""
        classification = self._classify_frame(frame)
        revision = self._observe_revision
        self._observe_revision += 1
        published = ExplorationSnapshot(
            session_id=session_id,
            revision=revision,
            regions=(),
            observations=(frame,),
            entities=classification.slots + classification.blocks,
            relations=(),
            failures=(),
            tracks=self._tracks_state,
            transitions=classification.transitions,
            classification=classification,
        )
        self._published = published
        return published

    def _classify_frame(self, frame: ObservationSnapshot) -> SceneClassification:
        """生产归类 + 轨迹延续关联 → 发布态分类（替身只伪造 I/O，复用生产数学）。

        未绑定 workspace 时以测试网格真值（slot_priors）导出不可变评估上下文
        （runner 直配路径；绑定后走真实 workspace 基线/关系口径）。关联消费
        ``tracks_state`` 并回写（跨帧轨迹延续 = 生产 explorer 会话语义）。

        ENDED 轨迹不参与关联匹配（对齐生产 ``explorer._observe_frame`` 的
        ``ended_tracks`` 口径——失效即终结）：指定轨迹置 ENDED 后，重观测不再
        匹配/复用旧 ID，以新 ID 重现；ENDED 条目仍回填轨迹表供历史追溯。
        """
        if self._workspace is not None:
            context = self._workspace.observation_context()
        else:
            baseline = tuple(
                (slot_id, SlotObservation(x_m=xy[0], y_m=xy[1], frame_angle_deg=FRAME_ANGLE_DEG))
                for slot_id, xy in slot_priors().items()
            )
            context = SceneAssessmentContext(tray_baseline=baseline, relations=(), instance_colors=())
        # 会话档案注入（#1380/#1373，对齐生产 explorer._observe_frame）：profile
        # 非 None 时 classify 走无容差板先拟合
        if self._classify_profile is not None:
            context = replace(context, profile=self._classify_profile)
        candidate_cls = classify_scene_candidates(snapshot=frame, context=context)
        # ENDED 轨迹从关联入参排除（与生产 explorer 同口径），结束后回填保留
        ended_tracks = {track.instance_id: track for track in self._tracks_state if track.state is TrackState.ENDED}
        association = associate_block_candidates(
            candidates=candidate_cls.block_candidates,
            tracks=tuple(track for track in self._tracks_state if track.state is not TrackState.ENDED),
            relation_hints=context.relations,
            board_transform=candidate_cls.board_transform,
            revision=frame.snapshot_revision,
        )
        merged = {track.instance_id: track for track in association.tracks}
        merged.update(ended_tracks)
        self._tracks_state = tuple(merged.values())
        return finalize_scene_classification(candidate_cls, association)


def make_explorer(
    *,
    frames: Mapping[str, Sequence[ObservationSnapshot]] | None = None,
    default: Callable[[], ObservationSnapshot] | None = None,
    snapshot: ExplorationSnapshot | None = None,
    source_blocks: Sequence[str] = (),
) -> FakeExplorer:
    """FakeExplorer 工厂（参数语义见替身类 docstring）。"""
    return FakeExplorer(frames=frames, default=default, snapshot=snapshot, source_blocks=source_blocks)


def make_height_stack(
    root,
    *,
    explorer,
    multiview,
    vision,
    sites,
    cancel=None,
    log=None,
    robot=None,
) -> tuple[BlockHeightService, BlockHeightCatalogBuilder]:
    """runner/executor 测试的高度域装配（service + builder 成对，#1362）。

    真实 ProfileStore（root 下临时路径）+ 真实 Service + 真实 Builder；builder
    的多目运动端口在 robot 提供时接真 ``TaskMotionMultiviewAdapter``（生产口径），
    robot 缺省恒等（builder 测试同款先例，替身多目不校验端口）。
    """
    store = ManualHeightProfileStore(Path(root) / "assembly" / "manual_block_heights.json")
    heights = BlockHeightService(store)  # log 缺省走模块 logger（service 消费 LoggerProtocol）
    builder = BlockHeightCatalogBuilder(
        explorer=explorer,
        multiview=multiview,
        heights=heights,
        vision=vision,
        sites=sites,
        cancel=cancel if cancel is not None else make_cancel(),
        log=log if log is not None else (lambda *_args: None),
        multiview_motion_factory=(
            (lambda motion: TaskMotionMultiviewAdapter(motion, robot, area="source"))
            if robot is not None
            else (lambda motion: motion)
        ),
    )
    return heights, builder


def make_assembly_runner(
    ctx,
    *,
    explorer,
    root=None,
    heights=None,
    height_builder=None,
):
    """AgentContext 口径的 runner 装配（#1362 高度栈接线，flow/speech 测试共用）。

    高度栈与 explorer/multiview/vision/sites 同源自 ctx（builder 补测消费 runner
    同一观察会话）；root 缺省落进程临时目录。heights/height_builder 缺省经
    ``make_height_stack`` 成对新建；预置场景（如 MANUAL 模式报告测试先切模式）
    可显式注入同源栈。Runner 类型经函数内 import（防 tasks→testkit 循环引用）。
    """
    from embodied_agent.agent.tasks.assembly.task import AssemblyTaskRunner

    if heights is None or height_builder is None:
        heights, height_builder = make_height_stack(
            root if root is not None else tempfile.mkdtemp(prefix="height-stack-"),
            explorer=explorer,
            multiview=ctx.multiview,
            vision=ctx.vision,
            sites=ctx.sites,
            cancel=ctx.cancel,
            log=ctx.log,
            robot=ctx.robot,
        )
    return AssemblyTaskRunner(
        ctx,
        ctx.cancel,
        explorer=explorer,
        heights=heights,
        height_builder=height_builder,
    )


def make_executor(
    robot,
    vision,
    workspace,
    log,
    *,
    cancel=None,
    follower=None,
    explorer=None,
    sites=None,
    multiview=None,
    heights=None,
    height_builder=None,
    config=None,
) -> AssemblyStepExecutor:
    """真实 AssemblyStepExecutor 窄构造装配（#1333 W3b v2 + #1362 高度栈）。

    explorer 缺省 FakeExplorer()（六槽帧 + 确认快照）；sites 缺省默认文档仓库
    （进程临时目录）；multiview（issue #1332/#1362）缺省 FakeMultiview()——
    executor 不再直接消费多目（逐步测高已退役），它只作为 builder 补测的测量
    来源（失败场景由用例显式注入 status 非 valid 的 fake）。heights/height_builder
    缺省经 ``make_height_stack`` 成对组装（builder 绑定同一 explorer，补测链路
    消费与定位相同的发布快照）。装配时把真实 workspace 绑定给 FakeExplorer
    （发布态快照以真实基线/关系口径）。
    """
    explorer = explorer if explorer is not None else FakeExplorer()
    if isinstance(explorer, FakeExplorer):
        explorer.bind_workspace(workspace)
    cancel = cancel if cancel is not None else make_cancel()
    sites = sites if sites is not None else make_sites_store(tempfile.mkdtemp(prefix="obs-sites-"))
    multiview = multiview if multiview is not None else FakeMultiview()
    if heights is None or height_builder is None:
        default_heights, default_builder = make_height_stack(
            tempfile.mkdtemp(prefix="height-stack-"),
            explorer=explorer,
            multiview=multiview,
            vision=vision,
            sites=sites,
            cancel=cancel,
            log=log,
            robot=robot,
        )
        heights = heights if heights is not None else default_heights
        height_builder = height_builder if height_builder is not None else default_builder
    return AssemblyStepExecutor(
        robot=robot,
        vision=vision,
        workspace=workspace,
        log=log,
        cancel=cancel,
        sites=sites,
        explorer=explorer,
        follower=follower,
        heights=heights,
        height_builder=height_builder,
        config=config,
    )


# ─── 会话级 fake 家族（issue #682：自 test_compensation_session / ───
# ─── test_placement_session / test_motion_flows 收敛，行为分叉保留原样）───


# 放置自动补偿校正会话场景（test_compensation_session.py 消费）
_CAPTURE_QUATERNION = rpy_to_quaternion(0.0, math.pi, math.radians(-90.0))
CAPTURE = RobotPose(
    x=0.5,
    y=0.0,
    z=0.25,
    qw=_CAPTURE_QUATERNION[0],
    qx=_CAPTURE_QUATERNION[1],
    qy=_CAPTURE_QUATERNION[2],
    qz=_CAPTURE_QUATERNION[3],
)
TRAY_XY = {"RED": (0.40, 0.20), "YELLOW": (0.55, -0.10), "BLUE": (0.48, 0.05)}
_BOARD_CENTER = (
    sum(point[0] for point in TRAY_XY.values()) / len(TRAY_XY),
    sum(point[1] for point in TRAY_XY.values()) / len(TRAY_XY),
)
TRAY_ANGLE = 0.5  # 放前现测的托盘框角（底板层规范角）
BIAS = (0.002, 0.0)  # 物理偏置：块落点偏 +x 2mm
EXEC_ROTATION_DEG = 0.9  # 执行端引入的块旋转
BLOCK_ANGLE = 1.0


def world_heading_deg(pose: RobotPose) -> float:
    """从最终法兰位姿观测工具 x 轴在世界 XY 平面的朝向。"""
    axis = rotate_vector(pose.quaternion, (1.0, 0.0, 0.0))
    return math.degrees(math.atan2(axis[1], axis[0]))


class FakeCompensationRobot:
    """补偿会话 fake 机器人：I/O 由测试替身承担，放置数学调用生产纯合成。

    闭环语义（issue #272/#285）：stack_provider 由 _wire 在服务构建后整体注入；
    applied 只记录测试物理模型需要的世界系补偿，不参与位姿数学。生产合成变更时，
    收敛测试会直接经过同一 compose_place_pose 实现。
    """

    def __init__(self, *, tracking_yaw_offset_deg: float = 0.0):
        self.released = False
        self.stack_provider = lambda _tray_key: PlacementCorrectionStack()
        self.applied = (0.0, 0.0, 0.0)
        self.last_commanded_pose = None
        # 命令≠执行的跟踪差旋钮（ADR 0013 数据纪律）：>0 时放置后 GETPOSE 返回
        # 命令位姿叠加世界系 yaw 偏移的执行侧位姿
        self.tracking_yaw_offset_deg = tracking_yaw_offset_deg

    async def get_pose(self):
        if self.last_commanded_pose is None:
            return CAPTURE
        return apply_world_compensation(
            self.last_commanded_pose, dx_m=0.0, dy_m=0.0, yaw_deg=self.tracking_yaw_offset_deg
        )

    async def probe(self):
        return True

    async def light(self, on):
        return True

    async def release(self):
        self.released = True
        return True

    def waypoint_readiness(self, names):
        return [{"kind": "waypoint", "name": name, "ok": True, "reason": None} for name in names]

    def compute_place_target_for_tray(self, target, tray_key=None):
        stack = self.stack_provider(tray_key)
        baseline = compose_place_pose(target, stack.without_compensation())
        pose = compose_place_pose(target, stack)
        yaw_delta = (world_heading_deg(pose) - world_heading_deg(baseline) + 180.0) % 360.0 - 180.0
        self.applied = (
            pose.x - baseline.x,
            pose.y - baseline.y,
            yaw_delta,
        )
        self.last_commanded_pose = pose
        return pose


class FakeCompensationMotion:
    def __init__(self):
        self.moves: list[str] = []
        self.places: list[tuple] = []
        self.picks: list = []

    async def move_to_target_observation(self):
        self.moves.append("target_obs")
        return True

    async def move_to_source_observation(self):
        self.moves.append("source_obs")
        return True

    async def reobserve_target(self):
        self.moves.append("reobserve")
        return True

    async def return_home(self):
        self.moves.append(HOME)
        return True

    async def pick_block(self, target):
        self.picks.append(target)
        return True

    async def place_block(self, target, *, tray_key=None):
        self.places.append((target, tray_key))
        return True


class FakeCompensationMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_task2(self):
        return self._motion


class FakeMultiview:
    """多目测量 fake（issue #1332 + #1360 canonical 入口 + #1362）：按请求实例
    返回固定有效测量；status 可注入失败态。

    只伪造 I/O 边界（不模拟换位/三角化——那在生产 L1 已覆盖）；高度语义
    （顶面接触 Z/块高）由用例注入，组装公式仍走生产纯函数。入口签名与生产
    ``measure_instance(instance=...)`` 对齐（#1360 多目只测量不拥有身份）：
    测量结果的 instance_id 恒回传请求实例（生产语义，替身不再自造 ID）。
    """

    def __init__(
        self,
        *,
        status: str = "valid",
        contact_z: float = 0.06,
        height_m: float = 0.03,
        bound_image_path: str | None = None,
    ):
        self._status = status
        self._contact_z = contact_z
        self._height_m = height_m
        self._bound_image_path = bound_image_path
        self.calls: list[str] = []

    async def measure_instance(self, *, instance, waypoint, stations, motion, exclude_near=()):
        color = instance.color
        self.calls.append(to_zh(color))
        xy = instance.center_xy_m if instance.center_xy_m is not None else (0.45, -0.15)
        executable = self._status == "valid"
        return BlockMeasurement(
            # 身份回传请求实例（#1360/#1362：多目只测量不拥有身份）
            instance_id=instance.instance_id,
            color=to_zh(color),
            # 证据链（#1402「证据 ID 非空」）：生产测量携带多目帧证据，替身按语
            # 义保留恒非空标记证据（开局建档/缺档补测的测量证据随 height_catalog
            # 落盘——height_testkit 已有逐帧证据口径，本替身只补非空证据链）
            evidence_ids=("ev-multiview",) if executable else (),
            size_mm=instance.size_mm,
            top_contact_z_m=self._contact_z if executable else None,
            top_world_z_m=None,
            height_m=self._height_m if executable else None,
            bound_frame_id="F-fake0001" if executable else None,
            quality=HeightQuality(
                status=self._status, frame_count=2 if executable else 0, failure_count=0 if executable else 3
            ),
            xy_m=xy if executable else None,
            angle_deg=BLOCK_ANGLE if executable else None,
            capture_pose=CAPTURE if executable else None,
            bound_image_path=self._bound_image_path if executable else None,
        )


class VmHeightSeam:
    """VM 后端语义的高度 seam（issue #637 → #1362）：台面基准缺省 0.0（世界 z=0）。

    VM 形态的 vision fake 混入本类获得 table_plane_touch_z / build_pick_target /
    build_place_in_slot_target / build_place_on_block_target 高度接口；组装委托
    生产纯函数（公式单点在 embodied_agent.vision.service，本类零复制）。
    #1362 起装配步高度换算强制消费台面接触基准（顶面 = 台面 + 块高），测试
    替身缺省 0.0；需要"无存档"守卫场景的用例子类覆写返回 None。
    """

    # 台面接触高度缺省值（米）：测试网格世界台面 z=0
    table_touch_z: float | None = 0.0
    # 平面存档 revision（#1399）：VmHeightSeam 形态的替身不持真实存档，固定 1
    # （step._pick 构造 PickOrigin 与恢复链前置闸查询；生产经相机存档返回真实值）
    plane_revision_value: int = 1

    def table_plane_touch_z(self):
        return self.table_touch_z

    def plane_revision(self):
        return self.plane_revision_value

    def build_pick_target(self, measurement, *, press_m):
        return assemble_pick_target(measurement, press_m=press_m, table_touch_z_m=self.table_touch_z)

    def build_place_in_slot_target(self, tray, carried):
        return assemble_place_in_slot_target(tray, carried)

    def build_place_on_block_target(self, support, carried):
        return assemble_place_on_block_target(support, carried)

    def build_recovery_target(
        self,
        carry,
        *,
        x_m,
        y_m,
        angle_deg,
        support_top_z_m,
        table_touch_z_m,
        release_clearance_m,
        expected_plane_revision=None,
        expected_height_revision=None,
    ):
        # 恢复目标组装复用生产纯函数（#1397/#1399 单点，替身零复制公式）；
        # revision 校验归生产 VisionService 层（vision 测试锁定），替身不重复实现
        return assemble_recovery_target(
            carry,
            x_m=x_m,
            y_m=y_m,
            angle_deg=angle_deg,
            support_top_z_m=support_top_z_m,
            table_touch_z_m=table_touch_z_m,
            release_clearance_m=release_clearance_m,
        )


class FakeCompensationVision:
    """补偿会话 fake 视觉（单 adapter，issue #310）：find_tray_detailed 与生产同形 + 落槽测量。

    守卫测试旋钮（issue #272）：
    - extra_candidates: color → [(x, y, angle)]，注入同色额外候选（歧义场景）；
    - position_overrides: color → [(x, y), ...]，该托盘逐次检出的位置序列（末值保持）；
    - angle_overrides: color → [angle, ...]，该托盘逐次检出的框角序列（末值保持）；
    - not_found: True 时目标区全盲（托盘未就位场景，issue #277）。
    复检旋钮（原 FakeBackend 物理闭环）：block_bias 世界系物理偏置 / tool_bias 工具朝向系
    物理偏置 / exec_rotation 执行旋转 / miss_colors 复检漏检；块落点 = 托盘中心 +
    物理偏置 + 已施加补偿（块随法兰刚性跟随）。exec_rotation 为公开属性，会话中途可变
    （轮间 yaw 台阶场景，issue #1122），其余复检旋钮仅构造注入。
    force_failure：直接指定测量失败类别（interface 级注入）；evidence_missing：证据帧缺失。
    容差判定归生产 measure_placement（tests/vision/test_measure_placement.py 覆盖），
    fake 不复制该规则——检出即 failure=None。
    """

    def __init__(
        self,
        *,
        extra_candidates=None,
        position_overrides=None,
        angle_overrides=None,
        not_found=False,
        image_path=None,
        motion=None,
        block_bias=BIAS,
        tool_bias=None,
        exec_rotation=EXEC_ROTATION_DEG,
        miss_colors=(),
        force_failure=None,
        evidence_missing=False,
        board_offset=(0.0, 0.0),
        board_rotation_deg=0.0,
        block_positions=None,
        table_touch_z=0.0,
    ):
        self.placed: list[str] = []
        self.extra_candidates = extra_candidates or {}
        self.position_overrides = position_overrides or {}
        self.angle_overrides = angle_overrides or {}
        self.not_found = not_found
        self._image_path = str(image_path) if image_path is not None else None
        self._motion = motion
        self._block_bias = block_bias
        self._tool_bias = tool_bias
        self.exec_rotation = exec_rotation
        self._miss_colors = set(miss_colors)
        self._force_failure = force_failure
        self._evidence_missing = evidence_missing
        # 会话内板跟随测试旋钮（ADR 0013）：board_offset = 整板平移量（米）、
        # board_rotation_deg = 整板绕 constellation 质心旋转（度，issue #547 转板场景），
        # find_tray_detailed / detect_trays_multi / measure_placement 一致施加；
        # block_positions = 目标区已放块观测（仅中心进 constellation 用）
        self.board_offset = board_offset
        self.board_rotation_deg = board_rotation_deg
        self.block_positions = block_positions or {}
        # #1397 台面存档 seam：缺省 0.0（测试网格世界台面 z=0）；显式传 None 模拟
        # 台面缺失（assemble_pick_target 单点抛错，旧「原 z 直传」兜底已退休）
        self._table_touch_z = table_touch_z
        self.robot = None  # _wire 接线：读取已施加补偿

    def board_point(self, x: float, y: float) -> tuple[float, float]:
        """整板刚体运动：绕 constellation 质心旋转后再平移（物理一致）。

        公开几何 helper：测试构造「当前板位下的槽位落点」期望时使用（issue #1122）。
        """
        theta = math.radians(self.board_rotation_deg)
        dx, dy = x - _BOARD_CENTER[0], y - _BOARD_CENTER[1]
        x, y = (
            _BOARD_CENTER[0] + dx * math.cos(theta) - dy * math.sin(theta),
            _BOARD_CENTER[1] + dx * math.sin(theta) + dy * math.cos(theta),
        )
        return x + self.board_offset[0], y + self.board_offset[1]

    def _board_angle(self) -> float:
        """整板框角随旋转真实叠加（板随动）。"""
        return TRAY_ANGLE + self.board_rotation_deg

    def bind_recheck(self, *, image_path, motion) -> None:
        """测试基建接线：复检闭环所需的图像证据与放置记录。"""
        self._image_path = str(image_path)
        self._motion = motion

    async def probe(self):
        return True

    def _next(self, overrides: dict, color: str):
        values = overrides.get(color)
        if not values:
            return None
        return values.pop(0) if len(values) > 1 else values[0]

    async def find_tray_detailed(self, color, capture_pose, *, waypoint, layer=None, purpose=None, exclude_near=None):
        if self.not_found:
            return SimpleNamespace(selected=None, candidates=[], selection_reason="not_found")
        x, y = self._next(self.position_overrides, color) or TRAY_XY[color]
        x, y = self.board_point(x, y)
        angle = self._next(self.angle_overrides, color)
        if angle is None:
            angle = self._board_angle()
        tray = TrayObject(x=x, y=y, z=0.06, angle=angle, capture_pose=CAPTURE, color=color)
        objs = [tray]
        for extra_x, extra_y, extra_angle in self.extra_candidates.get(color, []):
            extra_x, extra_y = self.board_point(extra_x, extra_y)
            objs.append(
                TrayObject(
                    x=extra_x,
                    y=extra_y,
                    z=0.06,
                    angle=extra_angle,
                    capture_pose=CAPTURE,
                    color=color,
                )
            )
        # 排除/选择算法与生产共用同一纯函数（issue #1114，tests/AGENTS.md 纪律 4）——
        # fake 不复制就近排除规则，阈值漂移与规则漂移都随生产单点
        return select_candidates(objs, exclude_near=exclude_near)

    async def detect_trays_multi(self, colors, capture_pose, *, waypoint):
        """全板观测 fake：返回各槽 先验 + board_offset（整板平移物理一致）。"""
        if self.not_found:
            return {color: [] for color in colors}
        result = {}
        for color in colors:
            if color not in TRAY_XY:
                continue
            x, y = self.board_point(*TRAY_XY[color])
            result[color] = [
                TrayObject(
                    x=x,
                    y=y,
                    z=0.06,
                    angle=self._board_angle(),
                    capture_pose=CAPTURE,
                    color=color,
                )
            ]
        return result

    async def detect_blocks_multi(self, colors, capture_pose, *, waypoint, purpose=None):
        """目标区已放块观测 fake：block_positions 注入（键为块色）。"""
        result = {}
        for color in colors:
            position = self.block_positions.get(color)
            result[color] = (
                [
                    BlockObject(
                        x=position[0], y=position[1], z=0.05, angle=BLOCK_ANGLE, capture_pose=CAPTURE, color=color
                    )
                ]
                if position is not None
                else []
            )
        return result

    async def find_tray(self, color, capture_pose, *, waypoint, layer=None, purpose=None):
        return (await self.find_tray_detailed(color, capture_pose, waypoint=waypoint)).selected

    async def find_block(self, color, capture_pose, *, waypoint, layer=None):
        return BlockObject(x=0.3, y=0.1, z=0.05, angle=BLOCK_ANGLE, capture_pose=CAPTURE, color=color)

    def base_position(self, tray):
        return (tray.x, tray.y)

    def table_plane_touch_z(self):
        return self._table_touch_z

    def build_pick_target(self, measurement, *, press_m):
        """高度组装复用生产单点（issue #637 → #1332 逐实例化）：台面接触基准经
        替身注入 seam，公式在生产纯函数，零复制。"""
        return assemble_pick_target(measurement, press_m=press_m, table_touch_z_m=self._table_touch_z)

    def build_place_in_slot_target(self, tray, carried):
        return assemble_place_in_slot_target(tray, carried)

    def build_place_on_block_target(self, support, carried):
        return assemble_place_on_block_target(support, carried)

    async def measure_placement(self, block_color, capture_pose, *, waypoint, expected_xy):
        """落槽测量 fake（issue #310）：闭环物理一致——块落点 = 托盘中心 + 物理偏置 + 已施加补偿。"""
        image_path = None if self._evidence_missing else self._image_path
        if self._force_failure is not None:
            measured = (
                None
                if self._force_failure == "not_detected"
                else SimpleNamespace(x=expected_xy[0] + 0.05, y=expected_xy[1], angle=0.0)
            )
            return PlacementMeasurement(
                measured=measured,
                distance_m=None if measured is None else 0.05,
                image_path=image_path,
                failure=self._force_failure,
            )
        tray_key = self._motion.places[-1][1]  # "T_RED" -> "RED"
        tray_x, tray_y = self.board_point(*TRAY_XY[tray_key.removeprefix("T_")])
        applied_dx, applied_dy, applied_yaw = self.robot.applied if self.robot is not None else (0.0, 0.0, 0.0)
        bias_dx, bias_dy = self._block_bias
        if self._tool_bias is not None:
            if self.robot is None or self.robot.last_commanded_pose is None:
                raise AssertionError("工具朝向系物理偏置需要最终放置指令位姿")
            bias_dx, bias_dy = self._tool_bias.to_world_xy(self.robot.last_commanded_pose.quaternion)
        if block_color in self._miss_colors:
            return PlacementMeasurement(measured=None, distance_m=None, image_path=image_path, failure="not_detected")
        measured = SimpleNamespace(
            x=tray_x + bias_dx + applied_dx,
            y=tray_y + bias_dy + applied_dy,
            angle=BLOCK_ANGLE + self.exec_rotation + applied_yaw,
        )
        return PlacementMeasurement(
            measured=measured,
            distance_m=math.hypot(measured.x - expected_xy[0], measured.y - expected_xy[1]),
            image_path=image_path,
            failure=None,
        )


# 手动放置校正会话场景（test_placement_session.py 消费）。
# 注意：与 testkit_data 的 SOURCE_POSE/TARGET_POSE（step 级装配场景）值不同，
# 用 PLACEMENT_ 域前缀避免遮蔽（issue #682）。
PLACEMENT_SOURCE_POSE = RobotPose(x=0.30, y=0.10, z=0.25)
PLACEMENT_TARGET_POSE = RobotPose(x=0.50, y=-0.05, z=0.25)
# 托盘理论放置位姿（compute_raw_place_target 的 fake 输出）
PLACEMENT_RAW_PLACE = RobotPose(x=0.50, y=-0.05, z=0.06)


class FakePlacementRobot:
    """放置校正会话状态驱动 fake：jog 经 motion 改位姿，get_pose 读回（与生产同构：真值来自机器人）。"""

    def __init__(self, *, probe_ok: bool = True):
        self.pose = PLACEMENT_SOURCE_POSE
        self.released = False
        self.probe_ok = probe_ok
        self.profiles: list[tuple[str, str]] = []

    async def get_pose(self):
        return self.pose

    async def probe(self):
        return self.probe_ok

    async def release(self):
        self.released = True
        return True

    def waypoint_readiness(self, names):
        return [{"kind": "waypoint", "waypoint": name, "ok": True, "reason": None} for name in names]

    def compute_raw_place_target(self, target):
        return PLACEMENT_RAW_PLACE

    async def goto_waypoint(self, name, speed_gear=None):
        self.profiles.append(("goto_waypoint", speed_gear))
        self.pose = PLACEMENT_SOURCE_POSE if name == WAYPOINT_SOURCE_OBS else PLACEMENT_TARGET_POSE
        return True

    async def pick_at(self, target, speeds=None):
        self.profiles.append(("pick_at", speeds.hover))
        return True

    async def move_line_to(self, pose, speed_gear=None):
        self.profiles.append(("move_line_to", speed_gear))
        self.pose = pose
        return True

    async def move_rel(self, dx, dy, dz, speed_gear="MEDIUM"):
        self.profiles.append(("move_rel", speed_gear))
        self.pose = replace(self.pose, x=self.pose.x + dx, y=self.pose.y + dy, z=self.pose.z + dz)
        return True

    async def rotate_rel(self, droll, dpitch, dyaw, speed_gear="MEDIUM"):
        self.profiles.append(("rotate_rel", speed_gear))
        quaternion = rpy_to_quaternion(self.pose.rx + droll, self.pose.ry + dpitch, self.pose.rz + dyaw)
        self.pose = replace(
            self.pose,
            qw=quaternion[0],
            qx=quaternion[1],
            qy=quaternion[2],
            qz=quaternion[3],
        )
        return True


class FakePlacementMotion:
    """放置校正会话运动 fake：记录运动调用序列；jog_* 与 ascend/safe_ascend 同步改 robot 位姿。"""

    def __init__(self, robot: FakePlacementRobot):
        self._robot = robot
        self.calls: list[str] = []
        self.picks: list = []  # 抓取目标留痕（issue #637 教学轮 pick 高度断言用）

    async def move_to_source_observation(self):
        self.calls.append("source_obs")
        self._robot.pose = PLACEMENT_SOURCE_POSE
        return True

    async def move_to_target_observation(self):
        self.calls.append("target_obs")
        self._robot.pose = PLACEMENT_TARGET_POSE
        return True

    async def pick_block(self, target):
        self.calls.append("pick")
        self.picks.append(target)
        return True

    async def move_to_place_hover(self, pose):
        self.calls.append("hover")
        self._robot.pose = pose
        return True

    async def move_near_tray(self, pose):
        self.calls.append("approach")
        self._robot.pose = pose
        return True

    async def jog_translation(self, dx, dy, dz):
        self.calls.append("jog_t")
        pose = self._robot.pose
        self._robot.pose = pose.__class__(
            x=pose.x + dx,
            y=pose.y + dy,
            z=pose.z + dz,
            qw=pose.qw,
            qx=pose.qx,
            qy=pose.qy,
            qz=pose.qz,
        )
        return True

    async def jog_rotation(self, droll, dpitch, dyaw):
        self.calls.append("jog_r")
        pose = self._robot.pose
        qw, qx, qy, qz = rpy_to_quaternion(pose.rx + droll, pose.ry + dpitch, pose.rz + dyaw)
        self._robot.pose = pose.__class__(x=pose.x, y=pose.y, z=pose.z, qw=qw, qx=qx, qy=qy, qz=qz)
        return True

    async def ascend_after_release(self, pose):
        self.calls.append("ascend_after_release")
        self._robot.pose = pose
        return True

    async def safe_ascend(self, pose):
        self.calls.append("safe_ascend")
        self._robot.pose = pose
        return True


class FakePlacementMotionManager:
    def __init__(self, motion):
        self._motion = motion

    async def start_placement(self):
        return self._motion


class FakePlacementVision(VmHeightSeam):
    def __init__(
        self,
        *,
        block_found=True,
        tray_found=True,
        probe_ok=True,
        image_dir=None,
        table_touch_z=0.0,
    ):
        self.block_found = block_found
        self.tray_found = tray_found
        self.probe_ok = probe_ok
        self._image_dir = image_dir
        # #1397 高度组装支撑面：台面接触高度缺省 0.0（测试网格世界台面 z=0）；
        # 需要"台面缺失抛错"守卫场景的用例显式传 None（assemble_pick_target 单点抛错）
        self._table_touch_z = table_touch_z

    async def probe(self):
        return self.probe_ok

    def _image(self, name):
        if self._image_dir is None:
            return None
        path = self._image_dir / name
        path.write_bytes(b"\xff\xd8\xff\xd9")  # 最小 JPEG 骨架：证据复制只需可读文件
        return str(path)

    def _result(self, obj, image_name):
        return SimpleNamespace(
            selected=obj,
            candidates=[SimpleNamespace(excluded=False, selected=obj is not None, obj=obj, pixel={"u": 1, "v": 2})],
            selection_reason="first_available" if obj is not None else "not_found",
            image_path=self._image(image_name),
            plane=None,
            color_profile="calibrated",
            calibration_pose=None,
            capture_pose=None,
            displacement_xy_m=(0.0, 0.0),
        )

    async def find_block_detailed(self, color, pose, *, waypoint, layer=None):
        block = (
            BlockObject(x=0.30, y=0.10, z=0.05, angle=1.0, capture_pose=PLACEMENT_SOURCE_POSE, color=color)
            if self.block_found
            else None
        )
        return self._result(block, "block.jpg")

    async def find_tray_detailed(self, color, pose, *, waypoint, layer=None, purpose=None):
        tray = (
            TrayObject(x=0.50, y=-0.05, z=0.06, angle=0.5, capture_pose=PLACEMENT_TARGET_POSE, color=color)
            if self.tray_found
            else None
        )
        return self._result(tray, "tray.jpg")

    def table_plane_touch_z(self):
        return self._table_touch_z

    def build_pick_target(self, measurement, *, press_m):
        """高度组装复用生产单点（issue #637 → #1332 逐实例测量入参，#1397 支撑平面）。"""
        return assemble_pick_target(measurement, press_m=press_m, table_touch_z_m=self._table_touch_z)


class FakeRobotService:
    """运动动作目录测试的机械臂服务 fake：全方法只留痕调用元组（test_motion_flows 消费）。

    ``waypoint_pose`` 按注入点位表返回（缺省只含目标侧持块观察主位已示教——
    #1398 ``move_to_target_carry_observation`` 的未示教分支由用例注入空表或
    排除键触发）；其余运动方法只留痕。
    """

    def __init__(self, waypoints: dict | None = None) -> None:
        self.calls: list[tuple] = []
        if waypoints is None:
            waypoints = {WAYPOINT_CARRY_OBS: RobotPose(x=0.3, y=0.4, z=0.15, qw=1.0)}
        self._waypoints = dict(waypoints)

    def waypoint_pose(self, name):
        return self._waypoints.get(name)

    async def pick_at(self, target, speeds=None):
        self.calls.append(("pick_at", target, speeds))
        return True

    async def place_at(self, target, speeds=None, *, tray_key=None):
        self.calls.append(("place_at", target, speeds))
        return True

    async def goto_waypoint(self, name, speed_gear=None):
        self.calls.append(("goto_waypoint", name, speed_gear))
        return True

    async def go_home(self, speed_gear=None):
        self.calls.append(("go_home", speed_gear))
        return True

    async def move_to(self, pose, speed_gear=None):
        self.calls.append(("move_to", pose, speed_gear))
        return True

    async def move_line_to(self, pose, speed_gear=None):
        self.calls.append(("move_line_to", pose, speed_gear))
        return True

    async def move_rel(self, dx, dy, dz, speed_gear=None):
        self.calls.append(("move_rel", dx, dy, dz, speed_gear))
        return True

    async def rotate_rel(self, droll, dpitch, dyaw, speed_gear=None):
        self.calls.append(("rotate_rel", droll, dpitch, dyaw, speed_gear))
        return True

    async def reset(self, speed_gear=None):
        self.calls.append(("reset", speed_gear))
