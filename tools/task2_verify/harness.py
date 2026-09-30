# SPDX-License-Identifier: Apache-2.0
"""任务二验证 harness：实机数据 + Sim 全栈装配（自 tests/embodied_agent/e2e
test_task2_sim_chain.py 迁出转普通函数，2026-09-25 用户裁决脱离 pytest——
「不走测试环境」、按构造布局/状态跑全流程、如实暴露业务问题）。

基于真机 runtime_config（waypoints / observation_stations / camera_model）
结合 Sim 世界，用**真实业务管线**（AssemblyTaskRunner.execute_one + 视觉
检测/消歧/跨帧拼板/板位姿估计/抓放/复检全部生产实现）跑任务二 6 块装配闭环。
**只调用业务管线，不修改任何 src 代码，不加探针隐藏问题**——场景结果如实
断言，失败即场景 FAIL（记录后继续跑其余场景，汇总进报告）。

## 位置核对结论（2026-09-23，设计前置确认）

1. **相机 FOV**：实机 camera_model.json fx≈3458px → HFOV≈47.9°；sim 默认 60°。
   本链以实机 FOV 渲染（RenderState 同参），视野/可见性与真机一致。相机模型
   为真实标定回放产物（#1853 链），合成真值模型直发已作为业务外注入清除。
2. **sim mount**：simulator.yaml camera 实机反算安装（#1936）；重锚/相机
   落点依赖 sim mount，链路按 sim mount 自洽。
3. **实机数据异常（报告不修复）**：experience.json board_anchor 中 T_PURPLE
   与 T_BLUE 坐标完全相同（应 ≈(−0.2495,−0.2570)）——真机放置补偿数据 bug。
4. **waypoints 与托盘几何脱同步**：「挪桌重教」历史正常结果，由
   reanchor_layout_to_waypoints 处理。
5. **平面存档**：实机 slot_floor_touch_z/table 是实机基系法兰 Z（含台面高差）；
   sim 用 sim 自洽值，不可直用实机值。
6. **三自由度核对锚点**：槽心 2×3 网格 pitch 0.085；bj1-tg z=0.0663=板厚
   0.006+吸盘 0.06；bj1-tg-down-up z=0.0958=板+块高+吸盘。

## 断言口径（三自由度 xy/rz 准确性）

- 按场景期望 completed；六块终态 IN_SLOT 且槽色逐一匹配（无静默误放）。
- 块 xy vs 槽心（世界真值 slot_center → table_to_base）≤5mm。
- 块最终 rz vs 槽 rz ≤2°（mod 90，方块 4 重对称）。
- S4/S5：未完成步 reason ∈ 文档化诚实原因（ADR 0030）；任何「块落错槽」
  直接判失败。
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import sys
import time
import traceback
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from robot_protocol.colors import TRAY_COLORS_ZH, to_en, to_zh
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS
from simulator.render.camera import VirtualCamera
from simulator.world.entities import BLOCK_EDGE_BY_COLOR, SLOT_COLORS, BlockColor, BlockState
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT

# 本目录 / agent / speech testkit 入 sys.path（rig/step/speech 替身符号；
# tests/simulator 路径由 linked_rig_testkit 自举）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "embodied_agent" / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "embodied_agent" / "speech"))

from calibration_flow import run_calibration  # noqa: E402
from e2e_trace import E2ETraceWriter, image_fingerprint  # noqa: E402
from judge_actions import JudgeAction, apply_judge_action  # noqa: E402
from linked_rig_testkit import (  # noqa: E402
    BJ1_LAYOUT_FIXTURE_ROOT,
    TRAY_FLOOR_Z,
    load_layout_fixture,
    start_linked_rig,
)
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI  # noqa: E402
from trace_recorder import TraceRecorder  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.orchestrator import AgentOrchestrator  # noqa: E402
from embodied_agent.agent.registry import task2_factory  # noqa: E402
from embodied_agent.agent.tasks.assembly.prior import AssemblyPositionPriorBuilder  # noqa: E402
from embodied_agent.agent.tasks.assembly.report import summarize_steps  # noqa: E402
from embodied_agent.agent.tasks.base import HaltRequired  # noqa: E402
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore  # noqa: E402
from embodied_agent.agent.workspace import AssemblyWorkspace  # noqa: E402
from embodied_agent.ai.models import AssemblyTask  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.speech.client.announcer import Announcer  # noqa: E402
from embodied_agent.vision.opencv.color_profile import sample_color_region  # noqa: E402

# 六块同边长 30mm（#1421 单一数据源按色取）
BLOCK_EDGE = BLOCK_EDGE_BY_COLOR[BlockColor.RED]

# ─── 准确性容差（三自由度 xy/rz） ───
_POS_TOLERANCE_M = 0.005
_ANGLE_TOLERANCE_DEG = 2.0

# 六块散摆（工作台局部系偏移，相对源区 obs 相机落点；yaw=0 工作台下 = 基系偏移）：
# 2 行 × 3 列、间距 0.06m——48° FOV 下块顶四角完整落帧（余量 ≥15mm）
_BLOCK_SCATTER_OFFSETS: dict[BlockColor, tuple[float, float]] = {
    BlockColor.RED: (-0.06, 0.06),
    BlockColor.ORANGE: (0.0, 0.06),
    # 2026-09-30：黄从 (0.06,0.06) 角落挪 (0.06,0.0)——源区站位下吸盘（TCP 挂装
    # 横向偏移 104mm）垂入画面右下角落，恰遮黄块下缘 → 黄掩码被切、质心偏
    # (+6.9,+7.4)mm 超断言（[blkdbg] 全色打印定位，其余五色 ≤1.1mm）；挪右中
    # 位避让（真机同站位吸盘入画带相同，裁判散摆不会把块摆进该带）
    BlockColor.YELLOW: (0.06, 0.0),
    BlockColor.GREEN: (-0.06, -0.06),
    BlockColor.BLUE: (0.0, -0.06),
    BlockColor.PURPLE: (0.06, -0.06),
}

# 场景几何（基系偏移，生产 VirtualCamera 投影验证 @实机 FOV 47.9°）
_S3_TRAY_OFFSET = (-0.060, 0.120)  # 主位 4/6 槽、wide 全 6（2026-09-24 新示教位）
_S4_TRAY_OFFSET = (-0.150, 0.0)  # 主位 2/6 槽、wide 4/6（2026-09-24 新示教位）
_S5_DECOY_TRAY_LOCAL = (0.05, 0.13)  # S5 同色诱饵：板外、主位帧内

# 六步入槽卡（issue 定稿，逐字照抄不许改，#1851）
SIX_PLUS_ZERO = (
    AssemblyTask(seq=1, block_color="红", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="绿", target_kind="tray", target_color="红"),
    AssemblyTask(seq=3, block_color="橙", target_kind="tray", target_color="蓝"),
    AssemblyTask(seq=4, block_color="蓝", target_kind="tray", target_color="紫"),
    AssemblyTask(seq=5, block_color="黄", target_kind="tray", target_color="橙"),
    AssemblyTask(seq=6, block_color="紫", target_kind="tray", target_color="绿"),
)
# S5 五步卡（去 seq=6 紫→绿——紫块作同色诱饵不在源区）
S5_FIVE_STEPS = SIX_PLUS_ZERO[:5]


def _real_fov_deg(runtime_config_root: Path) -> float:
    """实机相机 HFOV：从 camera_model.json 焦距反推（实机 fx≈3458 → 47.9°）。"""
    model = json.loads((runtime_config_root / "calibration/camera_model.json").read_text(encoding="utf-8"))
    # 旧 schema（备份档）键 intrinsics_estimate；CameraModelStore.publish 新 schema 键 model.focal_px
    fx = model.get("intrinsics_estimate", {}).get("estimated_focal_px") or model["model"]["focal_px"]
    fov = 2.0 * math.degrees(math.atan((3072 / 2.0) / fx))
    assert 40.0 <= fov <= 80.0, f"实机 FOV {fov:.2f}° 超出 sim 可调范围 [40,80]°"
    return fov


# 场景 fixture 体系（用户裁决 2026-09-30）：每个场景独立一套 runtime（点位/相机
# 模型/颜色档案）与 sim_profiles（激活材质档案），随库受版本控制、互不影响——
# 想单独调某场景口径改它自己 fixtures/rigs/<场景>/ 即可；``_template`` 为共享
# 基准副本（进程内 rig 过渡期消费，黑盒化完成后随 rig 一起退役）
_RIGS_FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "rigs"
TEMPLATE_RIG = "_template"


def scene_runtime_root(scene: str) -> Path:
    return _RIGS_FIXTURE_ROOT / scene / "runtime"


def scene_sim_profiles_root(scene: str) -> Path:
    return _RIGS_FIXTURE_ROOT / scene / "sim_profiles"


def default_runtime_config_root(scene: str) -> Path | None:
    """runtime 根定位（按场景分体系）：``EMBODIED_RUNTIME_CONFIG`` 覆盖 →
    随库 ``fixtures/rigs/<场景>/runtime``（默认）。clone 即跑；实机调试经 env
    指向本地 runtime_config（各场景一并覆盖）。"""
    env = __import__("os").environ.get("EMBODIED_RUNTIME_CONFIG")
    if env:
        root = Path(env)
        return root if root.is_dir() else None
    root = scene_runtime_root(scene)
    return root if root.is_dir() else None


async def wait_until(predicate, *, timeout: float, interval: float = 0.2) -> None:
    """轮询等待条件成立（超时抛 TimeoutError；tests/conftest 同款语义的本地实现）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise TimeoutError(f"wait_until 超时（{timeout:.0f}s）")


