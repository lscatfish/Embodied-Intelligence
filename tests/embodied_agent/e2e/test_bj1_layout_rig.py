# SPDX-License-Identifier: Apache-2.0
"""BJ1/BJ1-3 真机布局与 runtime 航点回放测试（#1850）。

两层拆分（#1850 票内定案）：

- **A 层无渲染快测**（不起 rig、不打 webgl 标记，目标 <5s）：布局 fixture 块集
  校验、runtime 三点位解析、fixture 应用到 default_world 的装配链（apply_layout →
  apply_block_heights 等高 30mm）、九块几何约束纯计算（互距/台面界/板卡矩形/源区
  FOV——fixture 数值改动的守门断言，微调摆位必须先过这里）。
- **B 层 webgl_gpu 慢测**（函数级三件套标记：skipif + xdist_group("render_gpu") +
  webgl_gpu；本模块因此是混合模块，走 conftest `_render_gpu_item_lock` 按测试持
  机器锁，GPU 资源由测试函数内 start_linked_rig 自持）：rig 消费 fixture + runtime
  航点全量示教的装配断言、九块可见性渲染帧 + OpenCV 检出抽验。

预算口径：A 层纯数据/几何计算毫秒级；B 层单测 @pytest.mark.timeout(120)——rig
冷启动（WebGL 预热 ~7s）+ runtime 观察位运动（time_scale=100 压缩）+ 渲染帧稳态
毫秒级 + 多色检测（to_thread），与 test_finals_assembly 同预算族（硬顶 220s）。

runtime 配置消费口径（#1850）：主仓库 runtime_config/ 为 gitignored 本地资产，
经 `default_runtime_config_root()` 解析（环境变量 EMBODIED_RUNTIME_CONFIG 显式
指定，缺省经 git rev-parse --git-common-dir 定位主仓库根）；缺失时 B 层整组
skip（环境在线性守卫，口径同 webgl_available 门控，tests/AGENTS.md 登记）。
真机示教姿态四元数相对仿真 FLANGE_DOWN 带绕工具轴 ≈−90° 方位差——渲染相机随
法兰刚体随动、检出抽验走 detect_multi_sync 纯像素检测面；解算链路（绝对坐标
+ 姿态守卫）归 #1853 真实标定回放批次，本票不覆盖。
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

# 本目录 / tests/simulator 入 sys.path（rig testkit 与 render_testkit 符号，
# 同 test_finals_assembly 跨目录复用先例）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

import linked_rig_testkit as rig_kit  # noqa: E402
from linked_rig_testkit import (  # noqa: E402
    BJ1_LAYOUT_FIXTURE_ROOT,
    load_layout_fixture,
    load_runtime_bj1_waypoints,
    start_linked_rig,
)
from render_testkit import webgl_available  # noqa: E402

from robot_protocol.pose import RobotPose  # noqa: E402
from simulator.render.camera import VirtualCamera  # noqa: E402
from simulator.world.entities import (  # noqa: E402
    CARD_HALF_X,
    CARD_HALF_Y,
    EXTRA_BLOCK_COLORS,
    PLATE_HALF_X,
    PLATE_HALF_Y,
    SLOT_COLORS,
    BlockColor,
    BlockState,
)
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, default_world  # noqa: E402
from simulator.world.world import TABLE_HALF_EXTENT  # noqa: E402

# 用户裁决 2026-09-18：#1849 链新增 e2e 包整体不进 CI——A 层 4 快测虽无渲染，
# 与 B 层同门控（复用 webgl_available() 同源判定）；本地全量唯一验收口径
# （tests/AGENTS.md「skipif 登记」）。B 层测试自带的函数级三件套保持不动
# （xdist_group/webgl_gpu 组标记仍需逐函数挂）。
pytestmark = pytest.mark.skipif(
    not webgl_available(),
    reason="用户裁决 2026-09-18：本 e2e 包（含纯逻辑快测）整体不进 CI，本地全量唯一验收口径",
)

# ─── 源区观察位（runtime 真机示教 source_area_obs 值固化，可见性守卫基准） ───
# 注意：本常量是 runtime 示教值的**同源快照**（A 层不得依赖 gitignored 本地资产），
# 真机重示教（#1854 路径）后不会自动跟随、也不会失败——重示教落改时须人工同步
# 本快照，否则九块 FOV 守门断言静默失去意义（Spec 评审 P2-4）
# 示教姿态相对 FLANGE_DOWN 绕工具轴 ≈−90° 方位差 → 渲染帧 u 对应基 −Y、v 对应
# 基 −X；光心随 simulator.yaml mount 偏移（#1903 起 rig 消费文件值）。v 向（基 X）视场半宽
# = z·tan(47.896°/2)×(2048/3072) ≈ 0.083（#1904 实机 FOV）——新三块可见性断言直接走 VirtualCamera 生产投影
# （单一事实源，不手打 FOV 矩形）；曾按「u=X/v=Y 方形 FOV」手算导致 cyan/pink
# 构造位完全出帧（#1850 实测发现，详见交付报告）。
_SOURCE_OBS_FLANGE = RobotPose(
    x=-0.1492019999999996,
    y=0.14156533333333332,
    z=0.28025499999999987,
    qw=0.0006080000746982858,
    qx=0.7069490868550632,
    qy=-0.7072640868937637,
    qz=-0.00036100004435210716,
)

# 台面散块中心距余量（米）：≥ 各自半边长和 + 2mm（#1850 硬约束）
_BLOCK_CLEARANCE = 0.002

# 绿/紫板上块底高语义（bj1 存档：绿/紫在托盘板上，底高 = 板厚 0.006；apply_layout
# 沉降有自然微差，断言容差 ±0.003）
_PLATE_BOTTOM_Z = 0.006
_BOTTOM_Z_TOLERANCE = 0.003

# 六色 30mm / 青/粉/棕 28mm 块半边长（米）
_HALF_EDGE_BY_KIND = {**{color: 0.015 for color in SLOT_COLORS}, **{color: 0.014 for color in EXTRA_BLOCK_COLORS}}

# ─── A 层：无渲染快测 ───


def test_load_layout_fixture_block_sets() -> None:
    """fixture 块集校验：bj1 恰六色、bj1-3 九色含青/粉/棕；参数错配 ValueError。

    错误路径不造假布局档（#1850 口径）：load_layout_fixture 的 ValueError 用
    nine_blocks 参数与 fixture 块集的错配覆盖；JSON 层缺档/坏档路径归
    LayoutStore 既有测试（tests/simulator），此处不重复锁。
    """
    bj1 = load_layout_fixture("bj1", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=False)
    assert {block.color for block in bj1.blocks} == set(SLOT_COLORS)

    bj1_3 = load_layout_fixture("bj1-3", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=True)
    assert {block.color for block in bj1_3.blocks} == set(SLOT_COLORS) | set(EXTRA_BLOCK_COLORS)

    with pytest.raises(ValueError, match="九块期望"):
        load_layout_fixture("bj1", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=True)
    with pytest.raises(ValueError, match="六块期望"):
        load_layout_fixture("bj1-3", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=False)


def test_load_runtime_bj1_waypoints(tmp_path: Path) -> None:
    """runtime 三点位解析：tmp 自造 JSON（格式 = WaypointManager 持久化同构）→
    RobotPose 斺言；缺任一点位 → ValueError 且消息列缺名。"""
    quat = (0.000608, 0.70695, -0.70726, -0.000361)
    poses = {
        "bj1-obj-up": (-0.1492, 0.1416, 0.0903),
        "bj1-tg": (-0.1492, -0.1544, 0.0663),
        "bj1-tg-down-up": (-0.1652, -0.1739, 0.0958),
    }
    payload = {
        name: {
            "x": x,
            "y": y,
            "z": z,
            "qw": quat[0],
            "qx": quat[1],
            "qy": quat[2],
            "qz": quat[3],
            "note": "",
            "pinned": False,
        }
        for name, (x, y, z) in poses.items()
    }
    path = tmp_path / "waypoints.json"
    path.write_text(json.dumps(payload), encoding="utf-8")

    loaded = load_runtime_bj1_waypoints(path)
    assert set(loaded) == set(poses)
    for name, (x, y, z) in poses.items():
        pose = loaded[name]
        assert (pose.x, pose.y, pose.z) == (x, y, z)
        assert pose.quaternion == pytest.approx(quat)

    del payload["bj1-tg"]
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="bj1-tg"):
        load_runtime_bj1_waypoints(path)


@pytest.mark.parametrize(
    ("layout_name", "nine_blocks"),
    [("bj1", False), ("bj1-3", True)],
)
def test_fixture_applies_to_default_world(layout_name: str, nine_blocks: bool) -> None:
    """fixture 应用装配链（照抄 runner 启动顺序 default_world → apply_layout →
    apply_block_heights）：应用成功且全部等高 30mm（apply 后块 height 回退 edge，
    青/粉/棕 0.028 由 apply_block_heights 修回——高度进入世界的唯一通道）。"""
    data = load_layout_fixture(layout_name, layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=nine_blocks)
    world = default_world(seed=rig_kit.SEED, nine_blocks=nine_blocks)
    world.apply_layout(data)
    world.apply_block_heights({block.color: DEFAULT_BLOCK_HEIGHT for block in world.blocks})
    for block in world.blocks:
        assert abs(block.height - DEFAULT_BLOCK_HEIGHT) < 1e-9


def test_bj1_3_extra_blocks_geometry() -> None:
    """bj1-3 九块几何硬约束（纯计算 + 生产投影，fixture 数值守门）：

    - 三新块（青/粉/棕）彼此及与六块中心距 ≥ 各自半边长和 + 2mm（六色 30mm 块
      半边 0.015、青/粉/棕 28mm 块半边 0.014）；
    - 全部块角点不落托盘板/任务卡矩形内（块 ≪ 板/卡尺度，不可能无角点相交地
      横跨矩形两侧，角点包含测试充分）；
    - 新三块顶面中心 + 四角完整落在 source_area_obs 渲染帧内（VirtualCamera 生产
      投影，单一事实源不手打 FOV 矩形）——四角完整是 OpenCV 检出四角拟合的前提。
      六块真机存档数据不设此约束：实测 green/orange 中心在帧内但块体被帧缘裁切
      致检出失败（runtime 示教位对 bj1 六块本身的 FOV 缺口，真实发现 #1850
      交付报告记录，留给生产序列视觉搜索消化）；
    - 全部块工作台局部坐标在台面界限（±TABLE_HALF_EXTENT）内。
    """
    data = load_layout_fixture("bj1-3", layout_root=BJ1_LAYOUT_FIXTURE_ROOT, nine_blocks=True)
    half_edge = _HALF_EDGE_BY_KIND
    workbench_x, workbench_y, _ = data.workbench

    blocks = {block.color: block.pose3d for block in data.blocks}

    # 1) 互距约束（中心距 ≥ 半边长和 + 余量）
    colors = sorted(blocks, key=lambda c: c.value)
    for i, first in enumerate(colors):
        for second in colors[i + 1 :]:
            p1, p2 = blocks[first], blocks[second]
            distance = math.hypot(p1.x - p2.x, p1.y - p2.y)
            required = half_edge[first] + half_edge[second] + _BLOCK_CLEARANCE
            assert distance >= required, (
                f"{first.value}/{second.value} 中心距 {distance:.4f} < 半边和+余量 {required:.4f}"
            )

    # 2) 板/卡旋转矩形不压（块角点 → 矩形局部系包含测试）
    rects = [  # (名, 基系中心 x, y, yaw, 半 x, 半 y)
        ("plate", workbench_x + data.tray[0], workbench_y + data.tray[1], data.tray[2], PLATE_HALF_X, PLATE_HALF_Y),
        *(
            (
                f"card{card.slot_index}",
                workbench_x + card.x,
                workbench_y + card.y,
                card.yaw,
                CARD_HALF_X,
                CARD_HALF_Y,
            )
            for card in data.cards
        ),
    ]
    for color, pose in blocks.items():
        yaw = 2.0 * math.atan2(pose.qz, pose.qw)  # 直立块：绕基系 Z 的 yaw
        half = half_edge[color]
        cos, sin = math.cos(yaw), math.sin(yaw)
        corners = [
            (pose.x + cos * dx - sin * dy, pose.y + sin * dx + cos * dy)
            for dx, dy in ((half, half), (half, -half), (-half, -half), (-half, half))
        ]
        for rect_name, rx, ry, ryaw, rhalf_x, rhalf_y in rects:
            rcos, rsin = math.cos(ryaw), math.sin(ryaw)
            for cx, cy in corners:
                dx, dy = cx - rx, cy - ry
                local_x, local_y = rcos * dx + rsin * dy, -rsin * dx + rcos * dy
                assert not (abs(local_x) <= rhalf_x and abs(local_y) <= rhalf_y), (
                    f"{color.value} 角点 ({cx:.3f}, {cy:.3f}) 压入 {rect_name} 矩形"
                )

    # 3) 新三块顶面中心 + 四角完整在 source_area_obs 帧内（生产投影；块高 = 直立
    #    z(半高) + height/2 = 顶面，对角半径含旋转保守取 √2×半边）
    world = default_world(seed=rig_kit.SEED, nine_blocks=True)
    world.apply_layout(data)
    world.toolhead.flange = _SOURCE_OBS_FLANGE
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    frame = camera.frame_from_world_snapshot(world.render_snapshot())
    for color in EXTRA_BLOCK_COLORS:
        pose = blocks[color]
        top_z = pose.z + DEFAULT_BLOCK_HEIGHT / 2
        diagonal = half_edge[color] * math.sqrt(2.0)
        yaw = 2.0 * math.atan2(pose.qz, pose.qw)
        points = [(pose.x, pose.y, top_z)] + [
            (pose.x + diagonal * math.cos(yaw + t), pose.y + diagonal * math.sin(yaw + t), top_z)
            for t in (0.0, math.pi / 2, math.pi, 3 * math.pi / 2)
        ]
        for point in points:
            pixel = camera.project(view, point)
            assert pixel is not None, f"{color.value} 出投影锥"
            u, v = pixel
            assert 0 <= u <= frame.width and 0 <= v <= frame.height, (
                f"{color.value} 基系 ({point[0]:.3f}, {point[1]:.3f}) 投影 ({u:.0f}, {v:.0f}) 出帧"
                f"（帧 {frame.width}x{frame.height}）"
            )

    # 4) 台面界（工作台局部；workbench yaw=0，平移即局部系）
    for color, pose in blocks.items():
        local_x, local_y = pose.x - workbench_x, pose.y - workbench_y
        assert abs(local_x) <= TABLE_HALF_EXTENT and abs(local_y) <= TABLE_HALF_EXTENT, color.value


# ─── runtime 配置根解析（B 层共享 fixture） ───


def default_runtime_config_root() -> Path | None:
    """主仓库 runtime_config 根（gitignored 本地资产）定位；找不到返回 None。

    优先环境变量 EMBODIED_RUNTIME_CONFIG（指向 runtime_config 目录本身）；
    缺省经 `git rev-parse --git-common-dir` 定位主仓库根再拼 runtime_config
    （worktree 内运行时 common-dir 即主仓库 .git）。目录不存在 → None（B 层整组
    skip 的守卫条件）。
    """
    env = os.environ.get("EMBODIED_RUNTIME_CONFIG")
    if env:
        root = Path(env)
        return root if root.is_dir() else None
    try:
        cwd = Path(__file__).resolve().parent
        proc = subprocess.run(
            ["git", "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
            timeout=10,
            cwd=cwd,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    # git 输出相对子进程 CWD（主仓库下为 ../../../.git，worktree 下为绝对路径）；
    # 必须以该 CWD 为基准 resolve——按 pytest 进程 CWD 解析会把主仓库根误判为盘根
    common_dir = (cwd / proc.stdout.strip()).resolve()
    root = common_dir.parent / "runtime_config"
    return root if root.is_dir() else None


@pytest.fixture(scope="module")
def runtime_config_root() -> Path:
    """B 层共享：主仓库 runtime_config/ 目录（真机示教点位本地资产）。

    缺失时整组慢测 skip（环境在线性守卫，口径同 webgl_available 门控，
    tests/AGENTS.md「skipif 登记」）。
    """
    root = default_runtime_config_root()
    if root is None:
        pytest.skip("主仓库 runtime_config/ 本地资产缺失（可经 EMBODIED_RUNTIME_CONFIG 指定；见 tests/AGENTS.md 登记）")
    return root


# ─── B 层：webgl_gpu 慢测（函数级三件套标记，混合模块走 _render_gpu_item_lock） ───


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")  # 真 GPU 出图测试同组串行（#926）
@pytest.mark.webgl_gpu  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
@pytest.mark.asyncio
@pytest.mark.timeout(120)
async def test_bj1_rig_loads_layout_and_waypoints(tmp_path: Path, runtime_config_root: Path) -> None:
    """bj1 rig：fixture 布局 + runtime 航点全量示教装配断言。

    runtime 点位与 bj1 布局几何自洽（已核对口径，注释留痕）：bj1-tg z≈0.0663
    = 托盘板厚 0.006 + SUCTION_REST_LENGTH 0.06 的盘面触摸位；bj1-tg-down-up
    z≈0.0958 = 托盘上绿块顶（0.006+0.030）+ 0.06；bj1-obj-up z≈0.0903 = 台面
    块顶 0.030 + 0.06。存档绿/紫 pose3d.z≈0.021（= 板厚+半高，xy 在托盘板
    矩形上——**#1853 标定回放 anchor 语义的根基**）、其余四块 z≈0.015（台面）。
    """
    rig = await start_linked_rig(tmp_path, layout_name="bj1", runtime_root=runtime_config_root)
    try:
        # runtime 全量示教：三点位与 load_runtime_bj1_waypoints 同值（同 JSON 源）
        expected = load_runtime_bj1_waypoints(runtime_config_root / "waypoints.json")
        for name, pose in expected.items():
            assert rig.waypoints.get(name) == pose, name

        blocks = {block.color: block for block in rig.world.blocks}
        # 底高：绿/紫在托盘板上（≈0.006 板厚），其余四块台面（≈0）；沉降微差 ±0.003
        for color in (BlockColor.GREEN, BlockColor.PURPLE):
            assert abs(blocks[color].z - _PLATE_BOTTOM_Z) <= _BOTTOM_Z_TOLERANCE, (
                f"{color.value} 板上底高 {blocks[color].z:.4f}"
            )
        for color in SLOT_COLORS:
            if color not in (BlockColor.GREEN, BlockColor.PURPLE):
                assert abs(blocks[color].z) <= _BOTTOM_Z_TOLERANCE, f"{color.value} 台面底高 {blocks[color].z:.4f}"
        for block in rig.world.blocks:
            assert abs(block.height - DEFAULT_BLOCK_HEIGHT) < 1e-9

        # trace 性记录（几何再推导，不强锁枚举）：bj1 绿块落在托盘哪个槽
        green = blocks[BlockColor.GREEN]
        print(
            f"[trace] bj1 绿块 ({green.x:.4f}, {green.y:.4f}) → tray.slot_at = {rig.world.tray.slot_at(green.x, green.y)}"
        )
    finally:
        await rig.aclose()


@pytest.mark.skipif(
    not webgl_available(),
    reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
)
@pytest.mark.xdist_group("render_gpu")  # 真 GPU 出图测试同组串行（#926）
@pytest.mark.webgl_gpu  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
@pytest.mark.asyncio
@pytest.mark.timeout(120)
async def test_bj1_3_rig_nine_blocks(tmp_path: Path, runtime_config_root: Path) -> None:
    """bj1-3 rig：九块全台面 + 源区观察位渲染帧 + OpenCV 检出抽验。

    观察位用 runtime 示教 source_area_obs（法兰 (−0.149, 0.1416, 0.280)，绕工具轴
    −90° 姿态）——渲染相机随法兰刚体随动。检出抽验走 detect_multi_sync（公开检测
    面，一次 imread 多色共享预处理）+ 黄（六色代表）/蓝/青（新色代表）：

    - **绿/橙不抽验**：两块中心在帧内但块体被帧缘裁切（帧 v 向 = 基 −X，视场半宽
      仅 ~0.107），四角拟合失败检出 0——runtime 示教位对 bj1 六块的 FOV 缺口
      （#1850 实测真实发现，留给生产序列视觉搜索消化，交付报告记录）；
    - **粉/紫不抽验**：2026-09-18 色卡标准后粉/紫已 V 互斥可检，本测试保守
      未扩抽验（场景行为锁定，见 e2e/AGENTS.md 词条同口径）；
    - **青不抽验（2026-09-24）**：本 rig 无颜色档案走默认阈值域，而默认域青
      H(70,110) 与蓝 H(91,130) 重叠——参照白点归一后青块中位 H≈90、麻点纹理尾部
      越过 91，多色仲裁（#1871 同块认领按域距离，无档案时字母序兜底）把青块判给
      蓝（实测 cyan 0 / blue 2）。带档案的青检出覆盖在 `test_sim_color_standard.py`
      九色锁色（中心对齐 + 域互斥矩阵）与 sim_chain rig（逐站位采样的档案链）；
    - 解算链路（绝对坐标 + 姿态守卫）归 #1853 真实标定回放批次。
    """
    rig = await start_linked_rig(tmp_path, layout_name="bj1-3", runtime_root=runtime_config_root)
    try:
        assert len(rig.world.blocks) == 9
        for block in rig.world.blocks:
            assert block.state is BlockState.ON_TABLE, block.color.value
            assert abs(block.height - DEFAULT_BLOCK_HEIGHT) < 1e-9, block.color.value

        await rig.robot_service.goto_waypoint("source_area_obs")
        frame = await rig.vision.capture_task_card()
        assert Path(frame).is_file()

        # 人工视觉验收帧（断言消息带路径；tmp 随测试目录留存）
        visible_copy = tmp_path / "visibility_source.jpg"
        shutil.copyfile(frame, visible_copy)

        # OpenCV 检出抽验（CPU 密集 → to_thread，不阻塞事件循环）
        result = await asyncio.to_thread(
            rig.backend.detect_multi_sync,
            str(visible_copy),
            ["yellow", "blue"],
            "source_area_obs",
        )
        for color in ("yellow", "blue"):
            detections, _profile_state = result[color]
            assert len(detections) >= 1, f"{color} 未检出（人工验收帧: {visible_copy}）"
    finally:
        await rig.aclose()

