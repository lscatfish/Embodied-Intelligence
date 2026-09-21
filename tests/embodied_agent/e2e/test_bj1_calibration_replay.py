# SPDX-License-Identifier: Apache-2.0
"""BJ1 完整 homography + plane 标定回放 E2E（#1853）。

在 #1850 的 bj1 布局 rig（真机 fixture + runtime 航点全量示教）上，把「模块 1
相机模型标定 + 模块 2 平面标定」整链在生产服务对象上回放：真实
HomographySweepService/PlaneCalibrationService（构造 = issue 契约：get_context
只暴露 vision 拍照、MotionManager 同 test_finals 装配）、真实机械臂运动/渲染
拍照/像素检测；fake 仅操作员动作（贴块/移块由 calibration_replay 经 SimWorld
公开写入口代劳）。发布产物覆盖 rig 启动合成基线（#1851 下游解算消费入口）。

预算口径（@pytest.mark.timeout(220)，硬顶即 pyproject timeout）：rig 冷启动
（WebGL 预热 ~7s）+ locate 数拍（含归中复检）+ 27 点扫点（运动墙钟 time_scale=100
压缩 + 四挡 FAST；档首另有步长实测拍）+ plane 2 touch + 2 段 goto；实测墙钟分段
见 devlog。若 220s 顶不住按主代理口径先报告耗时分布，不私自减点/换形状/跳 locate。

config 覆盖纪律（主代理 #1853 核实事实 6）：只加四挡 speed_gear FAST 压缩运动
墙钟，grip/release settle 保持默认（标定链不吸放，settle=0 会改变接触误差语义）；
另设 vision_backend="opencv"（标定会话检测策略生产口径，detect_frame 按此分支）
与 image_dir=rig 出图目录（finish 探针从证据图读分辨率）。
"""

from __future__ import annotations

import asyncio
import math
import sys
from pathlib import Path

import pytest
import pytest_asyncio

# 本目录 / tests/simulator 入 sys.path（rig testkit 与 render_testkit 符号）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

from calibration_replay import replay_bj1_calibration  # noqa: E402
from linked_rig_testkit import start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402
from test_bj1_layout_rig import default_runtime_config_root  # noqa: E402
from trace_recorder import TraceRecorder  # noqa: E402

from embodied_agent.motion.optical_centering import centered_capture_pose  # noqa: E402
from embodied_agent.vision.surface_geometry import ObservationSurface, build_task_geometry  # noqa: E402
from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402


@pytest.fixture(scope="module")
def runtime_config_root() -> Path:
    """B 层共享：主仓库 runtime_config/（薄包装——解析函数复用 #1850 单一实现，
    fixture 声明须在消费模块，缺失整组 skip 口径同 webgl 门控）。"""
    root = default_runtime_config_root()
    if root is None:
        pytest.skip("主仓库 runtime_config/ 本地资产缺失（可经 EMBODIED_RUNTIME_CONFIG 指定；见 tests/AGENTS.md 登记）")
    return root