# ─── 共享驱动件 ───


async def run_parsed_tasks(
    runner,
    tasks,
    *,
    motion,
    workspace,
    prior_builder,
    world,
    trace: E2ETraceWriter | None = None,
    judge: Mapping[int, Sequence[JudgeAction]] | None = None,
) -> tuple:
    """验证侧驱动（不进生产）：清局 → 开局建图 → 逐条 execute_one，收集 StepOutcome。

    建图步对齐 start() 生产前置（task.py 在拍照解析后调 ``_position_prior.build``；
    直驱跳过 start() 则须显式补——否则 tray_constellation 空，搜索恢复的
    resolve_recovery 恒 NO_PRIOR 中止）。
    """
    workspace.reset_game()
    if trace is not None:
        await trace.emit("run_started", source="harness", payload={"steps": len(tasks)})
    await prior_builder.build(motion=motion)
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
            assert trace is not None, "judge 动作须传 trace（裁判留痕是 #1852 契约）"
            await apply_judge_action(action, world=world, trace=trace)
        try:
            outcomes.append(await runner.execute_one(task, total, motion=motion))
        except BaseException as exc:
            if trace is not None:
                await trace.emit("error", source="harness", seq=task.seq, payload={"error": repr(exc)})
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
    """开局建图器（公开深模块窄构造——runner 私有实例不可触，验证侧同参重建）。"""
    return AssemblyPositionPriorBuilder(
        robot=ns.ctx.robot,
        vision=ns.ctx.vision,
        workspace=ns.ctx.workspace,
        log=lambda action, message, level="info": ns.ctx.log("agent", action, message, level),
        cancel=ns.ctx.cancel,
    )


def _fail_with_diagnostics(ns, outcomes: tuple, world, headline: str) -> None:
    """失败诊断：dump recorder 全量 + outcomes + 世界真值。"""
    logs = [f"{module}.{action}: {data}" for module, action, data in ns.recorder.entries]
    steps = [
        f"seq={o.seq} {o.source_color}→{o.target_kind}:{o.target_color} status={o.status} reason={o.reason}"
        for o in outcomes
    ]
    truth = [f"{b.color.value:8s} x={b.x:.4f} y={b.y:.4f} z={b.z:.4f} state={b.state.value}" for b in world.blocks]
    raise AssertionError(
        f"{headline}\n=== 步骤结果 ===\n"
        + "\n".join(steps)
        + "\n=== 世界真值 ===\n"
        + "\n".join(truth)
        + "\n=== 全量日志 ===\n"
        + "\n".join(logs)
    )


def _camera_xy(world, pose: RobotPose) -> tuple[float, float]:
    """观察位「相机落点」= 视轴与台面（z=0）交点（#1882 倾斜自洽同一数学）。"""
    view = VirtualCamera().view_from_toolhead(replace(world.toolhead, flange=pose))
    eye = view.center
    t = -eye[2] / view.rotation[2, 2]
    return (eye[0] + t * view.rotation[0, 2], eye[1] + t * view.rotation[1, 2])


def _waypoint_pose(ns, name: str) -> RobotPose:
    pose = ns.rig.waypoints.get(name)
    assert pose is not None, f"runtime 点位缺失: {name}"
    return pose


def _base_to_local(world, bx: float, by: float) -> tuple[float, float]:
    """基系 xy → 工作台局部系（工作台 yaw=0 下为纯平移；走公开 coords）。"""
    return world.base_to_table(bx, by)


