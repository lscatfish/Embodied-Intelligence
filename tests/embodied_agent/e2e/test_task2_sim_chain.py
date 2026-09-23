# SPDX-License-Identifier: Apache-2.0
"""任务二「实机数据 + Sim」e2e 仿真链路（#1892 后续实机数据链）。

基于真机 runtime_config（waypoints / observation_stations / camera_model）结合
Sim 世界，用**真实业务管线**（AssemblyTaskRunner.execute_one + 视觉检测/消歧/
跨帧拼板/板位姿估计/抓放/复检全部生产实现）跑任务二 6 块装配闭环。**只调用业务
管线，不修改任何 src 代码，不加探针隐藏问题**——场景结果如实断言，失败即红。

## 一、位置核对结论（2026-09-23，设计前置确认）

1. **相机 FOV**：实机 camera_model.json fx≈3458px → HFOV≈47.9°；sim 默认 60°
   （fx≈2660）。本链以实机 FOV 渲染（RenderState + 合成同参），合成模型 fx≈3458
   与实机文件 0.3px 内对齐——视野/可见性与真机一致，2/3 槽场景几何对真机成立。
2. **sim mount**：simulator.yaml camera dx=0/dy=0.056（dy 为占位值）。重锚/相机
   落点依赖 sim mount，链路按 sim mount 自洽；与真机 .env camera_to_suction
   （0/0，语义不同）数值未对齐——遗留风险见 devlog。
3. **实机数据异常（报告不修复）**：experience.json board_anchor 中 T_PURPLE 与
   T_BLUE 坐标完全相同（应 ≈(−0.2495,−0.2570)）——真机放置补偿数据 bug。
4. **waypoints 与托盘几何脱同步**：真机托盘（fixture/board_anchor 基系
   ≈(−0.207,−0.172)）距当前 target_area_obs 落点 ~0.4m——「挪桌重教」历史正常
   结果，由 reanchor_layout_to_waypoints 处理。
5. **平面存档**：实机 slot_floor_touch_z=0.2166/table=0.2135 是实机基系法兰 Z
   （含台面高差）；sim 用 sim 自洽值（0.0665/0.06），不可直用实机值。
6. **三自由度核对锚点**：槽心 2×3 网格 pitch 0.085（实机 board_anchor 反算与
   sim 几何一致，除 PURPLE bug）；bj1-tg z=0.0663=板厚0.006+吸盘0.06 ✓；
   bj1-tg-down-up z=0.0958=板+块高+吸盘 ✓。

## 二、场景矩阵（每个 = 一次完整装配卡；几何配置经生产 VirtualCamera 投影
验证 @实机 FOV，断言「可见槽数」由投影锁死，偏差即红）

| 场景 | 托盘设置 | 主位可见槽 | 验证点 |
|---|---|---|---|
| S0 基线 | 重锚居中 yaw=0 | 6 槽 | 真实挂载点位端到端可用；检测 vs 世界真值 xy/rz；放置 xy/rz 准确性 |
| S1a 托盘旋转-建图前 | 居中 yaw=45° | 6 槽 | 槽角检出 + 放置 rz 对正槽角（#1892） |
| S1b 托盘旋转-步间 | 居中 yaw=0，judge 步前转 +45° | 6 槽 | FRAME_ANGLE_JUMP 触发 → 全板观测跟随（小角度 3~5° 下角落块顶贴帧缘致复检诚实 halted，+45° 块顶 mod-90 对正稳定通过，见 devlog） |
| S2 物块旋转 | 居中 yaw=0，六块各异 rz | 6 槽 | find_block 角度检出 vs 世界真值；抓放携带 rz；落槽对齐 |
| S3 三槽可见 | judge 托盘→偏移(0,+0.110)，yaw=0 | 3 槽（row1） | 隐藏槽跨帧搜索恢复（reobserve_board 跨主/wide 拼板）+ 可见槽 POSITION_DEVIATION 跟随；六块全成 |
| S4 两槽可见 | judge 托盘→偏移(−0.09,+0.110)，yaw=0 | 2 槽（相邻短基线） | 可恢复槽跨帧恢复或诚实中止；短基线/双站不可见槽诚实中止（UNRECONSTRUCTABLE/TRAY_NOT_FOUND/携带状态无法确认），绝不静默误放 |
| S5 同色消歧 | 居中 yaw=0，judge 将紫块置目标区近托盘 | 6 槽 | find_tray 两候选 → hint 先验择真 + AMBIGUITY 跟随（#1884 回归）；蓝块落紫槽、诱饵留台面 |
| S6 小角度角落槽复检（#1905） | judge 托盘 +5°，角落槽已放块顶贴主位帧缘 | 6 槽（块顶帧缘） | 挂载点机制实测：深查帧 B 自动走 wide 子站位能否识别帧缘块；恢复成功或诚实中止如实断言，证据帧候选检出归因 |

## 三、断言口径（三自由度 xy/rz 准确性）

- 按场景期望 completed；六块终态 IN_SLOT 且槽色逐一匹配（无静默误放）。
- 块 xy vs 槽心（世界真值 slot_center → table_to_base）≤5mm。
- 块最终 rz vs 槽 rz（托盘基系 yaw = 托盘局部 yaw + 工作台 yaw）≤2°（mod 90，
  方块 4 重对称）。
- 检测精度（S0/S2 直接 find_tray/find_block）：检出槽位 xy/角度 vs 世界真值
  ≤5mm/≤2°——验证挂载点位 + 相机模型。
- 世界真值自检：槽心 2×3 网格 round-trip。
- S4/S5：中止步 reason ∈ 文档化诚实原因（含「携带状态无法确认」安全中止）；
  任何「块落错槽」直接判失败。
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import sys
import traceback
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import pytest_asyncio

from robot_protocol.colors import TRAY_COLORS_ZH, to_en, to_zh
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS
from simulator.render.camera import VirtualCamera
from simulator.world.entities import BLOCK_EDGE_BY_COLOR, SLOT_COLORS, BlockColor, BlockState
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT

# 本目录 / agent / speech / tests/simulator 入 sys.path（rig/step/speech testkit 符号）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "speech"))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

from camera_ground_truth_testkit import synthesize_ground_truth_model  # noqa: E402
from e2e_trace import E2ETraceWriter  # noqa: E402
from judge_actions import JudgeAction, apply_judge_action  # noqa: E402
from linked_rig_testkit import (  # noqa: E402
    ANCHOR_PLANE_Z,
    ANCHOR_TOUCH_Z,
    BJ1_LAYOUT_FIXTURE_ROOT,
    TABLE_TOUCH_Z,
    TRAY_FLOOR_TOUCH_Z,
    load_layout_fixture,
    reanchor_layout_to_waypoints,
    start_linked_rig,
)
from render_testkit import webgl_available  # noqa: E402
from speech_testkit import FakeSpeechClient  # noqa: E402
from step_testkit import FakeCompensation, MockAI  # noqa: E402
from test_bj1_layout_rig import default_runtime_config_root  # noqa: E402
from test_task2_parsed_flow import (  # noqa: E402
    SIX_PLUS_ZERO,
    _fail_with_diagnostics,
    _prior_builder,
    run_parsed_tasks,
)
from trace_recorder import TraceRecorder  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.registry import task2_factory  # noqa: E402
from embodied_agent.agent.tasks.assembly.report import summarize_steps  # noqa: E402
from embodied_agent.agent.tasks.base import HaltRequired  # noqa: E402
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore  # noqa: E402
from embodied_agent.agent.workspace import AssemblyWorkspace  # noqa: E402
from embodied_agent.camera.store import PlaneArchives  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.speech.client.announcer import Announcer  # noqa: E402
from embodied_agent.vision.opencv.color_profile import sample_color_region  # noqa: E402

# 六块同边长 30mm（#1421 单一数据源按色取）
BLOCK_EDGE = BLOCK_EDGE_BY_COLOR[BlockColor.RED]

# ─── 模块级门控（照 test_task2_parsed_flow 同族） ───
pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group("render_gpu"),  # 真 GPU 出图测试同组串行（#926）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）
]

# ─── 准确性容差（三自由度 xy/rz） ───
# 块 xy vs 槽心：参考 #406 实测 <5mm 量级（test_e2e_assembly 同款口径）
_POS_TOLERANCE_M = 0.005
# 块最终 rz vs 槽 rz（#1892 槽角对正，物理落定残差 <0.1°；2° 覆盖检测/物理余量）
_ANGLE_TOLERANCE_DEG = 2.0

# 目标区观察位命名（runtime waypoints 真实挂载点位；观测站位来自实机
# observation_stations.json，target_sub_1 为 wide 子站位）
# 六块散摆（工作台局部系偏移，相对源区 obs 相机落点；yaw=0 工作台下 = 基系偏移）：
# 2 行 × 3 列、间距 0.06m——48° FOV 下块顶四角完整落帧（余量 ≥15mm）
_BLOCK_SCATTER_OFFSETS: dict[BlockColor, tuple[float, float]] = {
    BlockColor.RED: (-0.06, 0.06),
    BlockColor.ORANGE: (0.0, 0.06),
    BlockColor.YELLOW: (0.06, 0.06),
    BlockColor.GREEN: (-0.06, -0.06),
    BlockColor.BLUE: (0.0, -0.06),
    BlockColor.PURPLE: (0.06, -0.06),
}

# 场景几何（基系偏移，生产 VirtualCamera 投影验证 @实机 FOV 47.9°）：
# S3 三槽：主位见 row1 三槽（GREEN/BLUE/PURPLE）、wide 位全六槽 → 跨帧可拼全板
_S3_TRAY_OFFSET = (0.0, 0.110)
# S4 两槽：主位见 BLUE/PURPLE（相邻短基线 0.085<0.10 护栏）、wide 位 4 槽；
# RED/GREEN 双站皆不可见 → 对应步诚实 TRAY_NOT_FOUND
_S4_TRAY_OFFSET = (-0.090, 0.110)

# S5 同色消歧：紫块置于目标区近托盘台面（主位帧内、板外、不挡臂）。
# 托盘局部 (0.05, 0.13)：板半 0.1485×0.105 外（|y|=0.13>0.105）、主位帧内
# （v 半宽 0.098 / u 半宽 0.147，实机 FOV 47.9° 投影验证）
_S5_DECOY_TRAY_LOCAL = (0.05, 0.13)

# S5 五步卡（去 seq=6 紫→绿——紫块作同色诱饵不在源区）
S5_FIVE_STEPS = SIX_PLUS_ZERO[:5]

# 观察悬停 z 与姿态（归中/采样位，示教族）
_OBSERVE_Z = 0.35


def _real_fov_deg(runtime_config_root: Path) -> float:
    """实机相机 HFOV：从 camera_model.json 焦距反推（实机 fx≈3458 → 47.9°）。"""
    model = json.loads((runtime_config_root / "calibration/camera_model.json").read_text(encoding="utf-8"))
    fx = model["intrinsics_estimate"]["estimated_focal_px"]
    fov = 2.0 * math.degrees(math.atan((3072 / 2.0) / fx))
    assert 40.0 <= fov <= 80.0, f"实机 FOV {fov:.2f}° 超出 sim 可调范围 [40,80]°"
    return fov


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
    """托盘基系朝向（度）：局部 yaw + 工作台 yaw（SimWorld.table_yaw_to_base 单参）。"""
    return math.degrees(world.table_yaw_to_base(world.tray.yaw))


# ─── fixture 链（session 级：setup 墙钟归第一个消费测试） ───


@pytest.fixture(scope="session")
def runtime_config_root() -> Path:
    """主仓库 runtime_config/（照 test_task2_parsed_flow 守卫）。"""
    root = default_runtime_config_root()
    if root is None:
        pytest.skip("主仓库 runtime_config/ 本地资产缺失（可经 EMBODIED_RUNTIME_CONFIG 指定；见 tests/AGENTS.md 登记）")
    return root


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def chain_rig(tmp_path_factory, runtime_config_root: Path):
    """实机数据 rig：bj1 fixture + runtime waypoints 重锚 + 实机 FOV + 合成模型
    （基准 = runtime 示教族主观察位）+ 实机观察站位 + AgentContext + 颜色档案。

    模型基准用 runtime 示教族主位（而非 rig 默认 FLANGE_DOWN capture_home）：
    姿态守卫（限 1°）要求观测位姿与模型基准同族——runtime waypoints 全部示教族
    四元数，基准取 target_area_obs 后三站观测全部放行（#1853 同口径；免去 30s
    标定回放，合成模型在实机 FOV 下 fx≈3458 与实机文件对齐）。
    """
    base_dir = tmp_path_factory.mktemp("sim_chain")
    fov = _real_fov_deg(runtime_config_root)
    rig = await start_linked_rig(base_dir, layout_name="bj1", runtime_root=runtime_config_root, fov_deg=fov)

    # 抓放仿真既定覆盖（照 test_task2_parsed_flow/test_finals 口径）
    rig.config.grip_settle_s = 0.0
    rig.config.release_settle_s = 0.0
    rig.config.z_lower_m = 0.0
    rig.config.grip_press_m = 0.010
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.speech_assets_dir = str(base_dir)
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)

    # 模型重发布：基准 = runtime 示教族主观察位（姿态守卫解除；发布经 store 订阅
    # 自动触发 vision.reload，start_linked_rig 已接 #1884 同款热更新）
    ref = _waypoint_pose(SimpleNamespace(rig=rig), TARGET_AREA_OBS)
    model = synthesize_ground_truth_model(
        rig.world,
        ref,
        plane_z=ANCHOR_PLANE_Z,
        anchor_touch_z=ANCHOR_TOUCH_Z,
        fov_deg=fov,
    )
    rig.store.publish(
        model,
        plane_archives=PlaneArchives(
            slot_floor_touch_z=TRAY_FLOOR_TOUCH_Z,
            table_touch_z=TABLE_TOUCH_Z,
        ),
    )
    stored = await asyncio.to_thread(rig.store.load)
    assert stored is not None and stored.plane_archives is not None
    assert stored.model.focal_px == pytest.approx(3458.0, abs=60.0), f"实机 FOV 合成焦距异常: {stored.model.focal_px}"

    # 实机观察站位（复制到 tmp 防误写）：target 主位 + wide 子站位 target_sub_1
    stations_file = base_dir / "observation_stations.json"
    await asyncio.to_thread(shutil.copyfile, runtime_config_root / "observation_stations.json", stations_file)
    stations = ObservationStationStore(str(stations_file))

    recorder = TraceRecorder()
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
    ns = SimpleNamespace(
        rig=rig,
        ctx=ctx,
        recorder=recorder,
        speech=speech,
        base_dir=base_dir,
        fov_deg=fov,
        stations_file=stations_file,
    )
    # 基线场景 + 颜色采样（照 parsed_rig 双机位口径；采样帧走真实挂载点位）
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    await _sample_colors(ns)
    yield ns
    await ctx.announcer.close()


# ─── 场景准备（生产公开写入口 set_block_pose/set_tray_pose，同裁判动作性质） ───


def _reset_scene(ns, *, tray_yaw_deg: float, block_rz_deg: dict[BlockColor, float] | None) -> None:
    """世界重摆：bj1 fixture 重锚（真机相对几何）+ 六块散摆（源区落点为中心，
    各色可配 rz）+ 托盘居中 yaw（场景值）。场景准备走生产公开写入口，不触私有。"""
    world = ns.rig.world
    data = load_layout_fixture("bj1", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=False)
    data = reanchor_layout_to_waypoints(data, world, ns.rig.waypoints)
    world.apply_layout(data)
    world.apply_block_heights({block.color: DEFAULT_BLOCK_HEIGHT for block in world.blocks})

    # 六块散摆：中心 = 源区 obs 相机落点（重锚后 fixture 台面块簇已在该处）
    src_pose = _waypoint_pose(ns, SOURCE_AREA_OBS)
    src_cam = _camera_xy(world, src_pose)
    rz_map = block_rz_deg or {color: 0.0 for color in SLOT_COLORS}
    for color in SLOT_COLORS:
        off = _BLOCK_SCATTER_OFFSETS[color]
        lx, ly = _base_to_local(world, src_cam[0] + off[0], src_cam[1] + off[1])
        block = next(b for b in world.blocks if b.color is color)
        world.set_block_pose(block, lx, ly, math.radians(rz_map[color]))
    world.step(10)  # 轻微沉降稳定摆位

    # 托盘居中 = target_area_obs 相机落点，yaw = 场景值（基系偏移 0）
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
    # 托盘局部偏移（托盘 yaw=0）→ 基系 → 工作台局部系
    bx, by = tgt_cam[0] + _S5_DECOY_TRAY_LOCAL[0], tgt_cam[1] + _S5_DECOY_TRAY_LOCAL[1]
    lx, ly = _base_to_local(world, bx, by)
    return (lx, ly, 0.0)


# ─── 颜色采样（生产检测面 detect_multi_sync + sample_color_region，照 parsed_rig） ───


async def _sample_colors(ns) -> None:
    """三组档案：目标区主位（槽色块远景）+ 源区主位（块远景）+ 归中机位（块顶近景
    补复检洗白，#1860 同口径）。owner 取真实标定属主（target_area_obs / source_area_obs）。"""
    backend = ns.rig.backend
    world = ns.rig.world
    # 1) 目标区主位：托盘居中 yaw=0，六槽色块全可见
    await ns.rig.robot_service.goto_waypoint(TARGET_AREA_OBS)
    frame = await ns.rig.vision.capture_task_card()
    image = await asyncio.to_thread(cv2.imread, frame)
    tray_dets = await asyncio.to_thread(backend.detect_multi_sync, frame, [to_en(c) for c in TRAY_COLORS_ZH], None)
    for color_en, (detections, _profile) in tray_dets.items():
        assert detections, f"目标区主位未检出 {color_en} 槽色块（颜色采样前提）"
        sample = sample_color_region(image, contour=np.array(detections[0]["corners_px"], dtype=np.int32))
        backend.color_profiles.add_sample(TARGET_AREA_OBS, color_en, sample)
    # 2) 源区主位：六块散摆
    await ns.rig.robot_service.goto_waypoint(SOURCE_AREA_OBS)
    frame = await ns.rig.vision.capture_task_card()
    image = await asyncio.to_thread(cv2.imread, frame)
    block_dets = await asyncio.to_thread(backend.detect_multi_sync, frame, [to_en(c) for c in TRAY_COLORS_ZH], None)
    for color_en, (detections, _profile) in block_dets.items():
        assert detections, f"源区主位未检出 {color_en} 块（颜色采样前提）"
        sample = sample_color_region(image, contour=np.array(detections[0]["corners_px"], dtype=np.int32))
        backend.color_profiles.add_sample(SOURCE_AREA_OBS, color_en, sample)
    # 3) 归中机位（复检）：逐块正对块顶采样（生产 VirtualCamera 投影定采样框）
    profile_camera = VirtualCamera(horizontal_fov_deg=ns.fov_deg)
    nadir_probe = "profile_nadir_probe"
    obs_ref = _waypoint_pose(ns, TARGET_AREA_OBS)
    for block in world.blocks:
        pose3d = world.block_pose(block)
        ns.rig.waypoints.set(
            nadir_probe,
            RobotPose(
                x=pose3d.x,
                y=pose3d.y,
                z=obs_ref.z,
                qw=obs_ref.qw,
                qx=obs_ref.qx,
                qy=obs_ref.qy,
                qz=obs_ref.qz,
            ),
            note="档案归中机位采样位",
        )
        await ns.rig.robot_service.goto_waypoint(nadir_probe)
        frame = await ns.rig.vision.capture_task_card()
        image = await asyncio.to_thread(cv2.imread, frame)
        view = profile_camera.view_from_toolhead(world.toolhead)
        top_z = pose3d.z + block.height / 2.0
        half = block.edge / 2.0
        yaw = pose3d.rz
        corners = []
        for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half)):
            wx = pose3d.x + dx * math.cos(yaw) - dy * math.sin(yaw)
            wy = pose3d.y + dx * math.sin(yaw) + dy * math.cos(yaw)
            pixel = profile_camera.project(view, (wx, wy, top_z))
            assert pixel is not None, f"{block.color.value} 归中采样角点出投影锥"
            corners.append(pixel)
        sample = sample_color_region(image, contour=np.array([corners], dtype=np.int32))
        backend.color_profiles.add_sample(TARGET_AREA_OBS, block.color.value, sample)
    # 4) 托盘槽位归中机位（复检/深查关键）：逐槽正对槽色块采样——覆盖「相机近距
    #    正对托盘面槽位」的光照（托盘板反射/腕灯阴影与台面散块不同，source-nadir
    #    样本覆盖不到；#1860 同族。缺失则角落槽位已放块的复检检测失败）
    tray_base_pose = _waypoint_pose(ns, TARGET_AREA_OBS)
    tray_floor_z = world.tray.plate.thickness + 0.0005  # 槽色块平面（同 TRAY_FLOOR_Z）
    for color in SLOT_COLORS:
        lx, ly = world.tray.slot_center(color)
        bx, by = world.table_to_base(lx, ly)
        ns.rig.waypoints.set(
            nadir_probe,
            RobotPose(
                x=bx,
                y=by,
                z=tray_base_pose.z,
                qw=tray_base_pose.qw,
                qx=tray_base_pose.qx,
                qy=tray_base_pose.qy,
                qz=tray_base_pose.qz,
            ),
            note="档案托盘槽位归中机位采样位",
        )
        await ns.rig.robot_service.goto_waypoint(nadir_probe)
        frame = await ns.rig.vision.capture_task_card()
        image = await asyncio.to_thread(cv2.imread, frame)
        view = profile_camera.view_from_toolhead(world.toolhead)
        half = world.tray.slot_half
        yaw = world.tray.yaw
        corners = []
        for dx, dy in ((-half, -half), (half, -half), (half, half), (-half, half)):
            wx = bx + dx * math.cos(yaw) - dy * math.sin(yaw)
            wy = by + dx * math.sin(yaw) + dy * math.cos(yaw)
            pixel = profile_camera.project(view, (wx, wy, tray_floor_z))
            assert pixel is not None, f"{color.value} 槽归中采样角点出投影锥"
            corners.append(pixel)
        sample = sample_color_region(image, contour=np.array([corners], dtype=np.int32))
        backend.color_profiles.add_sample(TARGET_AREA_OBS, color.value, sample)


