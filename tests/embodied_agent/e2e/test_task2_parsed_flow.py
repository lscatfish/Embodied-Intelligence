# SPDX-License-Identifier: Apache-2.0
"""已解析任务直入任务二抓放 E2E：BJ1 场景 6+0 / 6+1 / 5+1（#1851）。

在 #1850（bj1 布局 fixture + runtime 航点）与 #1853（完整标定回放发布真实
模型 + 平面档案）之上，把「已解析装配指令」直入 `AssemblyTaskRunner.execute_one`
逐条执行（E2E 直驱不经 `start()`——拍照解析/复述/整卡报告 JSON 归 orchestrator
链路，本票以 StepOutcome 序列 + summarize_steps + SimWorld 真值为验收口径）。

fixture 链（session 级）：bj1_rig（启动 + 四挡 FAST）→ calibrated（#1853 标定
回放，发布真实模型/平面档案）→ parsed_rig（世界切 bj1-3 九块 + AgentContext
装配）。setup 墙钟归第一个消费测试（rig 冷启动 ~10s + 标定 ~30s），后续零 setup。

config 口径：四挡 FAST + 抓放仿真既定覆盖（grip/release settle=0、z_lower=0、
grip_press=0.010——照抄 test_task2_linked_flow/test_finals 抓放先例；「settle
不动」约束针对 #1853 标定触摸链，抓放链仿真无真空物理、settle 只作等待墙钟，
两先例均置 0）+ vision_backend/image_dir 对齐生产（真实模型解算消费）。

已知风险（#1854，主代理先告知不改数据）：bj1-3 绿/橙块在 source_area_obs 帧
内被边缘裁切、四角拟合检出 0——6+0 数据表 seq=2 用绿、seq=3 用橙作源块，生产
链路 VisualSearcher 视觉搜索应消化首拍失败；若实测仍失败按主代理口径「如实
失败不改数据表」，失败详情（步/门/日志/检测证据）写进交付报告裁决开 issue。

目标区补充站位（#1851 复验裁决，依据 #1854 评论
https://github.com/lscatfish/Embodied-Intelligence/issues/1854#issuecomment-5725878505）：
target_area_obs 单站位对托盘 row1 三槽（蓝/紫/绿）FOV 覆盖不足（实测贴帧底缘
裁切/出帧）——观测站位 schema 本就支持 sub_stations（ADR 0014「现场加站位不动
代码」），E2E 侧补「正对板心高位机位」= 假设现场配置正确（与 settle/速度覆盖
同性质），真机 row1 可见性归 #1854/#1825。站位经生产公开通道接入
（ObservationStationStore.add_sub_station 自动命名 target_sub_1——自动命名公式
是生产单一事实来源，不手写站位名/不直改 JSON）；位姿定值见 TARGET_WIDE_POSE
（VirtualCamera 生产投影验证六槽印刷四角完整落帧，投影断言在
test_calibration_replayed_and_published）。同性质部署参数一并补齐：开局建图
（run_parsed_tasks 显式步——直驱跳过 start() 须补，站位注入 wide；缺省主位
只建 row0 3/6 槽，row1 色搜索恢复恒 NO_PRIOR）与颜色档案（fixture 从 wide
站位真实帧经生产采样链 sample_color_region 生成，owner=target_area_obs——
建图只采纳有档案的颜色）；AssemblyWorkspace 接 log（生产装配同款，board_follow
裁决日志可诊断）。

**当前状态（wide/建图/档案接线后仍 3 failed，如实留档待裁决）**：seq=1/4/5
completed、row1 三槽（蓝/紫/绿）搜索闭环实证；剩余三个独立问题——①seq=2
row0 目标槽 + 同色块已放置场景：首拍消歧失败进搜索，搜索首站 target_area_obs
命中即早停（池 ≥3 即停），row0 三槽共线不可重建板位姿 → tray_pose_uncertain
（生产恢复链与部分可见首站的组合缺陷，src 层，测试侧无注入点）；②seq=3
#1854 source 侧橙源块裁切正式触发（源区单站位搜索 exhausted）；③seq=6 紫块
抓取序列异常深查「携带状态无法确认」halted。详见 #1851 交付报告。

预算口径：每测试独立 @pytest.mark.timeout(220)（硬顶即 pyproject）；单步抓放
~15~30s（test_finals 基线），6~7 步场景 90~210s，实测墙钟分段见 devlog。
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import sys
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import pytest_asyncio

from robot_protocol.colors import TRAY_COLORS_ZH, to_en
from robot_protocol.pose import RobotPose, quaternion_angle_deg
from robot_protocol.waypoint_names import TARGET_AREA_OBS
from simulator.render.camera import VirtualCamera
from simulator.world.entities import BlockState
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT
from simulator.world.spring import FLANGE_DOWN_QUATERNION

# 本目录 / agent / speech / tests/simulator 入 sys.path（rig/step/speech testkit 符号）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

from calibration_replay import replay_bj1_calibration  # noqa: E402
from linked_rig_testkit import load_layout_fixture, start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI  # noqa: E402
from test_bj1_layout_rig import default_runtime_config_root  # noqa: E402
from trace_recorder import TraceRecorder  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.registry import task2_factory  # noqa: E402
from embodied_agent.agent.tasks.assembly.prior import (  # noqa: E402
    AssemblyPositionPriorBuilder,
    MappingStation,
)
from embodied_agent.agent.tasks.assembly.report import summarize_steps  # noqa: E402
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore  # noqa: E402
from embodied_agent.agent.workspace import AssemblyWorkspace  # noqa: E402
from embodied_agent.ai.models import AssemblyTask  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.speech.client.announcer import Announcer  # noqa: E402
from embodied_agent.vision.opencv.color_profile import sample_color_region  # noqa: E402

# 布局 fixture 根（与 linked_rig_testkit 同目录推导；受版本控制数据，#1850）
_LAYOUT_FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sim_layouts"

# 目标区补充站位（#1851 复验裁决）：正对板心高位机位——光心 = 板心基系
# (−0.207, −0.174)（托盘局部 (0.2954, −0.1563) 经工作台反算），示教族姿态下
# 相机偏移 R 第一列 = 基 −Y → 法兰 y = 板心 + 0.10；z=0.35（60° HFOV 下 v 半宽
# 0.135/u 半宽 0.202，六槽印刷 footprint 含余量完整落帧，生产投影验算见
# test_calibration_replayed_and_published；姿态四元数 = runtime 示教族同值）
TARGET_WIDE_POSE = RobotPose(
    x=-0.207,
    y=-0.174 + 0.10,
    z=0.35,
    qw=0.0006080000746982858,
    qx=0.7069490868550632,
    qy=-0.7072640868937637,
    qz=-0.00036100004435210716,
)

# ─── 三组固定数据（issue 定稿，逐字照抄不许改，#1851） ───

SIX_PLUS_ZERO = (
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
    AssemblyTask(seq=3, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=4, block_color="蓝", target_kind="tray", target_color="紫"),
    AssemblyTask(seq=5, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=6, block_color="紫", target_kind="tray", target_color="绿"),
)
SIX_PLUS_ONE = (*SIX_PLUS_ZERO, AssemblyTask(seq=7, block_color="青", target_kind="block", target_color="蓝"))
FIVE_PLUS_ONE = (
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
    AssemblyTask(seq=3, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=4, block_color="蓝", target_kind="tray", target_color="紫"),
    AssemblyTask(seq=5, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=6, block_color="青", target_kind="block", target_color="蓝"),
)


def _reset_world_to_bj1_3(rig) -> None:
    """世界重摆为 bj1-3 九块布局（世界对象身份不变——服务端持有引用）。

    apply_layout 持有中拒绝（场景收尾无持块 ✓）；apply 后块 height 回退 edge
    （青/粉/棕 0.028），apply_block_heights 恢复等高 30mm（#1850 同口径）。
    """
    rig.world.apply_layout(load_layout_fixture("bj1-3", layout_root=_LAYOUT_FIXTURE_ROOT, nine_blocks=True))
    rig.world.apply_block_heights({block.color: DEFAULT_BLOCK_HEIGHT for block in rig.world.blocks})


async def run_parsed_tasks(runner, tasks, *, motion, workspace, prior_builder, mapping_stations=None) -> tuple:
    """测试侧驱动（不进生产）：清局 → 开局建图 → 逐条 execute_one，收集 StepOutcome。

    建图步对齐 start() 生产前置（task.py 在拍照解析后调 ``_position_prior.build``；
    直驱跳过 start() 则须显式补——否则 tray_constellation 空，搜索恢复的
    resolve_recovery 恒 NO_PRIOR 中止）。mapping_stations 注入 wide 站位
    （#1851 复验裁决：建图须在能看全板的站位做；缺省 DEFAULT_TRAY_MAPPING_STATION
    = target_area_obs，row1 三槽不可见只能建 3/6 槽）。
    """
    workspace.reset_game()
    await prior_builder.build(list(tasks), motion=motion, stations=mapping_stations)
    outcomes = []
    total = len(tasks)
    for task in tasks:
        try:
            outcomes.append(await runner.execute_one(task, total, motion=motion))
        except BaseException:
            # 诊断留痕（HaltRequired 等中止整卡的异常路径：outcome 未产出，
            # dump 已完成步后原样重抛；世界真值/全量日志由测试层失败诊断补）
            finished = "\n".join(
                f"seq={o.seq} {o.source_color}→{o.target_kind}:{o.target_color} {o.status} {o.reason}" for o in outcomes
            )
            print(f"[halt-diag] 中止于 seq={task.seq}\n=== 已完成步 ===\n{finished}")
            raise
    return tuple(outcomes)


def _prior_builder(ns):
    """开局建图器（公开深模块窄构造——runner 私有实例不可触，测试侧同参重建）。"""
    return AssemblyPositionPriorBuilder(
        robot=ns.ctx.robot,
        vision=ns.ctx.vision,
        workspace=ns.ctx.workspace,
        log=lambda action, message, level="info": ns.ctx.log("agent", action, message, level),
        cancel=ns.ctx.cancel,
    )


def _wide_mapping_station(ns):
    """建图站位 = 目标区补充站位（#1851 复验裁决）：wide 一帧看全六槽（缺省
    target_area_obs 只能建 row0 3/6 槽，row1 色搜索恢复恒 NO_PRIOR）。"""
    return (MappingStation(ns.wide_station, TARGET_AREA_OBS, "tray"),)


def _prepare_scene(ns, scene: str) -> Path:
    """场景准备：独立证据目录（每场景 EvidenceStore 独立实例，报告互不污染）。"""
    scene_dir = ns.base_dir / scene
    ns.ctx.evidence = EvidenceStore(str(scene_dir / "evidence"))
    return scene_dir


def _dump_outcome_summary(scene_dir: Path, outcomes: tuple, report, world) -> Path:
    """四件套序列化落盘（StepOutcome 序列 + 汇总 + 世界真值；#1852 trace 与人查消费）。"""
    scene_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "status": report.status.value,
        "card_total": report.card_total,
        "completed": report.completed,
        "uncompleted": report.uncompleted,
        "steps": [asdict(step) for step in outcomes],
        "world_truth": {
            block.color.value: {
                "x": block.x,
                "y": block.y,
                "z": block.z,
                "state": block.state.value,
                "slot": (world.tray.slot_at(block.x, block.y).value if world.tray.slot_at(block.x, block.y) else None),
            }
            for block in world.blocks
        },
    }
    path = scene_dir / "outcome_summary.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _fail_with_diagnostics(ns, outcomes: tuple, world, headline: str) -> None:
    """失败诊断（照 test_finals 模式）：dump recorder 全量 + outcomes + 世界真值。"""
    logs = [f"{module}.{action}: {data}" for module, action, data in ns.recorder.entries]
    steps = [
        f"seq={o.seq} {o.source_color}→{o.target_kind}:{o.target_color} status={o.status} reason={o.reason}"
        for o in outcomes
    ]
    truth = [f"{b.color.value:8s} x={b.x:.4f} y={b.y:.4f} z={b.z:.4f} state={b.state.value}" for b in world.blocks]
    pytest.fail(
        f"{headline}\n=== 步骤结果 ===\n"
        + "\n".join(steps)
        + "\n=== 世界真值 ===\n"
        + "\n".join(truth)
        + "\n=== 全量日志 ===\n"
        + "\n".join(logs)
    )