def _slot_base_xy(world, color: BlockColor) -> tuple[float, float]:
    """槽心基系真值（工作台局部 slot_center → 基系）。"""
    lx, ly = world.tray.slot_center(color)
    return world.table_to_base(lx, ly)


def _tray_base_yaw_deg(world) -> float:
    """托盘基系朝向（度）：局部 yaw + 工作台 yaw。"""
    return math.degrees(world.table_yaw_to_base(world.tray.yaw))


# ─── rig 装配（原 session fixture 转普通构建函数） ───


async def build_chain_rig(runtime_root: Path, base_dir: Path) -> SimpleNamespace:
    """实机数据 rig：bj2 fixture + runtime waypoints 重锚 + 实机 FOV + 真实标定
    回放模型（基准 = runtime 示教族主观察位）+ 实机观察站位 + AgentContext + 颜色档案。

    模型基准用 runtime 示教族主位（而非 rig 默认 FLANGE_DOWN capture_home）：
    姿态守卫（限 1°）要求观测位姿与模型基准同族（#1853 同口径）。
    """
    base_dir.mkdir(parents=True, exist_ok=True)
    fov = _real_fov_deg(runtime_root)
    rig = await start_linked_rig(
        base_dir,
        layout_name="bj2",
        runtime_root=runtime_root,
        sim_profiles_root=scene_sim_profiles_root(TEMPLATE_RIG),
        fov_deg=fov,
    )

    # 抓放物理参数对齐真机 .env（GRIP_PRESS_M=0.009：下压余量是设计上的估高误差
    # 吸收带，#1935 根因，2026-09-25 实测）
    rig.config.grip_press_m = 0.009
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.speech_assets_dir = str(base_dir)
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)

    # 相机模型 = 真实标定回放产物（#1853 链）
    recorder = TraceRecorder()
    # 生产顺序（2026-09-29 用户裁决）：先颜色标定（采样档案）再单据标定——
    # locate 用刚采的档案而非默认阈值（bj2 重基线后默认窗对新渲染脱靶）
    ns = SimpleNamespace(rig=rig, recorder=recorder, base_dir=base_dir, fov_deg=fov)
    await _seed_profiles_from_truth(ns)
    await _sample_colors(ns)
    # 合成基线副本（store=None 兜底源）：任何后续场景标定发布被拒（store=None）
    # 会让全部消费模型的业务场景连锁塌方——main.py 场景后检查回拷（2026-09-30
    # 全量实测：cal 自检 blocked → 发布拒绝 → r2/f1 全灭）
    await asyncio.to_thread(shutil.copyfile, rig.store.path, base_dir / "synthetic_baseline.json")
    # 2026-09-30 重基线：重标口径（discard_model=False）——locate 有模型分支走
    # #1942 锚定对心（旧模型解算块心重贴 → 归中观察位），跳过无模型 3 点粗定位
    # 偏移帧：锚触正上首帧块像贴底缘（v≈2002，TCP 挂装物理必然，与块摆位无关
    # ——probe_anchor_pixel 实测）可检出，但粗定位 +5mm 偏移帧把块心推出画幅
    # （无模型路径实测必挂）；对心路径块像归中到主点后无边缘风险，锚 xy 回块
    # 心正上（e 消于源头），自检抓取 tip 距块心只剩解算偏差（<9.5mm 吸附窗）
    calibration = await run_calibration(rig, tmp_path=base_dir / "calib", recorder=recorder, discard_model=False)
    assert calibration["model_fingerprint"] and calibration["point_count"] == 27
    stored = await asyncio.to_thread(rig.store.load)
    assert stored is not None and stored.plane_archives is not None

    stations_file = base_dir / "observation_stations.json"
    await asyncio.to_thread(shutil.copyfile, runtime_root / "observation_stations.json", stations_file)
    stations = ObservationStationStore(str(stations_file))

    speech = FakeSpeechClient()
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
            log=lambda domain, event, message: recorder.log(domain, event, message),
        ),
        evidence=EvidenceStore(str(base_dir / "evidence")),
        stations=stations,
        gui=None,
        logger=recorder,
    )
    ns.ctx = ctx
    ns.speech = speech
    ns.stations_file = stations_file
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    # 散摆布局定型后补一轮引导+采样：散摆前静态布局部分色在源区主位出画
    # （黄 v≈2274）→ 主位档无该色窗；散摆后入主位视野但档已定型，find_block
    # 主位检出走默认窗 → 掩码质心偏 +6.8mm 超断言（2026-09-30 实测黄块，
    # 模型反算同像素偏差仅 0.7mm——非解算问题）。补采样后主位档建立，
    # 追加样本不破坏既有目标区档（槽检测已消费验证）
    await _seed_profiles_from_truth(ns)
    await _sample_colors(ns)
    return ns


# ─── 场景准备（生产公开写入口 set_block_pose/set_tray_pose，同裁判动作性质） ───


def reset_calib_scene(ns) -> None:
    """标定场景重置：bj2 原位形（青块回托盘板心），不散摆、托盘取 fixture 位
    （任务场景散摆会把锚块挪下板）。

    2026-09-30 重基线：fixture bj1→bj2 且不重锚——bj1 是 legacy 档案（与 9-27
    晨重标定点位脱节，重锚 delta ~1m 越界，chain rig 已弃用）；bj2 与
    fixtures/runtime（仿真口径）配套（testkit 装配同款跳过重锚——重锚会平移破坏
    对齐，linked_rig_testkit 装配段同口径）。"""
    world = ns.rig.world
    data = load_layout_fixture("bj2", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=True)
    world.apply_layout(data)
    world.apply_block_heights({block.color: DEFAULT_BLOCK_HEIGHT for block in world.blocks})
    world.step(10)


def _reset_scene(ns, *, tray_yaw_deg: float, block_rz_deg: dict[BlockColor, float] | None) -> None:
    """世界重摆：bj1 fixture 重锚（真机相对几何）+ 六块散摆（源区落点为中心，
    各色可配 rz）+ 托盘居中 yaw（场景值）。"""
    world = ns.rig.world
    reset_calib_scene(ns)

    src_pose = _waypoint_pose(ns, SOURCE_AREA_OBS)
    src_cam = _camera_xy(world, src_pose)
    rz_map = block_rz_deg or {color: 0.0 for color in SLOT_COLORS}
    for color in SLOT_COLORS:
        off = _BLOCK_SCATTER_OFFSETS[color]
        lx, ly = _base_to_local(world, src_cam[0] + off[0], src_cam[1] + off[1])
        block = next(b for b in world.blocks if b.color is color)
        world.set_block_pose(block, lx, ly, math.radians(rz_map[color]))
    world.step(10)

    tgt_pose = _waypoint_pose(ns, TARGET_AREA_OBS)
    tgt_cam = _camera_xy(world, tgt_pose)
    tx, ty = _base_to_local(world, tgt_cam[0], tgt_cam[1])
    world.set_tray_pose(tx, ty, math.radians(tray_yaw_deg))
    world.step(10)


