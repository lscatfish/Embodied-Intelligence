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

业务范围外注入清除（本轮 bug 定位口径）：此前 fixture 注入了三类生产部署中
不存在的配置——①两主位「重示教」到世界真值推导的全可见宽位；②虚构两区子
观察点承接原示教位姿；③虚构 nadir 机位逐块做颜色档案双机位采样。三者分别
掩盖了真实示教位 FOV 覆盖缺口（原 #1854）、深查无第二观察点、复检归中机位
洗白超出档案余量（#1860）三个生产缺陷。现行口径：**只消费 runtime_config
真实配置**（主位 = 真机示教原值，观测站位 = 真实 observation_stations.json
副本——target 区挂真实 target_sub_1，source 区无子站位），颜色档案只从真实
主位帧采样（操作员只能框选可见对象，检不出即无档案，不补第二机位）。流程
在哪里失败，哪里就是真实业务缺口，如实记录。

预算口径：每测试独立 @pytest.mark.timeout(220)（硬顶即 pyproject）；单步抓放
~15~30s（test_finals 基线），6~7 步场景 90~210s，实测墙钟分段见 devlog。
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import sys
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import pytest_asyncio

from robot_protocol.colors import TRAY_COLORS_ZH, to_en, to_zh
from robot_protocol.pose import quaternion_angle_deg
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS
from simulator.world.entities import BlockState
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT
from simulator.world.spring import FLANGE_DOWN_QUATERNION
from simulator.world.world import SimWorld

# 本目录 / agent / speech / tests/simulator 入 sys.path（rig/step/speech testkit 符号）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

from calibration_replay import replay_bj1_calibration  # noqa: E402
from e2e_trace import E2ETraceWriter, image_fingerprint  # noqa: E402
from judge_actions import JudgeAction, apply_judge_action  # noqa: E402
from linked_rig_testkit import (  # noqa: E402
    BJ1_LAYOUT_FIXTURE_ROOT,
    load_layout_fixture,
    reanchor_layout_to_waypoints,
    start_linked_rig,
)
from render_testkit import webgl_available  # noqa: E402
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI  # noqa: E402
from test_bj1_layout_rig import default_runtime_config_root  # noqa: E402
from trace_recorder import TraceRecorder  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.registry import task2_factory  # noqa: E402
from embodied_agent.agent.tasks.assembly.prior import AssemblyPositionPriorBuilder  # noqa: E402
from embodied_agent.agent.tasks.assembly.report import summarize_steps  # noqa: E402
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore  # noqa: E402
from embodied_agent.agent.workspace import AssemblyWorkspace  # noqa: E402
from embodied_agent.ai.models import AssemblyTask  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.speech.client.announcer import Announcer  # noqa: E402
from embodied_agent.vision.opencv.color_profile import sample_color_region  # noqa: E402