@pytest_asyncio.fixture
async def calibration_stack(tmp_path: Path, runtime_config_root: Path):
    """bj1 布局 rig + 标定回放 config 覆盖（四挡 FAST + 标定链路字段）。

    GPU 三件套标记在消费测试上（pytest 不允许 mark fixture；fixture 随测试的
    render_gpu 分组派发，GPU 资源在测试函数内自持口径不变）。
    """
    rig = await start_linked_rig(tmp_path, layout_name="bj1", runtime_root=runtime_config_root)
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    # 标定会话消费的 config 字段（rig 装配缺省不设 vision_backend/image_dir——
    # 标定回放显式对齐生产口径，见模块 docstring）
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)
    try:
        yield rig
    finally:
        await rig.aclose()


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")  # 真 GPU 出图测试同组串行（#926）
@pytest.mark.webgl_gpu  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
@pytest.mark.asyncio
@pytest.mark.timeout(220)
async def test_full_calibration_replay_publishes(tmp_path: Path, calibration_stack) -> None:
    """BJ1 标定整链回放：模块 1 发布真实模型（覆盖合成基线）+ 模块 2 发布平面档案。

    数值带宽含弹簧/接触自然误差（anchor 触摸位 = 示教命令位 + 到位误差）：
    slot_floor ≈0.066（板厚 0.006 + 静止长 0.06）、block_height ≈0.030（等高块）、
    table_touch ≈0.060（台面 + 静止长）；重投影/跨档一致性过闸（finish 内部质量门
    阈值按图宽换算）即隐式事实，数值落断言消息供追踪。
    """
    rig = calibration_stack
    recorder = TraceRecorder()
    result = await replay_bj1_calibration(rig, tmp_path=tmp_path, recorder=recorder)

    # 模块 1：真实发布（指纹变化 = 合成基线被覆盖）
    assert result.point_count == 27, f"confirmed 点数 {result.point_count}（期望 27，见 recorder 扫点记录）"
    assert result.model_fingerprint != result.old_fingerprint, "发布模型指纹与 rig 合成基线相同（未真实发布？）"
    assert result.reprojection_error_px >= 0.0 and result.tier_consistency_px >= 0.0, "质量指标异常"

    # 模块 2：平面档案（触摸链数值带宽，实测值落消息供追踪）
    assert 0.060 <= result.slot_floor_touch_z <= 0.072, f"盘面触摸 {result.slot_floor_touch_z:.4f}"
    assert 0.027 <= result.block_height_m <= 0.033, f"块高 {result.block_height_m:.4f}"
    assert 0.054 <= result.table_touch_z <= 0.066, f"台面触摸 {result.table_touch_z:.4f}"

    # 发布终态：store 侧模型 + 平面档案（#1851 消费入口）。终态指纹 = 平面档案
    # 并入后的指纹（update_plane_archives 重算——模块 1 的 model_fingerprint 是
    # 平面存档缺省时的中间态指纹，两者不同是发布链的正常语义）
    stored = await asyncio.to_thread(rig.store.load)
    assert stored is not None
    assert stored.plane_archives is not None
    assert stored.fingerprint == result.plane_fingerprint
    assert result.model_fingerprint != result.plane_fingerprint
    assert stored.plane_archives.slot_floor_touch_z == pytest.approx(result.slot_floor_touch_z)

    # recorder 留痕：27 条扫点 + 移块记录（顺序可解析）
    sweep_entries = recorder.entries_with("sweep_point")
    assert len(sweep_entries) == 27, f"扫点留痕 {len(sweep_entries)} 条（期望 27）"
    assert [int(e[2].split("index=")[1].split()[0]) for e in sweep_entries] == list(range(27)), (
        "扫点序号应 0..26 顺序完整"
    )
    assert recorder.entries_with("move_block_before") and recorder.entries_with("move_block_after")

    print(
        f"[trace] anchor 实测 z={result.anchor_pose_z:.4f}；重投影 {result.reprojection_error_px}px / "
        f"跨档一致性 {result.tier_consistency_px}px；盘面 {result.slot_floor_touch_z:.4f} / "
        f"块高 {result.block_height_m:.4f} / 台面 {result.table_touch_z:.4f}；warnings={result.warnings}"
    )


# ─── 15° 挂装倾斜场景（#1882）：从标定起的整链 ───

# 解算精度带宽（米，#1884 暴露式探针）：生产择块 + 单帧解算 vs 世界真值。实测
# 分布（15° 倾斜）：视野中心块 0.4~0.6mm、杂波帧（印刷框同框）hint 择块后 0.6mm、
# 画幅边缘块最坏 ~6mm（单应条件数随主距增大劣化——任务抓取前有归中双拍二次
# 精拍补偿，边角单帧误差不直接进抓取）。8mm 带宽 = 边角物理特性 + 余量，
# 锁的是「择错目标/模型错档」（量级 cm+），不是毫米级数值漂移
_TILT_SOLVE_TOL_M = 0.008