def _tray_local_at(ns, offset_base: tuple[float, float], yaw_deg: float) -> tuple[float, float, float]:
    """场景托盘位（工作台局部系）：target obs 落点 + 基系偏移 + yaw。"""
    world = ns.rig.world
    tgt_pose = _waypoint_pose(ns, TARGET_AREA_OBS)
    tgt_cam = _camera_xy(world, tgt_pose)
    tx, ty = _base_to_local(world, tgt_cam[0] + offset_base[0], tgt_cam[1] + offset_base[1])
    return (tx, ty, math.radians(yaw_deg))


def _decoy_block_pose(ns) -> tuple[float, float, float]:
    """S5 同色诱饵块（紫）位：托盘局部 (0.10, 0.11) → 工作台局部系。"""
    world = ns.rig.world
    tgt_pose = _waypoint_pose(ns, TARGET_AREA_OBS)
    tgt_cam = _camera_xy(world, tgt_pose)
    bx, by = tgt_cam[0] + _S5_DECOY_TRAY_LOCAL[0], tgt_cam[1] + _S5_DECOY_TRAY_LOCAL[1]
    lx, ly = _base_to_local(world, bx, by)
    return (lx, ly, 0.0)


async def _seed_profiles_from_truth(ns) -> None:
    """色相族引导采色（2026-09-29 重基线）：按宽松 H 带全帧掩码取每色最大
    连通块、sample_color_region 加余量后落档案——不依赖默认阈值窗、不依赖相机
    模型投影（合成基线与渲染存在未解合参错位）。引导只认色相家族（光强/饱和度
    无关），每站位每色至多一个实体，最大块即该实体；精确窗由 _sample_colors 从
    真实检出轮廓再采。世界侧 fixture 构造（同 _poison_profile 性质）。"""
    import cv2 as _cv2
    import numpy as _np

    from embodied_agent.vision.opencv.color_profile import ColorSample, sample_color_region
    from robot_protocol.colors import TRAY_COLORS_ZH, to_en

    hue_bands = {
        "RED": ((0, 10), (170, 180)),
        "ORANGE": ((8, 22),),
        "YELLOW": ((20, 35),),
        "GREEN": ((46, 84),),
        "BLUE": ((98, 132),),
        "PURPLE": ((124, 155),),  # 上沿压在粉域 154 前——宽带曾采到粉块毒化紫窗
        "CYAN": ((76, 108),),
        "PINK": ((152, 178),),
        "BROWN": ((0, 16),),
    }
    rig = ns.rig

    async def _seed_station(waypoint: str) -> None:
        await rig.robot_service.goto_waypoint(waypoint)
        frame = await rig.vision.capture_task_card()
        image = await asyncio.to_thread(_cv2.imread, frame)
        hsv = await asyncio.to_thread(_cv2.cvtColor, image, _cv2.COLOR_BGR2HSV)
        for zh in TRAY_COLORS_ZH + ("青", "粉", "棕"):
            color_en = to_en(zh)
            mask = _np.zeros(hsv.shape[:2], dtype=_np.uint8)
            for lo, hi in hue_bands[color_en]:
                mask = _cv2.bitwise_or(mask, _cv2.inRange(hsv, (lo, 50, 25), (hi, 255, 255)))
            cnts, _ = await asyncio.to_thread(_cv2.findContours, mask, _cv2.RETR_EXTERNAL, _cv2.CHAIN_APPROX_SIMPLE)
            cnts = [c for c in cnts if _cv2.contourArea(c) > 3000]
            if not cnts:
                continue
            cnt = max(cnts, key=_cv2.contourArea)
            sample = sample_color_region(image, contour=cnt)
            # 紫/粉缝（实测源区紫块 H≈153、粉域 154+）非对称钳制：引导窗禁止
            # 跨缝——跨缝会让两色认领同一块、多色仲裁把真色判走
            h_lo, h_hi = max(0, sample.ranges[0]["H"][0] - 6), min(180, sample.ranges[0]["H"][1] + 6)
            if color_en == "PURPLE":
                h_hi = min(h_hi, 155)
            elif color_en == "PINK":
                h_lo = max(h_lo, 155)
            padded = [
                {
                    "H": (h_lo, h_hi),
                    "S": (max(0, rng["S"][0] - 25), min(255, rng["S"][1] + 25)),
                    "V": (max(0, rng["V"][0] - 25), min(255, rng["V"][1] + 25)),
                }
                for rng in sample.ranges
            ]
            rig.backend.color_profiles.add_sample(
                waypoint, color_en, ColorSample(ranges=padded, area=sample.area, median_hsv=sample.median_hsv)
            )

    for wp in (TARGET_AREA_OBS, "target_sub_1", SOURCE_AREA_OBS, "source_sub_1"):
        await _seed_station(wp)

    # 一次性对账（2026-09-29 活体对拍结论：活体≡模型 3px，rig≡模型+(280,-600)）：
    # 目标站位帧上 VirtualCamera 投影六槽 vs 渲染实测——平移若在投影数学侧
    # （世界→视图）则两者一致；若在页面侧则投影正确而实测偏移
    import cv2 as _c2
    import numpy as _np2

    from simulator.render.camera import VirtualCamera
    from simulator.world.entities import SLOT_COLORS as _SC

    await ns.rig.robot_service.goto_waypoint(TARGET_AREA_OBS)
    frame = await ns.rig.vision.capture_task_card()
    img = await asyncio.to_thread(_c2.imread, frame)
    hsv = await asyncio.to_thread(_c2.cvtColor, img, _c2.COLOR_BGR2HSV)
    world = ns.rig.world
    vcam = VirtualCamera(width=3072, height=2048, horizontal_fov_deg=ns.fov_deg)
    view = vcam.view_from_toolhead(world.toolhead)
    bands = {
        "红": ((0, 8), (172, 180)),
        "橙": ((11, 22),),
        "黄": ((22, 33),),
        "绿": ((50, 80),),
        "蓝": ((100, 130),),
        "紫": ((128, 155),),
    }
    for color in _SC:
        zh = {
            v: k
            for k, v in {
                "红": "red",
                "橙": "orange",
                "黄": "yellow",
                "绿": "green",
                "蓝": "blue",
                "紫": "purple",
            }.items()
        }[color.value]
        lx, ly = world.tray.slot_center(color)
        bx, by = world.table_to_base(lx, ly)
        proj = vcam.project(view, (bx, by, 0.0026))
        mask = _np2.zeros(hsv.shape[:2], dtype=_np2.uint8)
        for lo, hi in bands[zh]:
            mask |= _c2.inRange(hsv, (lo, 100, 40), (hi, 255, 255))
        cnts, _ = _c2.findContours(mask, _c2.RETR_EXTERNAL, _c2.CHAIN_APPROX_SIMPLE)
        big = [c for c in cnts if _c2.contourArea(c) > 5000]
        meas = "无"
        if big:
            mm = _c2.moments(max(big, key=_c2.contourArea))
            meas = (int(mm["m10"] / mm["m00"]), int(mm["m01"] / mm["m00"]))
        pu = f"({proj[0]:.0f},{proj[1]:.0f})" if proj else "None"
        print(f"[xcheck] {zh}: VirtualCamera投影 {pu} vs 渲染实测 {meas}")