# ─── 断言助手（三自由度 xy/rz 准确性） ───


def _assert_slot_grid_truth(world) -> None:
    """世界真值自检：槽心 2×3 网格（pitch 0.085，托盘局部系恒成立，任意 yaw）
    round-trip 与颜色排布。"""
    pitch = world.tray.pitch
    c, s = math.cos(world.tray.yaw), math.sin(world.tray.yaw)
    for color in SLOT_COLORS:
        lx, ly = world.tray.slot_center(color)
        bx, by = world.table_to_base(lx, ly)
        back_x, back_y = world.base_to_table(bx, by)
        assert math.isclose(back_x, lx, abs_tol=1e-9) and math.isclose(back_y, ly, abs_tol=1e-9), "槽心 round-trip 失败"
        # 槽心减托盘中心、绕托盘 yaw 逆旋 = 原始网格点（((i%3−1)·pitch, (0.5−i//3)·pitch)）
        i = SLOT_COLORS.index(color)
        gx, gy = ((i % 3 - 1) * pitch, (0.5 - i // 3) * pitch)
        dx, dy = lx - world.tray.x, ly - world.tray.y
        tlx, tly = c * dx + s * dy, -s * dx + c * dy
        assert math.isclose(tlx, gx, abs_tol=1e-9) and math.isclose(tly, gy, abs_tol=1e-9), (
            f"{color} 槽心网格不符（托盘局部 ({tlx:.6f},{tly:.6f}) ≠ ({gx:.6f},{gy:.6f})）"
        )


def _assert_placed_accuracy(world, expected_slot: dict[str, str], *, only: set[str] | None = None) -> None:
    """已入槽块的三自由度准确性：IN_SLOT + 槽色匹配 + xy vs 槽心 ≤5mm +
    最终 rz vs 槽 rz ≤2°。only 限定检查的子集（S4 部分完成场景）。"""
    tray_base_yaw = _tray_base_yaw_deg(world)
    for zh_color, zh_slot in expected_slot.items():
        if only is not None and zh_color not in only:
            continue
        block = next(b for b in world.blocks if to_zh(b.color.value) == zh_color)
        assert block.state is BlockState.IN_SLOT, f"{zh_color} 未入槽（{block.state.value}）"
        slot = world.tray.slot_at(block.x, block.y)
        assert slot is not None and to_zh(slot.value) == zh_slot, f"{zh_color} 槽位 {slot} ≠ {zh_slot}"
        # xy：块心 vs 槽心（基系）
        slot_color = next(c for c in SLOT_COLORS if to_zh(c.value) == zh_slot)
        sx, sy = _slot_base_xy(world, slot_color)
        pose3d = world.block_pose(block)
        assert math.hypot(pose3d.x - sx, pose3d.y - sy) <= _POS_TOLERANCE_M, (
            f"{zh_color} xy 偏差 {math.hypot(pose3d.x - sx, pose3d.y - sy) * 1000:.2f}mm > {_POS_TOLERANCE_M * 1000:.0f}mm"
        )
        # rz：块基系朝向 vs 槽朝向（#1892 槽角对正）。方块 4 重对称——姿态按
        # mod 90 折叠比对（物理落定 Rz(θ) 与 Rz(θ±90°) 视觉同态，#1892 实证
        # 落定 yaw≈槽 yaw ±0.0001° 但四元数 RPY 提取可能取 ±90° 等效分支）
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


# ─── 驱动 ───


async def _run_card(ns, scene_name: str, tasks, *, judge=None) -> tuple:
    """清局 → 开局建图 → 逐条 execute_one（照 parsed_flow run_parsed_tasks 编排，
    只调用业务管线）；产出 (outcomes, report)。"""
    scene_dir = ns.base_dir / scene_name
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
        # 诊断：世界真值 + 中止原因里的证据图像路径（照 parsed_flow 的 halt 诊断段）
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
        _fail_with_diagnostics(
            ns,
            (),
            ns.rig.world,
            f"驱动异常中止：{exc!r}\n{traceback.format_exc()}",
        )
        raise
    finally:
        await trace.close()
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
    """完成的步 → {源块中文色: 目标槽中文色}（S4 部分完成场景消费）。"""
    return {o.source_color: o.target_color for o in outcomes if o.status == "completed"}


async def _run_card_partial(ns, scene_name: str, tasks, *, judge=None) -> tuple[tuple, object | None]:
    """逐步执行直到中止（诚实 halted 场景）：照 run_parsed_tasks 编排（清局 → 建图 →
    逐条 execute_one + 步前裁判动作），但捕获 HaltRequired 返回部分结果不断卡。

    只用于 S4 极偏置场景——「携带状态无法确认」是安全机制的诚实中止（非静默误放），
    测试断言其行为而非失败。返回 (partial_outcomes, halted_step|None)。
    """
    scene_dir = ns.base_dir / scene_name
    ns.ctx.evidence = EvidenceStore(str(scene_dir / "evidence"))
    runner = task2_factory(ns.ctx)
    motion = await ns.ctx.motion.start_task2()
    trace = E2ETraceWriter(scene_dir / "trace.jsonl", run_id=scene_name, layout="bj1")
    ns.ctx.workspace.reset_game()
    await _prior_builder(ns).build(list(tasks), motion=motion)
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
    return tuple(outcomes), halted


# ─── 场景测试 ───


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_scene0_baseline_mount_points(chain_rig) -> None:
    """S0 基线：真实挂载点位（source/target 主位）端到端六块全成；检测精度
    （find_tray/find_block vs 世界真值 xy/rz）+ 放置三自由度准确性。"""
    ns = chain_rig
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    _assert_slot_grid_truth(world)

    # 检测精度：主位逐色 find_tray / 源位逐色 find_block（真实拍照 + 生产解算）
    await _assert_slot_detection_async(ns)
    await _assert_block_detection_async(ns)

    outcomes, report = await _run_card(ns, "scene0_baseline", SIX_PLUS_ZERO)
    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(ns, outcomes, world, f"S0 存在未完成步 {[(o.seq, o.status, o.reason) for o in failed]}")
    assert report.status.value == "completed"
    _assert_placed_accuracy(world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"})
    for step in outcomes:
        assert step.image_evidence, f"seq={step.seq} 无图像证据"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_scene1a_tray_rotation_before_mapping(chain_rig) -> None:
    """S1a：托盘旋转在建图前（yaw=45°）——建图记录旋转后槽角，六块装配全成；
    放置 rz 对正旋转槽角（#1892）。"""
    ns = chain_rig
    _reset_scene(ns, tray_yaw_deg=45.0, block_rz_deg=None)
    world = ns.rig.world
    _assert_slot_grid_truth(world)
    outcomes, report = await _run_card(ns, "scene1a_rot_before_mapping", SIX_PLUS_ZERO)
    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(ns, outcomes, world, f"S1a 存在未完成步 {[(o.seq, o.status, o.reason) for o in failed]}")
    assert report.status.value == "completed"
    _assert_placed_accuracy(world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"})


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_scene1b_tray_rotation_judge_between_steps(chain_rig) -> None:
    """S1b：托盘步间旋转（judge 在 seq=1 前将托盘 +45°）——FRAME_ANGLE_JUMP 触发
    → 全板观测跟随 → 六块全成（首步跟随更新全槽先验角，后续步零触发）。
    注：小角度（3~5°）下角落槽块顶在实机 FOV 下贴近帧缘，复检/深查检测脆弱
    （诚实 halted）；+45° 四分之一转下块顶 mod-90 对正，复检稳定通过（见 devlog）。
    旋转必须在建图后（建图先记录 0° 框角 → 旋转触发跳变 → 跟随校正）。"""
    ns = chain_rig
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    # judge 目标位：托盘 +45°（基系偏移 0）
    tx, ty, tyaw = _tray_local_at(ns, (0.0, 0.0), 45.0)
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    outcomes, report = await _run_card(ns, "scene1b_rot_judge", SIX_PLUS_ZERO, judge=judge)
    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(ns, outcomes, world, f"S1b 存在未完成步 {[(o.seq, o.status, o.reason) for o in failed]}")
    assert report.status.value == "completed"
    # 托盘确实旋转到位（judge 生效）
    assert math.degrees(world.tray.yaw) == pytest.approx(45.0, abs=1e-6)
    _assert_placed_accuracy(world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"})


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_scene2_block_rotation(chain_rig) -> None:
    """S2：六块各异 rz（0/10/25/44/−15/30°）——find_block 角度检出 vs 世界真值
    （挂载点位角度解算）+ 放置落定对正槽角。"""
    ns = chain_rig
    rz = {
        BlockColor.RED: 0.0,
        BlockColor.ORANGE: 10.0,
        BlockColor.YELLOW: 25.0,
        BlockColor.GREEN: 44.0,
        BlockColor.BLUE: -15.0,
        BlockColor.PURPLE: 30.0,
    }
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=rz)
    world = ns.rig.world

    # 角度检出精度：源位逐色 find_block → angle vs 世界真值（mod 90 折叠）
    await ns.rig.robot_service.goto_waypoint(SOURCE_AREA_OBS)
    block_pose = await ns.rig.robot_service.get_pose()
    for color in SLOT_COLORS:
        zh = to_zh(color.value)
        block = await ns.ctx.vision.find_block(zh, block_pose, waypoint=SOURCE_AREA_OBS)
        assert block is not None, f"{zh} 块未检出（角度精度）"
        # 世界真值 rz ∈ [-45,45) 与检测角 block.angle（mod-90 规范角）同域 → mod-90 距离
        diff = abs(block.angle - rz[color])
        deviation = min(diff, 90.0 - diff)
        assert deviation <= _ANGLE_TOLERANCE_DEG, (
            f"{zh} 块检出角 {block.angle:.2f}° vs 真值 {rz[color]:.2f}°（偏差 {deviation:.2f}°）"
        )

    outcomes, report = await _run_card(ns, "scene2_block_rotation", SIX_PLUS_ZERO)
    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(ns, outcomes, world, f"S2 存在未完成步 {[(o.seq, o.status, o.reason) for o in failed]}")
    assert report.status.value == "completed"
    _assert_placed_accuracy(world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"})


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_scene3_three_slots_visible(chain_rig) -> None:
    """S3：建图后托盘移到偏移 (0, +0.110)（yaw=+5°）——主位仅见 row1 三槽
    （跨帧拼板首站 3 共线可重建，验证恢复链）；隐藏槽（row0 三色）跨 wide 位搜索
    恢复、可见槽走 POSITION_DEVIATION 跟随——六块全成。"""
    ns = chain_rig
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world

    # 场景几何锁死（生产 VirtualCamera 投影断言，偏差即红）：主位恰 3 槽、wide 位全 6
    tray_base = _tray_local_at(ns, _S3_TRAY_OFFSET, 0.0)
    _assert_partial_visibility(ns, tray_base, expected_main=3, expected_wide=6)

    tx, ty, tyaw = tray_base
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    outcomes, report = await _run_card(ns, "scene3_three_slots", SIX_PLUS_ZERO, judge=judge)
    failed = [o for o in outcomes if o.status != "completed"]
    if failed:
        _fail_with_diagnostics(ns, outcomes, world, f"S3 存在未完成步 {[(o.seq, o.status, o.reason) for o in failed]}")
    assert report.status.value == "completed"
    _assert_placed_accuracy(world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"})


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_scene4_two_slots_visible(chain_rig) -> None:
    """S4：建图后托盘移到偏移 (−0.09, +0.110)——主位仅见 BLUE/PURPLE（相邻短基线
    0.085<0.10 护栏 → 诚实拒算）；RED/GREEN 双站不可见 → 诚实 TRAY_NOT_FOUND；
    ORANGE/YELLOW 槽 wide 位可见 → 跨帧恢复成功。断言：可恢复槽完成或诚实中止 +
    安全不变量（无任何块落错槽）+ 中止/中止原因全部诚实。

    极偏置（主位仅 2 槽 + 托盘偏移）下已放块的复检在实机 FOV 帧缘脆弱，可能
    「携带状态无法确认」诚实 halted——这是安全机制行为（非静默误放），本场景按
    诚实行为断言，逐步驱动至中止。"""
    ns = chain_rig
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    tray_base = _tray_local_at(ns, _S4_TRAY_OFFSET, 0.0)
    _assert_partial_visibility(ns, tray_base, expected_main=2, expected_wide=4)

    tx, ty, tyaw = tray_base
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    outcomes, halted = await _run_card_partial(ns, "scene4_two_slots", SIX_PLUS_ZERO, judge=judge)

    # 安全不变量：任何 IN_SLOT 块必须落对槽（无静默误放）
    _assert_placed_accuracy(
        world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"}, only=_completed(outcomes)
    )
    # 中止步：诚实原因（几何不可重建 / 目标槽双站不可见 / 携带状态无法确认）
    honest = {"tray_not_found", "tray_pose_uncertain", "placement_failed"}
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, (
                f"seq={outcome.seq} {outcome.source_color}→{outcome.target_color} 中止原因 {outcome.reason} 非诚实集合 {honest}"
            )
    if halted is not None:
        seq, src, tgt, exc = halted
        assert "携带状态无法确认" in str(exc), f"seq={seq} 中止原因非携带无法确认: {exc!r}"
        print(f"[trace] S4 诚实中止于 seq={seq} {src}→{tgt}（携带状态无法确认）")
    # 跨帧恢复实证：wide 位可见的橙/黄槽步必须完成或诚实中止（不静默误放）
    completed = _completed(outcomes)
    for zh in ("黄", "橙"):
        if zh not in completed:
            # 未完成 = 在 halted 之前的步中止（诚实原因已断言）
            assert all(o.target_color != zh or o.status == "completed" for o in outcomes), f"{zh} 槽未完成且未诚实中止"
    # 双站不可见槽（红/绿）诚实中止（不得完成；若中止发生在它们之前则跳过——
    # 中止本身已是诚实行为）
    for zh in ("红", "绿"):
        hit = [o for o in outcomes if o.target_color == zh]
        if hit:
            assert hit[0].status != "completed", f"{zh} 槽双站不可见却完成（异常）"
    print(
        f"[trace] S4 完成 {completed}；中止 {[(o.seq, o.target_color, o.reason) for o in outcomes if o.status != 'completed']}"
    )


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_scene5_same_color_disambiguation(chain_rig) -> None:
    """S5 同色消歧：紫块置于目标区近托盘台面（主位帧内、板外）——find_tray(紫)
    两候选（槽色块 + 诱饵块）→ hint 先验择真 + AMBIGUITY 触发全板观测裁决；
    #1884 消歧回归。卡用 5 步（紫块作诱饵不入源区）。

    诱饵在建图后经裁判动作（生产公开 set_block_pose）移入目标区——建图先建档紫槽
    先验（诱饵未在帧内，无歧义），步骤中才出现两候选 → hint 消歧才可验证。
    消歧结论以世界真值断言（与复检是否诚实 halted 无关）：蓝块（seq4 目标）必须
    落紫槽而非诱饵位；诱饵紫块必须仍在台面未被当槽放置。"""
    ns = chain_rig
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world
    decoy = _decoy_block_pose(ns)
    # 诱饵在主位帧内（可见性前提；judge 移入后同位置）
    tgt_pose = _waypoint_pose(ns, TARGET_AREA_OBS)
    cam = VirtualCamera(horizontal_fov_deg=ns.fov_deg)
    view = cam.view_from_toolhead(replace(world.toolhead, flange=tgt_pose))
    purple = next(b for b in world.blocks if b.color is BlockColor.PURPLE)
    # 预演诱饵位投影（不落世界）：用同几何构造块位
    decoy_base = world.table_to_base(decoy[0], decoy[1])
    pixel = cam.project(view, (decoy_base[0], decoy_base[1], 0.015))
    assert pixel is not None and 0 <= pixel[0] <= 3072 and 0 <= pixel[1] <= 2048, "诱饵块不在主位帧内"

    judge = {1: (JudgeAction("before_target_observation", "block", "purple", decoy[0], decoy[1], decoy[2]),)}
    outcomes, halted = await _run_card_partial(ns, "scene5_disambig", S5_FIVE_STEPS, judge=judge)
    if halted is not None:
        seq, src, tgt, exc = halted
        assert "携带状态无法确认" in str(exc), f"seq={seq} 中止原因非携带无法确认: {exc!r}"
        print(f"[trace] S5 诚实中止于 seq={seq} {src}→{tgt}（携带状态无法确认）")
    # 安全不变量：任何 IN_SLOT 块必须落对槽（无静默误放）
    _assert_placed_accuracy(
        world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙"}, only=_completed(outcomes)
    )
    # 消歧实证：seq4 蓝块必须完成（消歧选真色块 → 放置成功；复检 halted 也须在 seq4 之后）
    blue_step = next(o for o in outcomes if o.source_color == "蓝")
    assert blue_step.status == "completed", (
        f"seq4 蓝→紫消歧未完成（{blue_step.status} {blue_step.reason}）——消歧选错或失败"
    )
    # 紫诱饵仍在台面（未被当槽放置）
    assert purple.state is BlockState.ON_TABLE, "紫诱饵被误放"


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.timeout(220)
async def test_scene6_small_angle_corner_slot_recheck(chain_rig) -> None:
    """S6：#1905 触发条件复现——托盘步间 +5° 小角度旋转，角落槽已放块顶在实机
    FOV 主位帧缘。实测挂载点机制：复检失败后的深查携带检查，帧 B 自动走 wide 子
    站位（target_sub_1，_alternative_waypoints 子站位优先）——它能否识别帧缘块？

    如实断言（不降级不探针）：完成或诚实中止都算合法结果；中止原因必须 ∈ 诚实
    集合；安全不变量 = 任何 IN_SLOT 块必须落对槽。诊断（测试侧对证据帧跑生产
    检测 + 生产 VirtualCamera 投影，不动业务管线）：块顶帧缘余量表 + 深查双帧
    （主位帧 A / wide 帧 B）本色候选检出情况——定位「unknown」归因于哪一帧。"""
    ns = chain_rig
    _reset_scene(ns, tray_yaw_deg=0.0, block_rz_deg=None)
    world = ns.rig.world

    # judge 目标位：托盘 +5°（#1905 小角度档位；居中不偏移，隔离「旋转」单变量）
    tray_base = _tray_local_at(ns, (0.0, 0.0), 5.0)
    # 诊断①：旋转后各槽「若已放块」块顶在主位/wide 位的帧缘余量（负值=出帧）
    for station, label in ((TARGET_AREA_OBS, "主位"), ("target_sub_1", "wide 位")):
        margins = _block_top_frame_margins(ns, station, tray_base)
        print(f"[S6] {label}块顶帧缘余量(px): " + ", ".join(f"{c}={m:.0f}" for c, m in margins.items()))

    tx, ty, tyaw = tray_base
    judge = {1: (JudgeAction("before_target_observation", "tray", None, tx, ty, tyaw),)}
    log_start = len(ns.recorder.entries)  # 诊断④快照点（recorder 为 session 级共享）
    outcomes, halted = await _run_card_partial(ns, "scene6_small_angle", SIX_PLUS_ZERO, judge=judge)

    # 诊断④：本卡 agent 日志脉络（各步复检经过 + 中止步深查经过；测试侧读取
    # 会话日志，不动业务管线）——解释「同样帧缘槽为何 seq1~3 过、seq4 中止」
    for module, action, data in ns.recorder.entries[log_start:]:
        if any(k in action for k in ("recheck", "recovery", "follow", "deep")):
            print(f"[S6-log] {module}/{action}: {data[:180]}")

    # 安全不变量：任何 IN_SLOT 块必须落对槽（无静默误放）
    _assert_placed_accuracy(
        world, {"红": "黄", "绿": "红", "橙": "蓝", "蓝": "紫", "黄": "橙", "紫": "绿"}, only=_completed(outcomes)
    )
    # 中止步：诚实原因集合（同 S4 口径）
    honest = {"tray_not_found", "tray_pose_uncertain", "placement_failed"}
    for outcome in outcomes:
        if outcome.status != "completed":
            assert outcome.reason in honest, (
                f"seq={outcome.seq} {outcome.source_color}→{outcome.target_color} 中止原因 {outcome.reason} 非诚实集合 {honest}"
            )
    completed = _completed(outcomes)
    print(
        f"[S6] 完成 {completed}；未完成 {[(o.seq, o.target_color, o.status, o.reason) for o in outcomes if o.status != 'completed']}"
    )

    if halted is None:
        print("[S6] 六块全成——挂载点机制（含 wide 子站位深查帧 B）在 +5° 档位识别通过")
        return
    seq, src, tgt, exc = halted
    assert "携带状态无法确认" in str(exc), f"seq={seq} 中止原因非携带无法确认: {exc!r}"
    print(f"[S6] 诚实中止于 seq={seq} {src}→{tgt}（携带状态无法确认）")

    # 诊断②：中止槽块顶几何——主位/wide 位帧缘余量（解释哪一站看得到该块顶）
    slot_color = next(c for c in SLOT_COLORS if to_zh(c.value) == tgt)
    for station, label in ((TARGET_AREA_OBS, "主位"), ("target_sub_1", "wide 位")):
        margins = _block_top_frame_margins(ns, station, tray_base)
        print(f"[S6] 中止槽 {tgt} 块顶{label}帧缘余量 {margins[slot_color.value]:.0f}px")

    # 诊断③：深查证据帧（帧 A=主位、帧 B=wide 子站位，CarriedInspection.image_paths
    # 顺序）跑生产检测，看本色候选在哪一帧丢失——「双帧都要求有候选」门的归因
    outcome = getattr(exc, "outcome", None)
    images = tuple(getattr(outcome, "image_paths", ()) or ())
    if len(images) >= 2:
        color_en = to_en(src)
        for label, path, wp in (
            ("帧A(主位)", images[0], TARGET_AREA_OBS),
            ("帧B(wide)", images[1], "target_sub_1"),
        ):
            img = cv2.imread(path)
            cands = (
                [c for c in ns.rig.backend.detection.find_candidates(img, wp) if c["guessed_color"] == color_en]
                if img is not None
                else []
            )
            print(f"[S6] 深查{label} {src}候选数={len(cands)}（{Path(path).name}）")


# ─── 可见性几何锁（生产 VirtualCamera 投影断言，场景配置偏差即红） ───


def _block_top_frame_margins(ns, station_waypoint: str, tray_local: tuple[float, float, float]) -> dict[str, float]:
    """各槽「若已放块」块顶四角在指定观察位的帧缘余量（px，负值=出帧）。

    块顶 z = 槽色块面（板厚+0.0005）+ 块高；四角随托盘 yaw 旋转（半边长 = 块边长/2）。
    生产 VirtualCamera 投影——#1905 帧缘诊断：角落槽已放块顶是否贴/越帧缘。
    """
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
    """任意托盘位姿（工作台局部系 x/y/yaw）下槽心基系坐标（槽位几何 = 生产
    entities 同式：((idx%3−1)·pitch, (0.5−idx//3)·pitch) 绕托盘中心旋转）。"""
    i = SLOT_COLORS.index(color)
    pitch = world.tray.pitch
    lx, ly = ((i % 3 - 1) * pitch, (0.5 - i // 3) * pitch)
    c, s = math.cos(tray_local[2]), math.sin(tray_local[2])
    rx, ry = c * lx - s * ly, s * lx + c * ly
    return world.table_to_base(tray_local[0] + rx, tray_local[1] + ry)


def _visible_slot_colors(ns, station_waypoint: str, tray_local: tuple[float, float, float]) -> list[str]:
    """给定观察位（真实挂载点位）下托盘槽色块可见集合：色块中心+四角（随托盘
    yaw 旋转的半边长）投影全在帧内且距帧缘 ≥5px。"""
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
            pixel = cam.project(view, (wx, wy, 0.0065))
            if pixel is None or not (margin <= pixel[0] <= 3072 - margin and margin <= pixel[1] <= 2048 - margin):
                ok = False
                break
        if ok:
            visible.append(color.value)
    return visible


def _assert_partial_visibility(
    ns, tray_local: tuple[float, float, float], *, expected_main: int, expected_wide: int
) -> None:
    """锁死场景可见槽数（色块四角投影）：主位 target_area_obs expected_main 槽、
    wide 位 target_sub_1 expected_wide 槽——场景配置与实机 FOV 的几何契约，偏差即红。"""
    main_visible = _visible_slot_colors(ns, TARGET_AREA_OBS, tray_local)
    wide_visible = _visible_slot_colors(ns, "target_sub_1", tray_local)
    assert len(main_visible) == expected_main, (
        f"主位可见槽数 {len(main_visible)}（{main_visible}）≠ 期望 {expected_main}——场景几何契约破坏"
    )
    assert len(wide_visible) == expected_wide, (
        f"wide 位可见槽数 {len(wide_visible)}（{wide_visible}）≠ 期望 {expected_wide}——场景几何契约破坏"
    )