def _source_cluster_center(world) -> tuple[float, float]:
    """源区台面块簇心（基系）——裁判搬块落点随活世界推导用。

    Block.x/y 是工作台局部系，基系一律经 ``world.block_pose`` 公开换算。
    """
    poses = [world.block_pose(b) for b in world.blocks]
    return (
        sum(p.x for p in poses) / len(poses),
        sum(p.y for p in poses) / len(poses),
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
    data = load_layout_fixture("bj1-3", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=True)
    # 重锚（布局平移到当前 runtime 示教 obs 视野下，组内相对位形保持档案原样）
    data = reanchor_layout_to_waypoints(data, rig.world, rig.waypoints)
    rig.world.apply_layout(data)
    rig.world.apply_block_heights({block.color: DEFAULT_BLOCK_HEIGHT for block in rig.world.blocks})


async def run_parsed_tasks(
    runner,
    tasks,
    *,
    motion,
    workspace,
    prior_builder,
    world: SimWorld | None = None,
    trace: E2ETraceWriter | None = None,
    judge: Mapping[int, Sequence[JudgeAction]] | None = None,
) -> tuple:
    """测试侧驱动（不进生产）：清局 → 开局建图 → 逐条 execute_one，收集 StepOutcome。

    建图步对齐 start() 生产前置（task.py 在拍照解析后调 ``_position_prior.build``；
    直驱跳过 start() 则须显式补——否则 tray_constellation 空，搜索恢复的
    resolve_recovery 恒 NO_PRIOR 中止）。建图走缺省 DEFAULT_TRAY_MAPPING_STATION
    （target_area_obs 主位，真机示教原值——主位不可见的槽建不了图，如实暴露）。

    trace（#1852）：给定时发射 JSONL 事件——收敛口径：只在 ``execute_one`` 步
    边界发射（内部不侵入），事件集 run_started/step_started/judge_move/
    step_finished/error/run_finished（内部相位事件 source_observed/pick/... 归
    后续细粒度接入，词表全集见 e2e_trace.EVENTS）；图像证据以路径 + sha256
    前 16 位随 step_finished 落盘。
    judge（#1852）：裁判动作按步序号映射 ``{seq: [action, ...]}``——该步
    execute_one 前按序执行（等价最小签名：扁平 Sequence 无法表达「步间」
    交错注入；两 trigger 值在直驱边界同点触发，枚举语义见 JudgeAction
    docstring；须同时传 world）。
    """
    workspace.reset_game()
    if trace is not None:
        await trace.emit("run_started", source="harness", payload={"steps": len(tasks)})
    await prior_builder.build(list(tasks), motion=motion)
    outcomes = []
    total = len(tasks)
    for task in tasks:
        if trace is not None:
            await trace.emit(
                "step_started",
                source=task.block_color,
                seq=task.seq,
                payload={"target_kind": task.target_kind, "target_color": task.target_color},
            )
        for action in (judge or {}).get(task.seq, ()):
            assert world is not None, "judge 动作须传 world（裁判写入世界公开接口）"
            assert trace is not None, "judge 动作须传 trace（裁判留痕是 #1852 契约）"
            await apply_judge_action(action, world=world, trace=trace)
        try:
            outcomes.append(await runner.execute_one(task, total, motion=motion))
        except BaseException as exc:
            if trace is not None:
                await trace.emit("error", source="harness", seq=task.seq, payload={"error": repr(exc)})
            # 诊断留痕（HaltRequired 等中止整卡的异常路径：outcome 未产出，
            # dump 已完成步后原样重抛；世界真值/全量日志由测试层失败诊断补）
            finished = "\n".join(
                f"seq={o.seq} {o.source_color}→{o.target_kind}:{o.target_color} {o.status} {o.reason}" for o in outcomes
            )
            print(f"[halt-diag] 中止于 seq={task.seq}\n=== 已完成步 ===\n{finished}")
            raise
        if trace is not None:
            outcome = outcomes[-1]
            images = [
                {"path": path, "fingerprint": await asyncio.to_thread(image_fingerprint, path)}
                for path in outcome.image_evidence
            ]
            await trace.emit(
                "step_finished",
                source=outcome.source_color,
                seq=outcome.seq,
                payload={
                    "status": outcome.status,
                    "reason": outcome.reason,
                    "target_kind": outcome.target_kind,
                    "target_color": outcome.target_color,
                    "recovery": outcome.recovery,
                    "images": images,
                },
            )
    if trace is not None:
        report = summarize_steps(total, tuple(outcomes))
        await trace.emit(
            "run_finished",
            source="harness",
            payload={
                "status": report.status.value,
                "completed": report.completed,
                "uncompleted": report.uncompleted,
            },
        )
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


def _prepare_scene(ns, scene: str) -> Path:
    """场景准备：独立证据目录（每场景 EvidenceStore 独立实例，报告互不污染）。"""
    scene_dir = ns.base_dir / scene
    ns.ctx.evidence = EvidenceStore(str(scene_dir / "evidence"))
    return scene_dir


async def _dump_outcome_summary(scene_dir: Path, outcomes: tuple, report, world) -> Path:
    """四件套序列化落盘（StepOutcome 序列 + 汇总 + 世界真值；#1852 trace 与人查消费）。

    文件写入经 to_thread（Standards 评审 P2-3：async 测试内同步盘 I/O 纪律）。
    """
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
                "slot": (slot.value if (slot := world.tray.slot_at(block.x, block.y)) is not None else None),
            }
            for block in world.blocks
        },
    }
    path = scene_dir / "outcome_summary.json"
    await asyncio.to_thread(path.write_text, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _assert_stack_truth(world, workspace) -> None:
    """叠放引擎真值断言（6+1/5+1 共用，Standards 评审 P2-2 收敛单一实现）：

    蓝在紫槽、青落槽 footprint 且贴蓝顶（底高差 = 块高 ±2mm、XY < 1mm）、
    workspace 承载占用（口径照 test_finals TestFinalsSingleStack）。
    """
    blocks = {to_zh(block.color.value): block for block in world.blocks}
    blue, cyan = blocks["蓝"], blocks["青"]
    assert blue.state is BlockState.IN_SLOT, "蓝未入槽"
    slot = world.tray.slot_at(blue.x, blue.y)
    assert slot is not None and slot.value == "purple", f"蓝槽位 {slot} ≠ 紫"
    assert world.tray.slot_at(cyan.x, cyan.y) is not None, "青未落在槽 footprint 内"
    assert abs((cyan.z - blue.z) - DEFAULT_BLOCK_HEIGHT) < 0.002, (
        f"青底高未贴蓝顶：底高差 {(cyan.z - blue.z) * 1000:.2f}mm（期望 {DEFAULT_BLOCK_HEIGHT * 1000:.0f}mm）"
    )
    assert math.hypot(cyan.x - blue.x, cyan.y - blue.y) < 0.001, "青蓝 XY 偏差超 1mm"
    assert workspace.is_support_occupied("蓝")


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
    # 抓放物理参数对齐业务默认（grip_press 0.004 / settle 0.5/1.5 / z_lower 0.0）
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
    # 观测站位消费真实 runtime 配置（生产 cli.py 同款口径：stations 文件 =
    # runtime_config/observation_stations.json；拷入 base_dir 防测试写盘污染真档）——
    # target 区挂真实 target_sub_1，source 区无子站位，虚构补位一律不再注入
    shutil.copyfile(runtime_config_root / "observation_stations.json", base_dir / "observation_stations.json")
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
    # 两主位保持 runtime 真机示教原值（不动），FOV 覆盖缺口由生产链路自行暴露
    assert rig.waypoints.get(TARGET_AREA_OBS) is not None, "runtime 主位示教缺失"
    assert rig.waypoints.get(SOURCE_AREA_OBS) is not None, "runtime 主位示教缺失"
    # 颜色档案部署参数：开局建图只采纳有颜色档案的颜色（position_prior_colors），
    # 现场经颜色标定页按观察位采样——测试侧同生产链从真实目标区主位帧采样
    # （sample_color_region 采样原语，检测轮廓代替操作员框选；操作员只能框到
    # 可见对象，主位检不出的槽即无档案，不补第二机位）
    await rig.robot_service.goto_waypoint(TARGET_AREA_OBS)
    wide_frame = await rig.vision.capture_task_card()
    wide_image = await asyncio.to_thread(cv2.imread, wide_frame)
    tray_colors_en = [to_en(color) for color in TRAY_COLORS_ZH]
    wide_detections = await asyncio.to_thread(rig.backend.detect_multi_sync, wide_frame, tray_colors_en, None)
    sampled_colors = []
    for color_en, (detections, _profile_state) in wide_detections.items():
        if not detections:
            continue  # 主位不可见的槽无档案——操作员现场同样采不到，如实空缺
        sample = sample_color_region(wide_image, contour=np.array(detections[0]["corners_px"], dtype=np.int32))
        rig.backend.color_profiles.add_sample(TARGET_AREA_OBS, color_en, sample)
        sampled_colors.append(color_en)
    try:
        yield SimpleNamespace(
            rig=rig,
            ctx=ctx,
            recorder=recorder,
            speech=speech,
            calibration=ns.calibration,
            base_dir=base_dir,
            sampled_colors=sampled_colors,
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
    # 站位配置 = runtime 真实档案原样消费（业务外注入已清除）：断言与 runtime 配置
    # 文件**逐位一致**（不硬编码子站位清单——2026-09-24 实机重示教新增 source_sub_1/
    # source_sub_2，硬编码即脆；主位在首位、子站位按配置顺序）
    configured_store = ObservationStationStore(ns.base_dir / "observation_stations.json")
    for area, zh_key in (("target", TARGET_AREA_OBS), ("source", SOURCE_AREA_OBS)):
        configured = [st.waypoint for st in configured_store.stations(area)]
        consumed = [st.waypoint for st in ns.ctx.stations.stations(area)]
        assert consumed == configured, f"{area} 搜索序 {consumed} ≠ runtime 配置 {configured}"
        assert consumed[0] == zh_key, f"{area} 主位不在首位: {consumed}"
    assert ns.rig.waypoints.get("target_sub_1") is not None, "runtime 备位航点 target_sub_1 缺失"
    # 颜色档案只覆盖主位可见色（操作员框选口径）：采样结果如实落 trace
    print(f"[trace] 主位颜色档案采样色集：{ns.sampled_colors}")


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
    try:
        outcomes = await run_parsed_tasks(
            runner,
            SIX_PLUS_ZERO,
            motion=motion,
            workspace=ns.ctx.workspace,
            prior_builder=_prior_builder(ns),
        )
    except BaseException as exc:
        _fail_with_diagnostics(
            ns,
            (),
            ns.rig.world,
            f"驱动异常中止：{exc!r}\n{traceback.format_exc()}",
        )
    report = summarize_steps(6, outcomes)
    summary_path = await _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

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
    blocks = {to_zh(block.color.value): block for block in ns.rig.world.blocks}
    for zh_color, zh_slot in expected_slot.items():
        block = blocks[zh_color]
        assert block.state is BlockState.IN_SLOT, f"{zh_color} 未入槽（{block.state.value}）"
        slot = ns.rig.world.tray.slot_at(block.x, block.y)
        assert slot is not None and slot.value == to_en(zh_slot).lower(), f"{zh_color} 槽位 {slot} ≠ {zh_slot}"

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
    try:
        outcomes = await run_parsed_tasks(
            runner,
            SIX_PLUS_ONE,
            motion=motion,
            workspace=ns.ctx.workspace,
            prior_builder=_prior_builder(ns),
        )
    except BaseException as exc:
        _fail_with_diagnostics(
            ns,
            (),
            ns.rig.world,
            f"驱动异常中止：{exc!r}\n{traceback.format_exc()}",
        )
    report = summarize_steps(7, outcomes)
    summary_path = await _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(
            ns,
            outcomes,
            ns.rig.world,
            f"6+1 存在未完成步（{[(o.seq, o.status, o.reason) for o in failed]}）；outcome_summary={summary_path}",
        )
    assert report.status.value == "completed"

    # 叠放真值 + 承载占用（dependency_seq 契约归 orchestrator 层，由 test_finals 锁定）
    _assert_stack_truth(ns.rig.world, ns.ctx.workspace)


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
    try:
        outcomes = await run_parsed_tasks(
            runner,
            FIVE_PLUS_ONE,
            motion=motion,
            workspace=ns.ctx.workspace,
            prior_builder=_prior_builder(ns),
        )
    except BaseException as exc:
        _fail_with_diagnostics(
            ns,
            (),
            ns.rig.world,
            f"驱动异常中止：{exc!r}\n{traceback.format_exc()}",
        )
    report = summarize_steps(6, outcomes)
    summary_path = await _dump_outcome_summary(scene_dir, outcomes, report, ns.rig.world)

    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(
            ns,
            outcomes,
            ns.rig.world,
            f"5+1 存在未完成步（{[(o.seq, o.status, o.reason) for o in failed]}）；outcome_summary={summary_path}",
        )
    assert report.status.value == "completed"

    _assert_stack_truth(ns.rig.world, ns.ctx.workspace)


# ─── #1852 裁判移动 + JSONL 追踪（judge_actions/e2e_trace 契约场景） ───

# 2 步小场景（与 bj1-3 重摆后世界自洽：两源块台面、两目标槽空置）
JUDGE_SCENARIO = (
    AssemblyTask(seq=1, block_color="蓝", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="青", target_kind="tray", target_color="橙"),
)

# 裁判动作位姿（工作台局部系，与 set_block_pose/set_tray_pose 同口径）：
# - 蓝（seq=1 源块）搬至源区 wide FOV 内空位：局部 (0.272, 0.118) → 基系
#   (−0.230, 0.100)，与邻块中心距 ≥ 半边长和 + 2mm。位姿经归中机位探针实测
#   「蓝域唯一检出」定稿——近距机位下工具头相机盒（0x2266aa 蓝色系）的镜面
#   高光在部分视角入蓝域成第二候选（源定位无 hint，select_unique_candidate
#   判 ambiguous → 精拍未检测到目标）；相邻候选 (0.33,0)/(0.252,0.018)/
#   (0.262,−0.03) 均踩中、本位姿干净；
# - 托盘小位移 (−5mm, −4mm)（yaw 不动，避免已入槽块的随动旋转耦合）；
# - 蓝 IN_SLOT 后再搬 → 应被安全校验拒绝
# 裁判动作位姿随活世界推导（老定值锚死 9/18 几何；真机挪桌重教 + 重锚后失效）：
# - 蓝块搬位 = 源区簇心 + 组内偏移（基 (+0.070, −0.030)，#1904 重调：原偏移
#   (+0.031,+0.021) 在 fixture 历次重排后落点距紫块中心仅 5~9mm（30mm 块体重叠，
#   蓝只剩一条可见边）——60°/低机位下靠边条面积侥幸检出，47.9°/0.45 机位下边条
#   低于检出面积门 → block_not_found。新偏移落净空位（最近块 50mm，帧内余量
#   447px），恢复「与邻块中心距 ≥ 半边长和+2mm」的原始设计意图；
# - 托盘小位移 = 当前盘位 + (−5mm, −4mm)（yaw 不动）。
_JUDGE_BLUE_OFFSET_BASE = (0.070, -0.030)
_JUDGE_TRAY_SHIFT_LOCAL = (-0.005, -0.004)


def _judge_blue_new_local(world) -> tuple[float, float, float]:
    wb = world.workbench
    c, s = math.cos(wb.yaw), math.sin(wb.yaw)
    cx, cy = _source_cluster_center(world)
    bx, by = cx + _JUDGE_BLUE_OFFSET_BASE[0], cy + _JUDGE_BLUE_OFFSET_BASE[1]
    lx = c * (bx - wb.x) + s * (by - wb.y)
    ly = -s * (bx - wb.x) + c * (by - wb.y)
    return (lx, ly, 0.4)


def _judge_tray_new_local(world) -> tuple[float, float, float]:
    return (world.tray.x + _JUDGE_TRAY_SHIFT_LOCAL[0], world.tray.y + _JUDGE_TRAY_SHIFT_LOCAL[1], world.tray.yaw)


_TRACE_FIELDS = (
    "schema_version",
    "run_id",
    "wall_time",
    "mono_ms",
    "event",
    "source",
    "seq",
    "phase",
    "layout",
    "payload",
)


def _load_trace_lines(path: Path) -> list[dict]:
    """读 JSONL 逐行解析（每行恰一 JSON 对象——解析失败即断言炸出）。"""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")
@pytest.mark.webgl_gpu
@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_judge_moves_and_trace(parsed_rig) -> None:
    """#1852：步间裁判移动（源块搬运/托盘小位移/IN_SLOT 拒绝）+ JSONL 追踪断言。"""
    ns = parsed_rig
    scene_dir = _prepare_scene(ns, "scene_judge")
    _reset_world_to_bj1_3(ns.rig)
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    trace = E2ETraceWriter(scene_dir / "trace.jsonl", run_id="judge-scenario", layout="bj1-3")
    # 期望位姿在裁判动作前冻结（派生函数读活世界，动作后读会跟着走）
    expected_blue_local = _judge_blue_new_local(ns.rig.world)
    expected_tray_local = _judge_tray_new_local(ns.rig.world)
    judge_map = {
        1: (JudgeAction("before_source_observation", "block", "blue", *expected_blue_local),),
        2: (
            JudgeAction("before_target_observation", "tray", None, *expected_tray_local),
            JudgeAction("before_source_observation", "block", "blue", *expected_blue_local),
        ),
    }
    try:
        outcomes = await run_parsed_tasks(
            runner,
            JUDGE_SCENARIO,
            motion=motion,
            workspace=ns.ctx.workspace,
            prior_builder=_prior_builder(ns),
            world=ns.rig.world,
            trace=trace,
            judge=judge_map,
        )
    except BaseException as exc:
        _fail_with_diagnostics(
            ns,
            (),
            ns.rig.world,
            f"驱动异常中止：{exc!r}\n{traceback.format_exc()}",
        )
    finally:
        await trace.close()

    # 两步全 completed + 引擎真值：源区观测消费新位置（搬运后蓝在新位姿被抓起，
    # 最终 IN_SLOT 黄槽）；托盘小位移后目标观测/放置仍成功（青 IN_SLOT 橙槽）
    failed = [o for o in outcomes if o.status != "completed"]
    assert not failed, f"裁判场景存在未完成步 {[(o.seq, o.status, o.reason) for o in failed]}"
    blocks = {to_zh(block.color.value): block for block in ns.rig.world.blocks}
    blue, cyan = blocks["蓝"], blocks["青"]
    assert blue.state is BlockState.IN_SLOT, "蓝未入槽"
    assert ns.rig.world.tray.slot_at(blue.x, blue.y).value == "yellow", "蓝不在黄槽"
    assert cyan.state is BlockState.IN_SLOT, "青未入槽"
    assert ns.rig.world.tray.slot_at(cyan.x, cyan.y).value == "orange", "青不在橙槽"
    assert abs(ns.rig.world.tray.x - expected_tray_local[0]) < 1e-9, "托盘未在小位移后位姿"

    # JSONL 契约：固定字段齐 / 事件序 / judge_move 可辨（无裁判运行无此事件）
    lines = _load_trace_lines(scene_dir / "trace.jsonl")
    assert lines, "JSONL 为空"
    for record in lines:
        assert set(_TRACE_FIELDS) <= set(record), f"固定字段缺失: {sorted(set(_TRACE_FIELDS) - set(record))}"
        assert record["schema_version"] == "1" and record["run_id"] == "judge-scenario" and record["layout"] == "bj1-3"
    events = [record["event"] for record in lines]
    assert events[0] == "run_started" and events[-1] == "run_finished", f"首尾事件异常: {events[0]}/{events[-1]}"
    assert events.count("step_started") == 2 and events.count("step_finished") == 2
    # 事件序：run_started → (step_started → judge_move* → step_finished)×2 → run_finished
    step_seqs = [record["seq"] for record in lines if record["event"] == "step_started"]
    assert step_seqs == [1, 2], f"step_started seq 非单调: {step_seqs}"
    assert lines[-1]["payload"]["status"] == "completed", "run_finished 未记 completed"
    # mono_ms 单调不减
    monos = [record["mono_ms"] for record in lines]
    assert all(a <= b for a, b in zip(monos, monos[1:])), "mono_ms 非单调"

    # judge_move 三动作：2 接受（truth_after）+ 1 拒绝（rejected 含原因）
    judge_moves = [record for record in lines if record["event"] == "judge_move"]
    assert len(judge_moves) == 6, f"judge_move 期望 6 行（3 动作 × 前/后），得到 {len(judge_moves)}"
    accepted = [r for r in judge_moves if "truth_after" in r["payload"]]
    rejected = [r for r in judge_moves if "rejected" in r["payload"]]
    assert len(accepted) == 2 and len(rejected) == 1, f"接受 {len(accepted)} / 拒绝 {len(rejected)} 异常"
    blue_move = next(r for r in accepted if r["payload"]["kind"] == "block")
    blue_after = next(b for b in blue_move["payload"]["truth_after"]["blocks"] if b["color"] == "blue")
    assert abs(blue_after["x"] - expected_blue_local[0]) < 1e-6, "蓝 truth_after 未落新位姿"
    tray_move = next(r for r in accepted if r["payload"]["kind"] == "tray")
    assert abs(tray_move["payload"]["truth_after"]["tray"]["x"] - expected_tray_local[0]) < 1e-6
    assert "in_slot" in rejected[0]["payload"]["rejected"], f"拒绝原因非 IN_SLOT: {rejected[0]['payload']['rejected']}"

    # 图像证据：路径 + sha256 前 16 位（二进制不入 JSONL）
    for record in lines:
        if record["event"] == "step_finished":
            assert record["payload"]["images"], f"seq={record['seq']} 无图像证据"
            for image in record["payload"]["images"]:
                assert len(image["fingerprint"]) == 16 and Path(image["path"]).is_file()