@pytest_asyncio.fixture
async def tilted_calibration_stack(tmp_path: Path, runtime_config_root: Path):
    """15° 相机倾斜 rig（#1882）：挂装 camera_rx=15°，其余与 calibration_stack 同构。

    倾斜自洽由重锚承担（视轴落点版 `_camera_xy`）：布局锚到歪相机实际看向的
    台面点，归中落点回到示教包络附近——步长/可达性与零倾斜同口径。
    """
    rig = await start_linked_rig(tmp_path, layout_name="bj1", runtime_root=runtime_config_root, camera_tilt_deg=15.0)
    rig.config.speed_gear_hover = "FAST"
    rig.config.speed_gear_descend = "FAST"
    rig.config.speed_gear_ascend = "FAST"
    rig.config.speed_gear_travel = "FAST"
    rig.config.vision_backend = "opencv"
    rig.config.image_dir = str(rig.image_dir)
    try:
        yield rig
    finally:
        await rig.aclose()


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")  # 真 GPU 出图测试同组串行（#926）
@pytest.mark.webgl_gpu  # GPU 串行组标记（#902）
@pytest.mark.asyncio
@pytest.mark.timeout(220)
async def test_tilted15_calibration_replay_and_solve_accuracy(tmp_path: Path, tilted_calibration_stack) -> None:
    """15° 倾斜下从标定起的整链（#1882）：locate/扫点/斜角自检（真实抓放）→ 发布，
    再以发布模型在源区实拍反解 vs 世界真值锁解算精度。

    斜角自检的抓放残差闸在回放内部断言（passed=True）；平面 z 链与倾斜无关
    （锚定接触/测量输入都不经相机），带宽与零倾斜用例一致。
    """
    rig = tilted_calibration_stack
    recorder = TraceRecorder()
    result = await replay_bj1_calibration(rig, tmp_path=tmp_path, recorder=recorder)

    # 标定质量：发布成功（指纹覆盖合成基线）。点数容忍 27→25：倾斜 15° 的
    # FOV 足迹随扫点方格漂移，最远边角点可掉出视野（掉点不阻断——质量闸
    # （重投影/跨档一致性/自检）在 finish 内部把关，带病模型会被拒发）
    assert result.point_count >= 25, f"confirmed 点数 {result.point_count}（倾斜掉点超出容忍）"
    assert result.model_fingerprint != result.old_fingerprint, "发布模型指纹与 rig 合成基线相同（未真实发布？）"

    # 平面档案带宽（测量输入制：块高恒 0.030；盘面/台面 z 链不随倾斜变化）
    assert 0.060 <= result.slot_floor_touch_z <= 0.072, f"盘面 {result.slot_floor_touch_z:.4f}"
    assert 0.027 <= result.block_height_m <= 0.033, f"块高 {result.block_height_m:.4f}"
    assert 0.054 <= result.table_touch_z <= 0.066, f"台面 {result.table_touch_z:.4f}"

    # ── 暴露式精度/杂波探针（#1884：e2e 暴露的现象必须断言，不得跳过）──
    # 主机位（源区观察位，生产归中原语瞄准簇心）逐色实拍，三类现象各自显式断言：
    # ① 恰一检出 → transform 反解 vs 世界真值（解算精度）；
    # ② 0 检出（倾斜 FOV 足迹漂移把块挤出画面）→ 生产语义 = 站位备位重找：
    #    第二机位对块真值归中后必须检出且精度达标；
    # ③ ≥2 检出（托盘槽位印刷同色框入镜，默认阈值已知杂波）→ 生产任务侧择块
    #    （find_block_detailed + 建图先验 hint）必须选中真块——盲取面积序会选错
    #    （#1882 实测印刷框胜出、解算偏 300mm，#1884 标定链已改先验就近）。
    stored = await asyncio.to_thread(rig.store.load)
    assert stored is not None and stored.plane_archives is not None
    geometry = build_task_geometry(stored)  # 生产唯一实现：T/S/H 与接触面语义
    model = geometry.model
    plane_touch_z = geometry.contact_z(ObservationSurface.SOURCE_BLOCK)
    source_base = rig.waypoints.get(SOURCE_AREA_OBS)
    table_blocks = [rig.world.block_pose(b) for b in rig.world.blocks]
    cluster = (
        sum(p.x for p in table_blocks) / len(table_blocks),
        sum(p.y for p in table_blocks) / len(table_blocks),
    )
    primary_pose = centered_capture_pose(model, source_base, cluster, plane_touch_z)
    await rig.robot_service.move_to(primary_pose)
    pose = await rig.robot_service.get_pose()
    worst_m = 0.0
    measured: list[str] = []
    for block in rig.world.blocks:
        color = block.color.value
        truth = rig.world.block_pose(block)
        selection = await rig.vision.find_block_detailed(
            color, pose, waypoint=SOURCE_AREA_OBS, hint_xy=(truth.x, truth.y)
        )
        framing = "primary"
        if selection.selected is None:
            # ② 0 检出（倾斜 FOV 足迹把块挤出画面）→ 生产语义 = 站位备位重找：
            #    对块真值归中的第二机位必须检出（不跳过、不放宽）
            backup_pose = centered_capture_pose(model, source_base, (truth.x, truth.y), plane_touch_z)
            await rig.robot_service.move_to(backup_pose)
            pose = await rig.robot_service.get_pose()
            selection = await rig.vision.find_block_detailed(
                color, pose, waypoint=SOURCE_AREA_OBS, hint_xy=(truth.x, truth.y)
            )
            framing = "backup"
            await rig.robot_service.move_to(primary_pose)
            pose = await rig.robot_service.get_pose()
        assert selection.selected is not None, (
            f"倾斜下 {color} 生产择块未选出目标（{framing} 机位，候选 {[c.reason for c in selection.candidates]}）"
        )
        solved = (selection.selected.x, selection.selected.y)
        selection_error_m = math.hypot(solved[0] - truth.x, solved[1] - truth.y)
        worst_m = max(worst_m, selection_error_m)
        measured.append(
            f"{color}@{framing}:{selection_error_m * 1000:.1f}mm"
            f"(reason={selection.selection_reason},cands={len(selection.candidates)})"
        )
    assert len(measured) == len(rig.world.blocks), "全部块必须经生产择块路径测量（无跳过）"
    assert worst_m <= _TILT_SOLVE_TOL_M, f"15° 倾斜下择块+解算最坏误差 {worst_m * 1000:.2f}mm（{'; '.join(measured)}）"
    print(
        f"[tilt15] 重投影 {result.reprojection_error_px}px / 跨档一致性 {result.tier_consistency_px}px；"
        f"生产择块+解算（{len(measured)} 块全覆盖）最坏 {worst_m * 1000:.2f}mm；{' '.join(measured)}"
    )