async def _sample_colors(ns) -> None:
    """双站位采色（主位 + 子站位）：bj2 原生对齐布局下主位看不全托盘——生产
    现实如此（活体当晚靠 target_sub_1 补视野），每色在任一站位检出即采样。"""
    backend = ns.rig.backend

    async def _sample_area(main_wp: str, sub_wp: str, colors_zh, tag: str) -> None:
        hit_all = set()
        for wp in (main_wp, sub_wp):
            await ns.rig.robot_service.goto_waypoint(wp)
            frame = await ns.rig.vision.capture_task_card()
            image = await asyncio.to_thread(cv2.imread, frame)
            dets = await asyncio.to_thread(backend.detect_multi_sync, frame, [to_en(c) for c in colors_zh], wp)
            for color_en, (detections, _profile) in dets.items():
                if detections:
                    sample = sample_color_region(image, contour=np.array(detections[0]["corners_px"], dtype=np.int32))
                    backend.color_profiles.add_sample(wp, color_en, sample)
                    hit_all.add(color_en)
        missing = [to_en(c) for c in colors_zh if to_en(c) not in hit_all]
        assert not missing, f"{tag} 主位+子站位均未检出 {missing}（颜色采样前提）"

    await _sample_area(TARGET_AREA_OBS, "target_sub_1", TRAY_COLORS_ZH, "目标区")
    # 源区颜色按真值过滤：板上块（bj2 的绿=标定锚块）不在源区，不得进名单
    world = ns.rig.world
    plate = world.tray.plate
    import math as _math

    c, sn = _math.cos(world.tray.yaw), _math.sin(world.tray.yaw)
    src_zh = []
    for block in world.blocks:
        pose = world.block_pose(block)
        tx, ty = world.table_to_base(world.tray.x, world.tray.y)  # 托盘位是工作台局部系
        dx, dy = pose.x - tx, pose.y - ty
        lx, ly = c * dx + sn * dy, -sn * dx + c * dy
        if abs(lx) <= plate.half_x + 0.01 and abs(ly) <= plate.half_y + 0.01:
            continue  # 板上块（标定锚）
        src_zh.append(to_zh(block.color.value))
    await _sample_area(SOURCE_AREA_OBS, "source_sub_1", tuple(src_zh), "源区")