# ─── fixture 链（session 级：setup 墙钟归第一个消费测试） ───


@pytest.fixture(scope="session")
def runtime_config_root() -> Path:
    """主仓库 runtime_config/（薄包装——解析函数复用 #1850 单一实现）。"""
    root = default_runtime_config_root()
    if root is None:
        pytest.skip("主仓库 runtime_config/ 本地资产缺失（可经 EMBODIED_RUNTIME_CONFIG 指定；见 tests/AGENTS.md 登记）")
    return root


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def calibrated(tmp_path_factory, runtime_config_root: Path):
    """阶段 1：bj1 rig + #1853 完整标定回放 → 发布产物文件路径（rig 用毕即关）。

    与抓放阶段分用两个 rig：#1850 口径下 apply_layout 有块集一致性校验（九块
    存档只能应用于 nine_blocks=True 构造的世界），六块标定世界无法原地切九块
    布局、SimWorld 无块集切换公开接口——先后双 rig（单 rig 存活、全程公开接口）
    是不改 src 的唯一通路；标定产物经 CameraModelStore 持久化文件跨 rig 移植。
    """
    tmp = tmp_path_factory.mktemp("calib")
    rig = await start_linked_rig(tmp, layout_name="bj1", runtime_root=runtime_config_root)
    # 标定链 config（#1853 口径：四挡 FAST + vision_backend/image_dir 生产对齐；
    # settle 不动——标定触摸链语义）
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)
    try:
        recorder = TraceRecorder()
        calibration = await replay_bj1_calibration(rig, tmp_path=tmp, recorder=recorder)
        assert calibration.model_fingerprint, "标定回放未发布模型"
        assert calibration.point_count == 27
        stored = await asyncio.to_thread(rig.store.load)
        assert stored is not None and stored.plane_archives is not None
        yield SimpleNamespace(model_file=rig.store.path, calibration=calibration, calibration_recorder=recorder)
    finally:
        await rig.aclose()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def parsed_rig(calibrated, tmp_path_factory, runtime_config_root: Path):
    """阶段 2：bj1-3 九块 rig + 真实标定产物移植 + AgentContext（照 test_finals 装配）。

    rig 启动发布会写合成基线——启动后以发布文件覆盖 store 路径并显式
    backend.reload()（公开接口），抓放链消费真实模型/平面档案（reference_pose =
    示教姿态族，姿态守卫解除）。
    """
    ns = calibrated
    base_dir = tmp_path_factory.mktemp("parsed")
    rig = await start_linked_rig(base_dir, layout_name="bj1-3", runtime_root=runtime_config_root)
    # 抓放仿真既定覆盖（照抄 test_task2_linked_flow/test_finals；#1851 报告说明口径选择）
    rig.config.grip_settle_s = 0.0
    rig.config.release_settle_s = 0.0
    rig.config.z_lower_m = 0.0
    rig.config.grip_press_m = 0.010
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.speech_assets_dir = str(base_dir)
    # 真实模型解算消费：检测策略与证据目录对齐生产
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)
    # 标定产物移植（阶段 1 发布文件覆盖合成基线 + 显式重载）
    shutil.copyfile(ns.model_file, rig.store.path)
    rig.backend.reload()
    transplanted = await asyncio.to_thread(rig.store.load)
    assert transplanted is not None and transplanted.plane_archives is not None, "标定产物移植失败"
    assert transplanted.fingerprint == ns.calibration.plane_fingerprint, "移植指纹与发布指纹不一致"

    speech = FakeSpeechClient()
    recorder = TraceRecorder()
    ctx = AgentContext(
        config=rig.config,
        speech=speech,
        announcer=Announcer(speech),
        vision=rig.vision,
        robot=rig.robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(base_dir / "motion_assignments.json"),
            rig.robot_service,
        ),
        ai=MockAI(intent="task2", assembly_tasks=[]),  # 直驱不经 AI 解析，占位
        workspace=AssemblyWorkspace(
            FakeCompensation(),
            # 生产装配接 gui.logger（cli.py 同款）：board_follow 裁决/建图日志可诊断
            log=lambda domain, event, message: recorder.log(domain, event, message),
        ),
        evidence=EvidenceStore(str(base_dir / "evidence")),
        stations=ObservationStationStore(str(base_dir / "observation_stations.json")),
        gui=None,
        logger=recorder,
    )
    # 目标区补充站位接线（#1851 复验裁决，见模块 docstring）：生产公开通道——
    # add_sub_station 自动命名（单一事实来源）+ waypoints 示教；场景重摆不动它
    wide_name, wide_note = ctx.stations.add_sub_station("target", occupied_names=rig.waypoints.list_all())
    rig.waypoints.set(wide_name, TARGET_WIDE_POSE, note=wide_note)
    # 颜色档案部署参数补齐（#1851 复验裁决，与补站位同性质）：开局建图只采纳
    # 有颜色档案的颜色（position_prior_colors），现场经颜色标定页按观察位采样——
    # 测试侧同生产链从 wide 站位真实帧采样（sample_color_region 采样原语），档案
    # 写进 backend 公开 color_profiles（owner = target_area_obs，与主位同标定属主）
    await rig.robot_service.goto_waypoint(wide_name)
    wide_frame = await rig.vision.capture_task_card()
    wide_image = await asyncio.to_thread(cv2.imread, wide_frame)
    tray_colors_en = [to_en(color) for color in TRAY_COLORS_ZH]
    wide_detections = await asyncio.to_thread(rig.backend.detect_multi_sync, wide_frame, tray_colors_en, None)
    for color_en, (detections, _profile_state) in wide_detections.items():
        assert detections, f"wide 站位未检出 {color_en} 槽（颜色档案采样前提）"
        sample = sample_color_region(wide_image, contour=np.array(detections[0]["corners_px"], dtype=np.int32))
        rig.backend.color_profiles.add_sample(TARGET_AREA_OBS, color_en, sample)
    try:
        yield SimpleNamespace(
            rig=rig,
            ctx=ctx,
            recorder=recorder,
            speech=speech,
            calibration=ns.calibration,
            base_dir=base_dir,
            wide_station=wide_name,
        )
    finally:
        await ctx.announcer.close()