def _assert_slot_grid_truth(world) -> None:
    """世界真值自检：槽心 2×3 网格（列 85 / 行 75，托盘局部系恒成立，任意 yaw）。"""
    pitch_x, pitch_y = world.tray.pitch_x, world.tray.pitch_y
    c, s = math.cos(world.tray.yaw), math.sin(world.tray.yaw)
    for color in SLOT_COLORS:
        lx, ly = world.tray.slot_center(color)
        bx, by = world.table_to_base(lx, ly)
        back_x, back_y = world.base_to_table(bx, by)
        assert math.isclose(back_x, lx, abs_tol=1e-9) and math.isclose(back_y, ly, abs_tol=1e-9), "槽心 round-trip 失败"
        i = SLOT_COLORS.index(color)
        gx, gy = ((i % 3 - 1) * pitch_x, (i // 3 - 0.5) * pitch_y)
        dx, dy = lx - world.tray.x, ly - world.tray.y
        tlx, tly = c * dx + s * dy, -s * dx + c * dy
        assert math.isclose(tlx, gx, abs_tol=1e-9) and math.isclose(tly, gy, abs_tol=1e-9), (
            f"{color} 槽心网格不符（托盘局部 ({tlx:.6f},{tly:.6f}) ≠ ({gx:.6f},{gy:.6f})）"
        )


_HONEST_STEP_REASONS = frozenset(
    {
        "placement_failed",
        "block_not_found",
        "tray_not_found",
        "tray_pose_uncertain",
        "sequence_error_before_pick",
    }
)


def _assert_card_honest(ns, outcomes, world, tag: str) -> None:
    """卡级诚实契约（ADR 0030）：六步跑满、无业务停机、完成步三自由度精确、
    未完成步原因全部诚实（2026-09-24 起检测侧既有缺陷 #1923 下卡级不以
    「六块全成」为断言）。"""
    assert len(outcomes) == 6, f"{tag} 卡未跑满六步: {[(o.seq, o.status, o.reason) for o in outcomes]}"
    _assert_placed_accuracy(
        world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"}, only=_completed(outcomes)
    )
    failed = [o for o in outcomes if o.status != "completed"]
    for outcome in failed:
        assert outcome.reason in _HONEST_STEP_REASONS, (
            f"{tag} seq={outcome.seq} {outcome.source_color}→{outcome.target_color} "
            f"原因 {outcome.reason} 不在诚实集合 {sorted(_HONEST_STEP_REASONS)}"
        )
    if failed:
        print(f"[trace] {tag} 未完成步（诚实）: {[(o.seq, o.status, o.reason) for o in failed]}")


def _assert_placed_accuracy(world, expected_slot: dict[str, str], *, only: set[str] | None = None) -> None:
    """已入槽块的三自由度准确性：IN_SLOT + 槽色匹配 + xy vs 槽心 ≤5mm +
    最终 rz vs 槽 rz ≤2°（mod 90 折叠）。"""
    tray_base_yaw = _tray_base_yaw_deg(world)
    for zh_color, zh_slot in expected_slot.items():
        if only is not None and zh_color not in only:
            continue
        block = next(b for b in world.blocks if to_zh(b.color.value) == zh_color)
        assert block.state is BlockState.IN_SLOT, (
            f"{zh_color} 未入槽（{block.state.value}，块位 ({block.x * 1000:.1f},{block.y * 1000:.1f})mm）"
        )
        slot = world.tray.slot_at(block.x, block.y)
        assert slot is not None and to_zh(slot.value) == zh_slot, f"{zh_color} 槽位 {slot} ≠ {zh_slot}"
        slot_color = next(c for c in SLOT_COLORS if to_zh(c.value) == zh_slot)
        sx, sy = _slot_base_xy(world, slot_color)
        pose3d = world.block_pose(block)
        assert math.hypot(pose3d.x - sx, pose3d.y - sy) <= _POS_TOLERANCE_M, (
            f"{zh_color} xy 偏差 {math.hypot(pose3d.x - sx, pose3d.y - sy) * 1000:.2f}mm > {_POS_TOLERANCE_M * 1000:.0f}mm"
        )
        block_base_yaw = math.degrees(pose3d.rz)
        diff = (block_base_yaw - tray_base_yaw) % 90.0
        deviation = min(diff, 90.0 - diff)
        assert deviation <= _ANGLE_TOLERANCE_DEG, (
            f"{zh_color} rz 偏差 {deviation:.2f}° > {_ANGLE_TOLERANCE_DEG:.0f}°（块 {block_base_yaw:.2f}° vs 槽 {tray_base_yaw:.2f}°）"
        )


async def _assert_slot_detection_async(ns) -> None:
    """检测精度（挂载点位 + 相机模型）：主位逐色 find_tray 检出槽位 xy/角度 vs 世界真值。"""
    world = ns.rig.world
    await ns.rig.robot_service.goto_waypoint(TARGET_AREA_OBS)
    pose = await ns.rig.robot_service.get_pose()
    for color in SLOT_COLORS:
        zh = to_zh(color.value)
        slot_x, slot_y = _slot_base_xy(world, color)
        tray = await ns.ctx.vision.find_tray(zh, pose, waypoint=TARGET_AREA_OBS)
        assert tray is not None, f"{zh} 槽未检出（主位检测精度）"
        assert math.hypot(tray.x - slot_x, tray.y - slot_y) <= _POS_TOLERANCE_M, (
            f"{zh} 槽检出 xy 偏差 {math.hypot(tray.x - slot_x, tray.y - slot_y) * 1000:.2f}mm"
        )
        deviation = abs((tray.angle + 180.0) % 360.0 - 180.0)
        assert deviation <= _ANGLE_TOLERANCE_DEG, f"{zh} 槽检出角 {tray.angle:.2f}° ≠ 0（yaw=0 基线）"


async def _assert_block_detection_async(ns) -> None:
    """检测精度（挂载点位 + 相机模型）：源位逐色 find_block 检出块位 xy vs 世界真值。"""
    world = ns.rig.world
    await ns.rig.robot_service.goto_waypoint(SOURCE_AREA_OBS)
    pose = await ns.rig.robot_service.get_pose()
    for color in SLOT_COLORS:
        zh = to_zh(color.value)
        truth = world.block_pose(next(b for b in world.blocks if b.color is color))
        block = await ns.ctx.vision.find_block(zh, pose, waypoint=SOURCE_AREA_OBS)
        assert block is not None, f"{zh} 块未检出（源位检测精度）"
        assert math.hypot(block.x - truth.x, block.y - truth.y) <= _POS_TOLERANCE_M, (
            f"{zh} 块检出 xy 偏差 {math.hypot(block.x - truth.x, block.y - truth.y) * 1000:.2f}mm"
        )


# ─── 卡驱动 ───


async def run_card(ns, scene_name: str, tasks, *, judge=None) -> tuple:
    """清局 → 开局建图 → 逐条 execute_one（生产编排）；产出 (outcomes, report)。
    trace/evidence 落 ns.base_dir/<scene_name>/。"""
    scene_dir = ns.base_dir / scene_name
    original_evidence = ns.ctx.evidence
    ns.ctx.evidence = EvidenceStore(str(scene_dir / "evidence"))
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    trace = E2ETraceWriter(scene_dir / "trace.jsonl", run_id=scene_name, layout="bj1")
    try:
        outcomes = await run_parsed_tasks(
            runner,
            tasks,
            motion=motion,
            workspace=ns.ctx.workspace,
            prior_builder=_prior_builder(ns),
            world=ns.rig.world,
            trace=trace,
            judge=judge,
        )
    except BaseException as exc:
        world = ns.rig.world
        truth = "\n".join(
            f"{b.color.value:8s} x={b.x:.4f} y={b.y:.4f} z={b.z:.4f} yaw={math.degrees(b.yaw):.2f}° state={b.state.value}"
            for b in world.blocks
        )
        print(
            f"[halt-diag] 世界真值:\n{truth}\n"
            f"[halt-diag] 工作台=({world.workbench.x:.4f},{world.workbench.y:.4f}) yaw={math.degrees(world.workbench.yaw):.2f}° "
            f"托盘=({world.tray.x:.4f},{world.tray.y:.4f}) yaw={math.degrees(world.tray.yaw):.2f}°"
        )
        images = getattr(exc, "outcome", None) and getattr(exc.outcome, "image_paths", ())
        if images:
            print(f"[halt-diag] 证据图像: {list(images)}")
        _fail_with_diagnostics(ns, (), ns.rig.world, f"驱动异常中止：{exc!r}\n{traceback.format_exc()}")
    finally:
        await trace.close()
        ns.ctx.evidence = original_evidence  # 场景隔离：共享 ns 下不带走证据目录（F1 同 rig 复跑实测）
    report = summarize_steps(len(tasks), outcomes)
    summary = {
        "status": report.status.value,
        "completed": report.completed,
        "uncompleted": report.uncompleted,
        "steps": [
            {"seq": o.seq, "source": o.source_color, "target": o.target_color, "status": o.status, "reason": o.reason}
            for o in outcomes
        ],
        "world_truth": {
            block.color.value: {"x": block.x, "y": block.y, "z": block.z, "state": block.state.value}
            for block in ns.rig.world.blocks
        },
    }
    (scene_dir / "outcome_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return outcomes, report


def _completed(outcomes) -> dict[str, str]:
    """完成的步 → {源块中文色: 目标槽中文色}。"""
    return {o.source_color: o.target_color for o in outcomes if o.status == "completed"}


async def run_card_partial(ns, scene_name: str, tasks, *, judge=None) -> tuple[tuple, object | None]:
    """逐步执行直到中止（诚实 halted 场景）：捕获 HaltRequired 返回部分结果不断卡。"""
    scene_dir = ns.base_dir / scene_name
    original_evidence = ns.ctx.evidence
    ns.ctx.evidence = EvidenceStore(str(scene_dir / "evidence"))
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    trace = E2ETraceWriter(scene_dir / "trace.jsonl", run_id=scene_name, layout="bj1")
    ns.ctx.workspace.reset_game()
    await _prior_builder(ns).build(motion=motion)
    outcomes = []
    halted = None
    try:
        for task in tasks:
            for action in (judge or {}).get(task.seq, ()):
                await apply_judge_action(action, world=ns.rig.world, trace=trace)
            try:
                outcomes.append(await runner.execute_one(task, len(tasks), motion=motion))
            except HaltRequired as exc:
                halted = (task.seq, task.block_color, task.target_color, exc)
                break
    finally:
        await trace.close()
        ns.ctx.evidence = original_evidence  # 场景隔离：同 run_card
    return tuple(outcomes), halted


# ─── 可见性几何锁（生产 VirtualCamera 投影断言，场景配置偏差即红） ───


def _block_top_frame_margins(ns, station_waypoint: str, tray_local: tuple[float, float, float]) -> dict[str, float]:
    """各槽「若已放块」块顶四角在指定观察位的帧缘余量（px，负值=出帧）。"""
    world = ns.rig.world
    pose = _waypoint_pose(ns, station_waypoint)
    cam = VirtualCamera(horizontal_fov_deg=ns.fov_deg)
    view = cam.view_from_toolhead(replace(world.toolhead, flange=pose))
    top_z = world.tray.plate.thickness + 0.0005 + DEFAULT_BLOCK_HEIGHT
    half = BLOCK_EDGE / 2.0
    c, s = math.cos(tray_local[2]), math.sin(tray_local[2])
    margins: dict[str, float] = {}
    for color in SLOT_COLORS:
        bx, by = _slot_base_at(world, tray_local, color)
        margin = math.inf
        for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half)):
            wx = bx + c * dx - s * dy
            wy = by + s * dx + c * dy
            pixel = cam.project(view, (wx, wy, top_z))
            if pixel is None:
                margin = -math.inf
                break
            margin = min(margin, pixel[0], 3072 - pixel[0], pixel[1], 2048 - pixel[1])
        margins[color.value] = margin
    return margins


def _slot_base_at(world, tray_local: tuple[float, float, float], color: BlockColor) -> tuple[float, float]:
    """任意托盘位姿（工作台局部系 x/y/yaw）下槽心基系坐标。"""
    i = SLOT_COLORS.index(color)
    pitch_x, pitch_y = world.tray.pitch_x, world.tray.pitch_y
    lx, ly = ((i % 3 - 1) * pitch_x, (0.5 - i // 3) * pitch_y)
    c, s = math.cos(tray_local[2]), math.sin(tray_local[2])
    rx, ry = c * lx - s * ly, s * lx + c * ly
    return world.table_to_base(tray_local[0] + rx, tray_local[1] + ry)


def _visible_slot_colors(ns, station_waypoint: str, tray_local: tuple[float, float, float]) -> list[str]:
    """给定观察位（真实挂载点位）下托盘槽色块可见集合（四角投影全在帧内且 ≥5px）。"""
    world = ns.rig.world
    pose = _waypoint_pose(ns, station_waypoint)
    cam = VirtualCamera(horizontal_fov_deg=ns.fov_deg)
    view = cam.view_from_toolhead(replace(world.toolhead, flange=pose))
    c, s = math.cos(tray_local[2]), math.sin(tray_local[2])
    half = world.tray.slot_half
    margin = 5.0
    visible = []
    for color in SLOT_COLORS:
        bx, by = _slot_base_at(world, tray_local, color)
        ok = True
        for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half)):
            wx = bx + c * dx - s * dy
            wy = by + s * dx + c * dy
            pixel = cam.project(view, (wx, wy, TRAY_FLOOR_Z))
            if pixel is None or not (margin <= pixel[0] <= 3072 - margin and margin <= pixel[1] <= 2048 - margin):
                ok = False
                break
        if ok:
            visible.append(color.value)
    return visible


def _block_corners_visible(ns, station_waypoint: str, base_xy: tuple[float, float], yaw_deg: float) -> bool:
    """台面方块顶四角投影是否完整落帧（≥5px 余量）——源区「合理可见性」契约用。"""
    world = ns.rig.world
    pose = _waypoint_pose(ns, station_waypoint)
    cam = VirtualCamera(horizontal_fov_deg=ns.fov_deg)
    view = cam.view_from_toolhead(replace(world.toolhead, flange=pose))
    half = BLOCK_EDGE / 2.0
    c, s = math.cos(math.radians(yaw_deg)), math.sin(math.radians(yaw_deg))
    for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half)):
        wx, wy = base_xy[0] + c * dx - s * dy, base_xy[1] + s * dx + c * dy
        pixel = cam.project(view, (wx, wy, DEFAULT_BLOCK_HEIGHT))
        if pixel is None or not (5.0 <= pixel[0] <= 3072 - 5.0 and 5.0 <= pixel[1] <= 2048 - 5.0):
            return False
    return True