# ─── 四个测试（render_gpu 组内按定义序串行） ───


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")  # 真 GPU 出图测试同组串行（#926）
@pytest.mark.webgl_gpu  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_calibration_replayed_and_published(parsed_rig) -> None:
    """标定基线断言（承担 fixture 链 setup 墙钟：rig 冷启动 + 标定回放）。"""
    ns = parsed_rig
    calibration = ns.calibration
    assert calibration.point_count == 27
    assert calibration.model_fingerprint and calibration.plane_fingerprint
    stored = await asyncio.to_thread(ns.rig.store.load)
    assert stored is not None and stored.plane_archives is not None
    # 消费的是真实发布而非合成基线：reference_pose 为示教姿态族（与 FLANGE_DOWN
    # 夹角 ~90°，合成基线 reference = capture_home 的 FLANGE_DOWN）
    angle = quaternion_angle_deg(stored.model.reference_pose.quaternion, FLANGE_DOWN_QUATERNION)
    assert angle > 45.0, f"reference_pose 与 FLANGE_DOWN 夹角 {angle:.1f}°（疑似合成基线未丢弃）"
    # 补充站位可用性（#1851 复验裁决）：VirtualCamera 生产投影锁「六槽印刷矩形
    # （含对角 footprint）四角 + 中心完整落帧」——row1 三槽在 target_area_obs 不可见
    # 的 FOV 缺口由 wide 站位补齐，投影口径与 #1850 修正轴向一致（帧 v = 基 −X）。
    # 临时把工具头挪到 wide 位姿取外参（只读投影数学，不动引擎，用毕还原）
    assert ns.rig.waypoints.get(ns.wide_station) == TARGET_WIDE_POSE, "wide 站位示教丢失"
    assert ns.wide_station in [s.waypoint for s in ns.ctx.stations.stations("target")], "wide 站位未接入 target 搜索序"
    world = ns.rig.world
    original_flange = world.toolhead.flange
    world.toolhead.flange = TARGET_WIDE_POSE
    try:
        camera = VirtualCamera()
        wide_view = camera.view_from_toolhead(world.toolhead)
        wide_frame = camera.frame_from_world_snapshot(world.render_snapshot())
        projected = []
        for color, (local_x, local_y) in world.tray.slot_centers().items():
            base_x, base_y = world.table_to_base(local_x, local_y)
            half_diagonal = world.tray.slot_half * math.sqrt(2.0)
            points = [(base_x, base_y, 0.0065)] + [
                (base_x + half_diagonal * math.cos(t), base_y + half_diagonal * math.sin(t), 0.0065)
                for t in (0.0, math.pi / 2, math.pi, 3 * math.pi / 2)
            ]
            for point in points:
                pixel = camera.project(wide_view, point)
                assert pixel is not None, f"{color.value} 出投影锥"
                u, v = pixel
                assert 0 <= u <= wide_frame.width and 0 <= v <= wide_frame.height, (
                    f"{color.value} 槽印刷 ({point[0]:.3f}, {point[1]:.3f}) 投影 ({u:.0f}, {v:.0f}) 出帧"
                )
                projected.append(f"{color.value}:({u:.0f},{v:.0f})")
    finally:
        world.toolhead.flange = original_flange
    print(f"[trace] wide 站位六槽印刷投影四角+中心全落帧：{' '.join(projected)}")


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")
@pytest.mark.webgl_gpu
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_six_plus_zero_full_card(parsed_rig) -> None:
    """6+0 全入槽：六步 completed + 槽色逐一匹配 + 整卡 COMPLETED + workspace 占用。"""
    ns = parsed_rig
    scene_dir = _prepare_scene(ns, "scene_6plus0")
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    import traceback

    try:
        outcomes = await run_parsed_tasks(
            runner,
            SIX_PLUS_ZERO,
            motion=motion,
            workspace=ns.ctx.workspace,
            prior_builder=_prior_builder(ns),
            mapping_stations=_wide_mapping_station(ns),
        )
    except BaseException as exc:
        _fail_with_diagnostics(
            ns,
            (),
            ns.rig.world,
            f"驱动异常中止：{exc!r}\n{traceback.format_exc()}",
        )
    report = summarize_steps(6, outcomes)
    summary_path = _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(
            ns,
            outcomes,
            ns.rig.world,
            f"6+0 存在未完成步（{[(o.seq, o.status, o.reason) for o in failed]}）；outcome_summary={summary_path}",
        )
    assert report.status.value == "completed"

    # SimWorld 真值：六块 IN_SLOT 且槽色逐一匹配（数据表映射）
    expected_slot = {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"}
    blocks = {block.color.value: block for block in ns.rig.world.blocks}
    for zh_color, zh_slot in expected_slot.items():
        block = blocks[zh_color]
        assert block.state is BlockState.IN_SLOT, f"{zh_color} 未入槽（{block.state.value}）"
        slot = ns.rig.world.tray.slot_at(block.x, block.y)
        assert slot is not None and slot.value == zh_slot, f"{zh_color} 槽位 {slot} ≠ {zh_slot}"

    # workspace 占用口径 + 追加三色仍台面散块
    for zh_color, zh_slot in expected_slot.items():
        assert ns.ctx.workspace.placement_of(zh_color) == zh_slot
        assert ns.ctx.workspace.is_tray_occupied(zh_slot)
    for extra in ("青", "粉", "棕"):
        assert blocks[extra].state is BlockState.ON_TABLE, extra
        assert ns.ctx.workspace.placement_of(extra) is None

    # 视觉证据：每步至少一张定位/复检帧
    for step in outcomes:
        assert step.image_evidence, f"seq={step.seq} 无图像证据"


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")
@pytest.mark.webgl_gpu
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_six_plus_one_stack(parsed_rig) -> None:
    """6+1：六步入槽 + 青叠蓝全成功——叠放真值（底高差=块高、XY 亚毫米）+ dependency_seq。"""
    ns = parsed_rig
    scene_dir = _prepare_scene(ns, "scene_6plus1")
    _reset_world_to_bj1_3(ns.rig)
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    import traceback

    try:
        outcomes = await run_parsed_tasks(
            runner,
            SIX_PLUS_ONE,
            motion=motion,
            workspace=ns.ctx.workspace,
            prior_builder=_prior_builder(ns),
            mapping_stations=_wide_mapping_station(ns),
        )
    except BaseException as exc:
        _fail_with_diagnostics(
            ns,
            (),
            ns.rig.world,
            f"驱动异常中止：{exc!r}\n{traceback.format_exc()}",
        )
    report = summarize_steps(7, outcomes)
    summary_path = _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(
            ns,
            outcomes,
            ns.rig.world,
            f"6+1 存在未完成步（{[(o.seq, o.status, o.reason) for o in failed]}）；outcome_summary={summary_path}",
        )
    assert report.status.value == "completed"

    # 叠放真值（照 test_finals TestFinalsSingleStack 口径）：蓝在紫槽（seq=4），青承载蓝顶
    blocks = {block.color.value: block for block in ns.rig.world.blocks}
    blue, cyan = blocks["蓝"], blocks["青"]
    assert blue.state is BlockState.IN_SLOT, "蓝未入槽"
    slot = ns.rig.world.tray.slot_at(blue.x, blue.y)
    assert slot is not None and slot.value == "紫", f"蓝槽位 {slot} ≠ 紫"
    assert ns.rig.world.tray.slot_at(cyan.x, cyan.y) is not None, "青未落在槽 footprint 内"
    assert abs((cyan.z - blue.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
        f"青底高未贴蓝顶：底高差 {(cyan.z - blue.z) * 1000:.2f}mm（期望 {DEFAULT_BLOCK_HEIGHT * 1000:.0f}mm）"
    )
    assert math.hypot(cyan.x - blue.x, cyan.y - blue.y) < 0.001, "青蓝 XY 偏差超 1mm"

    # 叠放步契约：dependency_seq = 承载步（蓝入紫槽 = seq 4）
    stack_step = outcomes[6]
    assert stack_step.dependency_seq == 4, f"叠放步 dependency_seq={stack_step.dependency_seq} ≠ 4"
    assert ns.ctx.workspace.is_support_occupied("蓝")


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")
@pytest.mark.webgl_gpu
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_five_plus_one_stack(parsed_rig) -> None:
    """5+1：五步入槽 + 青叠蓝（seq=6，承载 seq=4）全成功，同 6+1 叠放口径。"""
    ns = parsed_rig
    scene_dir = _prepare_scene(ns, "scene_5plus1")
    _reset_world_to_bj1_3(ns.rig)
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    import traceback

    try:
        outcomes = await run_parsed_tasks(
            runner,
            FIVE_PLUS_ONE,
            motion=motion,
            workspace=ns.ctx.workspace,
            prior_builder=_prior_builder(ns),
            mapping_stations=_wide_mapping_station(ns),
        )
    except BaseException as exc:
        _fail_with_diagnostics(
            ns,
            (),
            ns.rig.world,
            f"驱动异常中止：{exc!r}\n{traceback.format_exc()}",
        )
    report = summarize_steps(6, outcomes)
    summary_path = _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(
            ns,
            outcomes,
            ns.rig.world,
            f"5+1 存在未完成步（{[(o.seq, o.status, o.reason) for o in failed]}）；outcome_summary={summary_path}",
        )
    assert report.status.value == "completed"

    blocks = {block.color.value: block for block in ns.rig.world.blocks}
    blue, cyan = blocks["蓝"], blocks["青"]
    assert blue.state is BlockState.IN_SLOT, "蓝未入槽"
    slot = ns.rig.world.tray.slot_at(blue.x, blue.y)
    assert slot is not None and slot.value == "紫", f"蓝槽位 {slot} ≠ 紫"
    assert ns.rig.world.tray.slot_at(cyan.x, cyan.y) is not None, "青未落在槽 footprint 内"
    assert abs((cyan.z - blue.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
        f"青底高未贴蓝顶：底高差 {(cyan.z - blue.z) * 1000:.2f}mm（期望 {DEFAULT_BLOCK_HEIGHT * 1000:.0f}mm）"
    )
    assert math.hypot(cyan.x - blue.x, cyan.y - blue.y) < 0.001, "青蓝 XY 偏差超 1mm"

    stack_step = outcomes[5]
    assert stack_step.dependency_seq == 4, f"叠放步 dependency_seq={stack_step.dependency_seq} ≠ 4"
    assert ns.ctx.workspace.is_support_occupied("蓝")