def _assert_partial_visibility(
    ns, tray_local: tuple[float, float, float], *, expected_main: int, expected_wide: int
) -> None:
    """锁死场景可见槽数（色块四角投影）：主位/wide 位——场景几何契约。"""
    main_visible = _visible_slot_colors(ns, TARGET_AREA_OBS, tray_local)
    wide_visible = _visible_slot_colors(ns, "target_sub_1", tray_local)
    assert len(main_visible) == expected_main, (
        f"主位可见槽数 {len(main_visible)}（{main_visible}）≠ 期望 {expected_main}——场景几何契约破坏"
    )
    assert len(wide_visible) == expected_wide, (
        f"wide 位可见槽数 {len(wide_visible)}（{wide_visible}）≠ 期望 {expected_wide}——场景几何契约破坏"
    )


# ═══ 总决赛 rig（九块 + orchestrator 全链） ═══

# 单叠放 1+1 指令（issue #1819）：蓝入黄槽 + 青叠蓝
ASSEMBLY_1_1 = (
    AssemblyTask(seq=1, block_color="蓝", target_kind="tray", target_color="黄"),
    AssemblyTask(seq=2, block_color="青", target_kind="block", target_color="蓝"),
)

_COMPLETION_TIMEOUT_S = 200.0

# 九块散摆（3×3、间距 0.06m，源区 obs 相机落点为中心）
_BLOCK_SCATTER_OFFSETS_NINE: dict[BlockColor, tuple[float, float]] = {
    **_BLOCK_SCATTER_OFFSETS,
    BlockColor.CYAN: (-0.12, 0.0),
    BlockColor.PINK: (0.12, 0.0),
    BlockColor.BROWN: (0.0, 0.0),
}


def _reset_scene_nine(ns) -> None:
    """世界重摆：bj2 布局基准 + 九块紧凑散摆 + 托盘居中 + 任务卡搬离主位帧
    （卡片印刷含六色方格，在帧内会被误认槽色——2026-09-25 首跑实测）。

    2026-09-30 重基线：fixture bj1-3→bj2 且不重锚（bj1 系 legacy 档案与
    fixtures/runtime 点位脱节，重锚越界——reset_calib_scene 同口径）。"""
    world = ns.rig.world
    data = load_layout_fixture("bj2", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=True)
    world.apply_layout(data)
    world.apply_block_heights({block.color: DEFAULT_BLOCK_HEIGHT for block in world.blocks})
    for card, (cx, cy) in zip(world.task_cards, ((0.42, 0.42), (0.42, 0.30)), strict=False):
        card.x, card.y = cx, cy
    src_pose = _waypoint_pose(ns, SOURCE_AREA_OBS)
    src_cam = _camera_xy(world, src_pose)
    for color, off in _BLOCK_SCATTER_OFFSETS_NINE.items():
        lx, ly = _base_to_local(world, src_cam[0] + off[0], src_cam[1] + off[1])
        block = next(b for b in world.blocks if b.color is color)
        world.set_block_pose(block, lx, ly, 0.0)
    world.step(10)
    tgt_pose = _waypoint_pose(ns, TARGET_AREA_OBS)
    tgt_cam = _camera_xy(world, tgt_pose)
    tx, ty = _base_to_local(world, tgt_cam[0], tgt_cam[1])
    world.set_tray_pose(tx, ty, 0.0)
    world.step(10)


async def _sample_colors_nine(ns) -> None:
    """颜色档案：源区主位九色（青/粉/棕含）+ 目标区主位六槽色。"""
    backend = ns.rig.backend
    await ns.rig.robot_service.goto_waypoint(SOURCE_AREA_OBS)
    frame = await ns.rig.vision.capture_task_card()
    image = await asyncio.to_thread(cv2.imread, frame)
    source_colors = [*(to_en(c) for c in TRAY_COLORS_ZH), "CYAN", "PINK", "BROWN"]
    dets = await asyncio.to_thread(backend.detect_multi_sync, frame, source_colors, None)
    for color_en, (detections, _profile) in dets.items():
        if not detections:
            continue  # 主位不可见即无档案——操作员现场同样采不到，如实空缺
        sample = sample_color_region(image, contour=np.array(detections[0]["corners_px"], dtype=np.int32))
        backend.color_profiles.add_sample(SOURCE_AREA_OBS, color_en, sample)
    await ns.rig.robot_service.goto_waypoint(TARGET_AREA_OBS)
    frame = await ns.rig.vision.capture_task_card()
    image = await asyncio.to_thread(cv2.imread, frame)
    tray_dets = await asyncio.to_thread(backend.detect_multi_sync, frame, [to_en(c) for c in TRAY_COLORS_ZH], None)
    for color_en, (detections, _profile) in tray_dets.items():
        if not detections:
            continue
        sample = sample_color_region(image, contour=np.array(detections[0]["corners_px"], dtype=np.int32))
        backend.color_profiles.add_sample(TARGET_AREA_OBS, color_en, sample)


async def build_finals_rig(chain_ns, runtime_root: Path, base_dir: Path, *, model_store_src: Path) -> SimpleNamespace:
    """总决赛九块 rig：bj1-3 布局 + chain rig 标定产物移植（渲染 FOV 与模型基准
    同参自洽）+ AgentContext/orchestrator（fake 仅 AI/语音）。

    双 rig 口径（#1850）：apply_layout 有块集一致性校验，六块标定世界无法原地切
    九块布局——标定产物经 CameraModelStore 持久化文件跨 rig 移植。
    ``model_store_src``：移植源（chain 发布模型存档文件快照——chain rig 的 store
    可能被标定分析场景重标覆盖，须传 chain 构建后的快照副本，防 e 偏差模型污染）。
    """
    base_dir.mkdir(parents=True, exist_ok=True)
    rig = await start_linked_rig(
        base_dir,
        layout_name="bj2",
        runtime_root=runtime_root,
        sim_profiles_root=scene_sim_profiles_root(TEMPLATE_RIG),
        fov_deg=chain_ns.fov_deg,
    )
    rig.config.grip_press_m = 0.009  # 同 chain：真机下压口径（#1935 根因）
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.speech_assets_dir = str(base_dir)
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)
    # 标定产物移植（chain 发布文件覆盖合成基线 + 显式重载）
    shutil.copyfile(model_store_src, rig.store.path)
    rig.backend.reload()
    transplanted = await asyncio.to_thread(rig.store.load)
    assert transplanted is not None and transplanted.plane_archives is not None, "标定产物移植失败"

    stations_file = base_dir / "observation_stations.json"
    await asyncio.to_thread(shutil.copyfile, runtime_root / "observation_stations.json", stations_file)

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
        ai=MockAI(intent="task2", assembly_tasks=[]),
        workspace=AssemblyWorkspace(
            FakeCompensation(),
            log=lambda domain, event, message: recorder.log(domain, event, message),
        ),
        evidence=EvidenceStore(str(base_dir / "evidence")),
        stations=ObservationStationStore(str(stations_file)),
        gui=None,
        logger=recorder,
    )
    ns = SimpleNamespace(
        rig=rig,
        ctx=ctx,
        orch=AgentOrchestrator(ctx),
        recorder=recorder,
        speech=speech,
        base_dir=base_dir,
        evidence_dir=base_dir / "evidence",
        image_dir=rig.image_dir,
        fov_deg=chain_ns.fov_deg,  # 可见性契约助手用（与 chain 同参渲染）
    )
    _reset_scene_nine(ns)
    await _sample_colors_nine(ns)
    return ns


def _load_report(evidence_dir: Path) -> dict:
    reports = sorted(evidence_dir.glob("report_task2_*.json"))
    assert len(reports) == 1, f"期望恰一份任务二报告，得到 {len(reports)}"
    return json.loads(reports[0].read_text(encoding="utf-8"))


def _load_assembly_json(evidence_dir: Path) -> dict:
    files = sorted(evidence_dir.glob("assembly_*.json"))
    assert files, "缺少解析后的装配指令 JSON"
    return json.loads(files[-1].read_text(encoding="utf-8"))
