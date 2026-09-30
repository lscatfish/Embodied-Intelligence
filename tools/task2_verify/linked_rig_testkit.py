# SPDX-License-Identifier: Apache-2.0
"""Agent↔Simulator 联动 e2e 全栈 rig 装配 testkit（#697 期 2，联动共享夹具）。

同一功能全仓库单一实现（根 AGENTS.md「同一功能禁止重复实现」），e2e 目录内消费：

- ``test_task2_sim_chain.py``（唯一 e2e 测试，2026-09-25 合并体）。

装配内容：SimWorld(default_world 按真机拍照位反推，法兰初始位姿即标定基准) +
机械臂/视觉双 TCP 服务端（共享同一世界，端口 0 系统分配）+ 相机模型真值
（``camera_ground_truth_testkit`` 合成，含 round-trip 自检）发布进 tmp
CameraModelStore + 真实 RobotClient/VmClient + OpenCVDetectBackend/VisionService/
RobotService/WaypointManager。任务级编排（AgentContext/MotionManager/fake AI 语音）
由各测试文件自行装配，不进本 testkit。

#1850 起支持真机布局回放：``start_linked_rig(layout_name=...)`` 消费受版本控制
布局 fixture（``fixtures/sim_layouts/{bj1,bj1-3}``，真机存档受版本控制化 +
bj1-3 追加青/粉/棕三块）；``runtime_root=`` 消费真机 runtime waypoints.json
（主仓库 gitignored 本地资产，复制进 tmp 全量示教）。数据入口：
``load_layout_fixture``（纯数据 + 块集校验）与 ``load_runtime_bj1_waypoints``
（BJ1 三点位）。

运动墙钟经 time_scale 压缩、插值步频降为 step_hz（Windows 每步 wait_for ~5ms
定时器开销，同 test_e2e_assembly 先例）；WebGL 出图（#752 渲染统一，headless Edge
常驻实例）稳态毫秒级，不再是墙钟大头——但冷启动（浏览器拉起 + 出图页就绪 +
首帧全量纹理下发）本机实测 ~7s，rig 内恒先 capture.prepare() 预热付清（ADR 0025
决策 3 生产同口径，#1014）；无浏览器/GPU 环境由消费方 skipif 门控（tests/AGENTS.md 登记）。
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
import sys
from dataclasses import dataclass, replace
from pathlib import Path

from embodied_agent.camera.store import CameraModelStore, ChangeKind, PlaneArchives
from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.vision.capture import VmFrameSource
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm.client import VmClient
from robot_protocol.pose import RobotPose, rotate_vector
from robot_protocol.waypoint_names import HOME, SOURCE_AREA_OBS, TARGET_AREA_OBS
from simulator.config.mount import ToolheadMount, load_lighting_config, load_toolhead_mount
from simulator.net.robot_server import create_robot_server
from simulator.net.vision_server import create_vision_server
from simulator.render.camera import VirtualCamera, validate_distortion
from simulator.render.capture import CaptureService
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.store.layout_store import LayoutStore
from simulator.store.profile_store import ProfileStore
from simulator.world.entities import (
    EXTRA_BLOCK_COLORS,
    PLATE_THICKNESS,
    SLOT_COLORS,
    LayoutBlock,
    LayoutData,
    ToolHead,
)
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, default_world
from simulator.world.spring import FLANGE_DOWN_QUATERNION, SUCTION_REST_LENGTH
from simulator.world.world import TABLE_HALF_EXTENT, TABLE_SURFACE_Z, SimWorld

# 联动共享 testkit 跨目录复用（同 calibration/vision testkit 互引先例）
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "simulator"))
from camera_ground_truth_testkit import synthesize_ground_truth_model  # noqa: E402
from render_testkit import make_render_state, start_panel_server, stop_panel_server  # noqa: E402

# 固定种子：布局/渲染噪声可复现（world 微扰流与 renderer 噪声各用独立随机源）
SEED = 42
# 时间加速因子：运动墙钟除以它，保证单测 <5s
TIME_SCALE = 100.0
# 插值步进频率（仿真时间轴，Hz）：默认 20 在 Windows 上每步 asyncio.wait_for 吃
# ~5ms 定时器开销、墙钟被步数放大；降为 2 不影响最终到位位姿（同 test_e2e_assembly 先例）
STEP_HZ = 2.0
# 端点执行误差（实机对齐，2026-09-25）：9/24–9/25 实机日志 652 对命令/GETPOSE
# |ΔXY|≤0.141mm 零均值散布（0.1mm 日志量化位下界）→ σ=0.03mm/轴高斯复现；
# 种子固定（执行序确定即误差序列确定）。依据与实现见 MotionExecutor「实机对齐」节
EXEC_ERROR_SIGMA_M = 0.00003

# 方块顶面平面（基坐标系 z，米）：台面 0 + 默认块高（等高，2026-09-27 实测
# 16mm；顶面边长 30/28mm 不表示高度，#1330）
BLOCK_TOP_Z = TABLE_SURFACE_Z + DEFAULT_BLOCK_HEIGHT
# 托盘槽色块平面（基坐标系 z，米）：槽色块画在托盘板上方 0.0005 处
TRAY_FLOOR_Z = PLATE_THICKNESS + 0.0005

# 接触高度语义（#590）：平面高度记为「杯尖贴上该平面时的法兰 Z」=
# 平面基坐标 z + 弹簧静止长（杯尖 = 法兰 − SUCTION_REST_LENGTH）
BLOCK_TOP_TOUCH_Z = BLOCK_TOP_Z + SUCTION_REST_LENGTH
TRAY_FLOOR_TOUCH_Z = TRAY_FLOOR_Z + SUCTION_REST_LENGTH
TABLE_TOUCH_Z = TABLE_SURFACE_Z + SUCTION_REST_LENGTH

# 相机模型真值锚定面 = 托盘盘面上的块顶（生产语义：模块 1 anchor 块置于托盘盘面
# 上触摸，build_task_geometry 按「anchor_touch − 槽底 touch」推块高——旧口径锚定
# 台面散块顶（0.03）会推出块高 0.09−0.0665=0.0235（≠0.03），S+2H 叠放复检平面
# 误差随层数翻倍（12.5mm）→ 叠放中心偏移超门（issue #1816 工包G 实测定位，测试
# 侧锚定修正，生产算法零改动）。等高（实测 16mm）下板上块顶 = 槽底平面 + 默认块高。
# BLOCK_TOP_Z/BLOCK_TOP_TOUCH_Z 仍作世界真值口径（台面散块顶面）供断言消费。
ANCHOR_PLANE_Z = TRAY_FLOOR_Z + DEFAULT_BLOCK_HEIGHT  # 0.0031 + 0.016 = 0.0191
ANCHOR_TOUCH_Z = ANCHOR_PLANE_Z + SUCTION_REST_LENGTH

# ─── 任务二观察位（rig 场景数据，test_task2_linked_flow / test_finals_assembly 共用） ───

# 观察悬停高度（基坐标系 z，米）：视野半宽 ≈0.21m（test_assembly_smoke 同款口径）
OBSERVE_Z = 0.4


def down_pose(x: float, y: float) -> RobotPose:
    """观察位（法兰朝下工作姿态，docs/design/coordinate-system.md §1）。"""
    return RobotPose(
        x=x,
        y=y,
        z=OBSERVE_Z,
        qw=FLANGE_DOWN_QUATERNION[0],
        qx=FLANGE_DOWN_QUATERNION[1],
        qy=FLANGE_DOWN_QUATERNION[2],
        qz=FLANGE_DOWN_QUATERNION[3],
    )


def flange_xy_for_optical_center(
    center_xy: tuple[float, float],
    orientation: tuple[float, float, float, float],
    mount: ToolheadMount | ToolHead,
) -> tuple[float, float]:
    """光心对准 center_xy 的法兰 xy：安装偏移经 orientation 旋转后反减。

    生产外参公式（render/camera._view_from_parts：光心 = 法兰 + R_flange·安装偏移）
    的 xy 逆运算；z 不反解（观察位 z 由调用方按视野/可达性显式给，camera_dz 不进
    本式）。mount 必须与被测世界同源（本 testkit = simulator.yaml，#1903）——
    偏移硬编码会随 yaml 改值静默漂移（本票修复前 0.10 字面量即此教训）。
    """
    moved = rotate_vector(orientation, (mount.camera_dx, mount.camera_dy, 0.0))
    return center_xy[0] - moved[0], center_xy[1] - moved[1]


# 任务二观察位定值：光心落点（基系）− mount 安装偏移反算法兰（mount 消费
# simulator.yaml 同一 loader——#1903 起 rig 与生产 embodied-sim 同路径，偏移随
# yaml 自动跟随；推导见 test_task2_linked_flow 模块 docstring；九块模式沿用——
# 追加三色散摆全部落在源区 FOV 内）：源区正对蓝块、目标区正对托盘中心、任务卡位
# 正对任务卡2。
# 源位 z=0.46（#1904 实机 FOV 47.9° 重调：OBSERVE_Z=0.40 下 red/yellow/green/purple
# 四角越帧缘 −109px；0.46 九块全帧内且最远块（青）归中位距基座 0.884m 贴工作半径
# 0.8865m 内——0.50 时归中位 0.906m 出半径 IK_FAIL；与真机「视场收窄就往高示教」
# 同一动作，高度受最远块归中可达性钳制）
_RIG_MOUNT = load_toolhead_mount()
_SOURCE_OBS_CENTER_XY = (-0.602, -0.018)
_TARGET_OBS_CENTER_XY = (-0.322, -0.018)
_TASK_CARD_OBS_CENTER_XY = (-0.452, -0.178)
SOURCE_OBS_POSE = replace(
    down_pose(*flange_xy_for_optical_center(_SOURCE_OBS_CENTER_XY, FLANGE_DOWN_QUATERNION, _RIG_MOUNT)), z=0.46
)
TARGET_OBS_POSE = down_pose(*flange_xy_for_optical_center(_TARGET_OBS_CENTER_XY, FLANGE_DOWN_QUATERNION, _RIG_MOUNT))
TASK_CARD_OBS_POSE = down_pose(
    *flange_xy_for_optical_center(_TASK_CARD_OBS_CENTER_XY, FLANGE_DOWN_QUATERNION, _RIG_MOUNT)
)

# ─── BJ1/BJ1-3 真机布局 fixture（#1850） ───

# 受版本控制布局 fixture 根目录（真机存档数据从主仓库 gitignored 的
# data/sim_layouts/ 复制受版本控制化；bj1-3 的青/粉/棕三块为本票构造）
# 布局 fixture 根公开常量（Standards 评审 P1-2 单一定义处）：testkit 与消费测试
# （test_bj1_layout_rig / test_task2_parsed_flow）共用，不各自推导
BJ1_LAYOUT_FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sim_layouts"

# 材质档案 fixture 根（激活 profile 随库；来源 data/sim_profiles 受版本控制化，
# 与 BJ1_LAYOUT_FIXTURE_ROOT 同理——verify 不依赖主仓库 gitignored 本地资产）
SIM_PROFILES_FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "sim_profiles"

# runtime waypoints.json 中 BJ1 链路消费的三点位（真机示教，缺一不可）
_BJ1_RUNTIME_WAYPOINT_NAMES = ("bj1-obj-up", "bj1-tg", "bj1-tg-down-up")


def reanchor_layout_to_waypoints(data: LayoutData, world: SimWorld, waypoints: WaypointManager) -> LayoutData:
    """真机 obs 重锚：runtime 示教点位变动后把 fixture 布景平移到当前 obs 视野下。

    fixture 冻结于示教当时的真机几何（块簇/托盘位是档案数据），真机挪桌重教
    source/target obs 后两者脱同步——obs 首帧拍到空桌面（2026-09-19 实测，联动
    e2e 全组 setup 失败）。重锚规则：**台面块簇**平移到 ``source_area_obs`` 相机
    落点正下（簇心对落点）、**托盘组**（托盘 + 板上块 + 任务卡）平移到
    ``target_area_obs`` 相机落点正下（盘心对落点）；组内相对位形保持 fixture
    原样（簇内间距/槽位关系/卡位关系是真机档案，不重构）；工作台不动。z/yaw
    全部不动（高度语义与档案朝向不受重锚影响）。

    板上块判据 = 块基系 XY 落在托盘板矩形内（板半宽 + 10mm 容差）。越界防护
    该抛就抛：重锚后台面块出工作台面界、或托盘板压到任一台面块，均 ValueError。
    """
    src_obs = waypoints.get(SOURCE_AREA_OBS)
    tgt_obs = waypoints.get(TARGET_AREA_OBS)
    if src_obs is None or tgt_obs is None:
        raise ValueError(f"runtime 航点缺少重锚基准观察位（需 {SOURCE_AREA_OBS}/{TARGET_AREA_OBS}）")

    camera = VirtualCamera()

    def _camera_xy(pose: RobotPose) -> tuple[float, float]:
        """观察位的「相机落点」= 视轴与台面（z=0）交点（#1882 倾斜自洽）。

        零倾角下视轴竖直、交点 = 光心 xy（现行口径不变）；挂装倾斜时布局锚到
        歪相机实际看向的台面点——归中（块到主点）落点回到示教位姿附近，不会把
        臂推出 AUBO 包络。相机基向量取 rotation 列（cam = Rᵀ·world 惯例）。
        """
        view = camera.view_from_toolhead(replace(world.toolhead, flange=pose))
        eye = view.center
        t = -eye[2] / view.rotation[2, 2]  # eye + t·ẑ_cam 落到 z=0（ẑ_cam 朝下为负）
        return (eye[0] + t * view.rotation[0, 2], eye[1] + t * view.rotation[1, 2])

    bx, by, byaw = data.workbench
    bcos, bsin = math.cos(byaw), math.sin(byaw)
    tx, ty, tyaw = data.tray
    tray_base = (bx + bcos * tx - bsin * ty, by + bsin * tx + bcos * ty)
    plate = world.tray.plate
    plate_cos, plate_sin = math.cos(byaw + tyaw), math.sin(byaw + tyaw)

    def _on_plate(x: float, y: float, *, margin: float) -> bool:
        dx, dy = x - tray_base[0], y - tray_base[1]
        lx = plate_cos * dx + plate_sin * dy
        ly = -plate_sin * dx + plate_cos * dy
        return abs(lx) <= plate.half_x + margin and abs(ly) <= plate.half_y + margin

    _plate_margin_m = 0.01
    table_blocks = [
        block for block in data.blocks if not _on_plate(block.pose3d.x, block.pose3d.y, margin=_plate_margin_m)
    ]
    tray_blocks = [block for block in data.blocks if _on_plate(block.pose3d.x, block.pose3d.y, margin=_plate_margin_m)]
    if not table_blocks:
        raise ValueError("布局无台面块——重锚语义要求台面块簇与托盘组同时存在")
    src_cam, tgt_cam = _camera_xy(src_obs), _camera_xy(tgt_obs)
    cluster = (
        sum(block.pose3d.x for block in table_blocks) / len(table_blocks),
        sum(block.pose3d.y for block in table_blocks) / len(table_blocks),
    )
    delta_src = (src_cam[0] - cluster[0], src_cam[1] - cluster[1])
    delta_tgt = (tgt_cam[0] - tray_base[0], tgt_cam[1] - tray_base[1])
    # 基系平移量 → 工作台局部系（托盘/卡字段在局部系）
    local_tgt = (bcos * delta_tgt[0] + bsin * delta_tgt[1], -bsin * delta_tgt[0] + bcos * delta_tgt[1])

    def _moved(block: LayoutBlock, delta: tuple[float, float]) -> LayoutBlock:
        return replace(block, pose3d=replace(block.pose3d, x=block.pose3d.x + delta[0], y=block.pose3d.y + delta[1]))

    new_table = [_moved(b, delta_src) for b in table_blocks]
    new_blocks = tuple(new_table + [_moved(b, delta_tgt) for b in tray_blocks])
    new_tray = (tx + local_tgt[0], ty + local_tgt[1], tyaw)
    new_cards = tuple(replace(card, x=card.x + local_tgt[0], y=card.y + local_tgt[1]) for card in data.cards)

    # 越界防护：台面块须仍在工作台面界内（局部系 ±TABLE_HALF_EXTENT）、且不落进
    # 重锚后的托盘板矩形（块在台上、盘盖上来是物理语义冲突）——该抛就抛
    new_tray_base = (tray_base[0] + delta_tgt[0], tray_base[1] + delta_tgt[1])

    def _on_new_plate(x: float, y: float) -> bool:
        dx, dy = x - new_tray_base[0], y - new_tray_base[1]
        lx = plate_cos * dx + plate_sin * dy
        ly = -plate_sin * dx + plate_cos * dy
        return abs(lx) <= plate.half_x and abs(ly) <= plate.half_y

    for block in new_table:
        lx = bcos * (block.pose3d.x - bx) + bsin * (block.pose3d.y - by)
        ly = -bsin * (block.pose3d.x - bx) + bcos * (block.pose3d.y - by)
        if abs(lx) > TABLE_HALF_EXTENT or abs(ly) > TABLE_HALF_EXTENT:
            raise ValueError(
                f"重锚越界：台面块 {block.color.value} 局部 ({lx:.3f},{ly:.3f}) 超出"
                f"工作台面界 ±{TABLE_HALF_EXTENT}——示教 obs 离档案几何过远，请核对点位"
            )
        if _on_new_plate(block.pose3d.x, block.pose3d.y):
            raise ValueError(f"重锚冲突：托盘板压到台面块 {block.color.value}（板与块须分组错开）")
    return replace(data, blocks=new_blocks, tray=new_tray, cards=new_cards)


def load_runtime_bj1_waypoints(path: Path) -> dict[str, RobotPose]:
    """读 runtime waypoints.json，返回 BJ1 三点位（bj1-obj-up/bj1-tg/bj1-tg-down-up）。

    文件格式与 WaypointManager 的 JSON 持久化完全同构（{name: {x,y,z,qw,qx,qy,qz,
    note,pinned}}）。缺任一点位抛 ValueError 并列缺名；文件不存在/非法 JSON 抛原异常
    （错误该抛就抛）。文件来自主仓库 runtime_config/（gitignored 本地资产），由调用方
    解析路径（见 test_bj1_layout_rig.default_runtime_config_root）。
    """
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    missing = [name for name in _BJ1_RUNTIME_WAYPOINT_NAMES if name not in data]
    if missing:
        raise ValueError(f"runtime 航点文件缺少 BJ1 点位 {missing}: {path}")
    return {
        name: RobotPose(
            x=float(data[name]["x"]),
            y=float(data[name]["y"]),
            z=float(data[name]["z"]),
            qw=float(data[name]["qw"]),
            qx=float(data[name]["qx"]),
            qy=float(data[name]["qy"]),
            qz=float(data[name]["qz"]),
        )
        for name in _BJ1_RUNTIME_WAYPOINT_NAMES
    }


def load_layout_fixture(name: str, *, layout_root: Path, nine_blocks: bool) -> LayoutData:
    """读受版本控制布局 fixture 并做块集数量校验（不碰世界，供纯数据断言）。

    LayoutStore.load_data 已做 schema 严格校验（六色必备各一 + 青/粉/棕可选各至多
    一）；本函数再锁「块集与期望一致」：nine_blocks=True 须 9 块且含青/粉/棕全部，
    False 须恰 6 块，不符抛 ValueError。
    """
    data = LayoutStore(Path(layout_root)).load_data(name)
    colors = {block.color for block in data.blocks}
    if nine_blocks:
        extra = set(EXTRA_BLOCK_COLORS)
        if len(colors) != len(SLOT_COLORS) + len(extra) or not extra <= colors:
            raise ValueError(
                f"布局 fixture {name!r} 块集不符九块期望（须六色 + 青/粉/棕，得到 {sorted(c.value for c in colors)}）"
            )
    elif len(colors) != len(SLOT_COLORS):
        raise ValueError(f"布局 fixture {name!r} 块集不符六块期望（须恰六色，得到 {sorted(c.value for c in colors)}）")
    return data


async def _build_waypoints(tmp_path: Path, runtime_root: Path | None) -> WaypointManager:
    """装配航点表（start_linked_rig 内部装配步骤，无世界）。

    runtime_root 为 None：现行路径，tmp 空档起步（缺文件写 HOME 模板）。
    runtime_root 给定：把 runtime_root/waypoints.json 复制到 tmp 下再构造（JSON
    格式与 WaypointManager 持久化完全同构 = 构造即全量示教 runtime 全部点位），
    随后由调用方覆盖 HOME。缺文件抛 FileNotFoundError（本地资产缺失该抛就抛，
    不静默回空档）。
    """
    if runtime_root is None:
        return WaypointManager(file_path=str(tmp_path / "waypoints.json"))
    source = Path(runtime_root) / "waypoints.json"
    if not source.is_file():
        raise FileNotFoundError(f"runtime 航点文件不存在: {source}")
    runtime_copy = tmp_path / "runtime_waypoints.json"
    # 文件复制阻塞盘 I/O → to_thread（Standards 评审 P2-3；_build_waypoints 由
    # async start_linked_rig 同步调用，本函数因此改 async）
    await asyncio.to_thread(shutil.copyfile, source, runtime_copy)
    # 2026-09-29 重基线：9-27 晨重标定后的点位集不再含 bj1-* legacy 示教点——
    # 标定回放只消费 bj1-tg-down-up 的姿态（位置由绿块真值决定），tg/obj-up 仅
    # 记录。缺失时从 target_area_obs 克隆姿态合成（rig 专属，不回写 runtime 源）。
    data = json.loads(await asyncio.to_thread(runtime_copy.read_text, "utf-8"))
    if "bj1-tg-down-up" not in data:
        ref = data.get("target_area_obs")
        if ref is not None:
            # 2026-09-29 实证：锚姿态克隆 obs 即可（locate 抬升的 RZ 锁定会用 obs
            # 姿态覆盖锚姿态，任何腕向翻转对拍摄零效——90°/180° 显性试验块位逐字节不变）
            for name, dz in (("bj1-tg-down-up", -0.10), ("bj1-tg", -0.05), ("bj1-obj-up", 0.0)):
                entry = dict(ref)
                entry["z"] = round(ref["z"] + dz, 6)
                entry["note"] = f"rig 合成（runtime 缺 {name}，姿态克隆自 target_area_obs）"
                data[name] = entry
            await asyncio.to_thread(runtime_copy.write_text, json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    # 2026-09-30 重基线：9-27 晨重教 runtime 不含 source_sub_2（R 系列三站位源区
    # 遍历消费）——从 source_sub_1 沿 +y 平移 100mm 合成（rig 专属，不回写源；
    # R2 契约红/绿块 sub_1 已全可见，sub_2 为遍历冗余站位，位置只需合法）
    if "source_sub_2" not in data:
        sub1 = data.get("source_sub_1")
        if sub1 is not None:
            entry = dict(sub1)
            entry["y"] = round(sub1["y"] + 0.10, 6)
            entry["note"] = "rig 合成（runtime 缺 source_sub_2，source_sub_1 +y 平移）"
            data["source_sub_2"] = entry
            await asyncio.to_thread(runtime_copy.write_text, json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    return WaypointManager(file_path=str(runtime_copy))


@dataclass
class LinkedRig:
    """联动 e2e 全栈装配：真实客户端/服务对象 ↔ 仿真双服务端（共享同一世界）。"""

    world: SimWorld
    renderer: WebGLRenderer
    arm_server: object
    vision_server: object
    panel_task: asyncio.Task
    panel_server: object
    image_dir: Path
    config: AppConfig
    vm_client: VmClient
    robot_client: RobotClient
    store: CameraModelStore
    backend: OpenCVDetectBackend
    waypoints: WaypointManager
    robot_service: RobotService
    vision: VisionService
    capture_home: RobotPose

    async def aclose(self) -> None:
        await self.vision.close()
        await self.robot_service.close()
        await self.vision_server.close()
        await self.arm_server.close()
        self.renderer.close()
        await stop_panel_server(self.panel_task, self.panel_server)


async def start_linked_rig(
    tmp_path: Path,
    *,
    layout_name: str = "default",
    nine_blocks: bool = False,
    runtime_root: Path | None = None,
    distortion: tuple[float, ...] | None = None,
    camera_tilt_deg: float | None = None,
    fov_deg: float | None = None,
) -> LinkedRig:
    """起仿真双服务端并装配真实客户端与服务对象。

    客户端保持惰性连接（不 establish）：探活接缝测试依赖「未连接起步」语义
    （test_assembly_smoke.TestProbeReusesBusinessConnection），业务首命令自动建连。

    layout_name 选择世界布局（#1850，缺省 "default" 行为不变）：

    - ``"default"``：default_world(seed=SEED, nine_blocks=nine_blocks) 现行路径
      一字不动；nine_blocks 为总决赛九块模式（#1421/#1816）；
    - ``"bj1"``：六块世界 + 受版本控制真机存档 fixture（六块照抄真机 bj1 存档，
      绿/紫在托盘板上）；
    - ``"bj1-3"``：九块世界 + fixture（六块真机存档 + 本票构造的青/粉/棕台面
      散块），apply 后块 height 回退 edge（青/粉/棕 28mm），再 apply_block_heights
      全部等高（DEFAULT_BLOCK_HEIGHT）——与 runner 启动装配（default_world → apply_layout →
      apply_block_heights）同口径的显式等高声明；
    - 其他名字 ValueError；非 default 布局传 nine_blocks=True 抛 ValueError
      （参数语义冲突：块集由 fixture 决定）。

    distortion（#1880 中等畸变 e2e）：五系数 (k1,k2,p1,p2,k3)——渲染
    RenderState.distortion 与真值模型合成投影相机同参（两路同一数学，对拍锁定），
    生产 calibrate(solve_distortion=True) 估回系数；缺省 None = 无畸变（现行口径
    不变）。k3 须为 0（生产自标定只解 4 系数，k3≠0 留不可消除残差）。

    camera_tilt_deg（#1882 挂装倾斜 e2e）：相机绕法兰局部 X 的倾角（度，光学轴
    相对台面法线的偏角）——经 ToolheadMount.camera_rx 注入 world.toolhead，渲染
    投影/真值模型合成/重锚（obs 相机落点）全链自动随之倾斜；缺省 None = 无倾斜。

    工具头安装参数（#1903）：mount 基值 = 仓库根 simulator.yaml（
    load_toolhead_mount，与生产 embodied-sim CLI 同一消费路径），不再是
    ToolheadMount() 内部默认；camera_tilt_deg 仅在文件值上覆盖 camera_rx。

    fov_deg（实机 FOV 对齐，#1892 后续实机数据链）：相机水平视场角（度）——
    同时注入渲染 RenderState.camera_fov_deg 与真值模型合成（``synthesize_ground
    _truth_model`` 同参），两路同一视野、模型焦距与渲染一致（实机 camera_model
    .json fx≈3458 → 47.9°）；缺省 None = sim 默认（CAMERA_HORIZONTAL_FOV_DEG，
    #1904 起实机口径 47.896°，现行口径不变）。

    runtime_root 给定时消费真机 runtime 配置（#1850）：把 runtime_root/waypoints.json
    复制到 tmp 下再经 WaypointManager 构造（格式同构 = 全量示教 runtime 全部点位），
    随后照现行 waypoints.set(HOME, capture_home, note="原点") 覆盖 HOME——rig 语义
    HOME = capture_home 不变。缺文件抛 FileNotFoundError。runtime 路径下 fixture
    布局先经 ``reanchor_layout_to_waypoints`` 重锚（真机挪桌重教 obs 后 fixture
    冻结几何与 obs 脱同步，不重锚则 obs 首帧拍空桌——2026-09-19 实测）。

    相机模型真值锚定面 = 托盘盘面上的块顶（ANCHOR_PLANE_Z，生产「块高 = anchor −
    槽底」口径，等高 30mm 下与默认布局一致）；相机模型合成段保持不变（rig 启动
    基线；#1853 真实标定回放后续批次覆盖发布）。
    """
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    colors_dir = tmp_path / "colors"
    # 航点先装配（重锚要读 runtime obs；对 default 布局/无 runtime 路径零影响）
    waypoints = await _build_waypoints(tmp_path, runtime_root)

    # 工具头安装参数消费仓库根 simulator.yaml（#1903）：与生产 embodied-sim CLI
    # （simulator/cli.py）同一 loader 同一文件，rig 不再用 ToolheadMount() 内部
    # 默认（camera_dx=0.10 占位值）；camera_tilt_deg 在文件值上覆盖 camera_rx。
    mount = load_toolhead_mount()
    if camera_tilt_deg is not None:
        mount = replace(mount, camera_rx=math.radians(camera_tilt_deg))
    if layout_name == "default":
        world = default_world(seed=SEED, nine_blocks=nine_blocks, mount=mount)
    else:
        if nine_blocks:
            raise ValueError("layout_name 非 default 时块集由 fixture 决定，nine_blocks 参数无效（语义冲突）")
        # fixture 根复制到 tmp 再消费（#1852 顺手修）：LayoutStore.apply 会把
        # last 指针写进 store 根——直用受版本控制 fixture 目录会留下未跟踪
        # last.txt 残留（#1850 起既有副作用）；load_data 纯读不受影响。
        # 含真机卡图 MB 级 → to_thread（Standards 评审 P2-3）
        writable_root = await asyncio.to_thread(shutil.copytree, BJ1_LAYOUT_FIXTURE_ROOT, tmp_path / "sim_layouts")
        if layout_name == "bj1":
            world = default_world(seed=SEED, nine_blocks=False, mount=mount)
            fixture_name = "bj1"
        elif layout_name == "bj1-3":
            world = default_world(seed=SEED, nine_blocks=True, mount=mount)
            fixture_name = "bj1-3"
        elif layout_name == "bj2":
            # 2026-09-29 重基线：9-27 晨实机标定 + 当夜仿真对齐终局布局（九块），
            # 与 fixtures/runtime（仿真口径）配套；bj1 系 obs 几何已脱节
            world = default_world(seed=SEED, nine_blocks=True, mount=mount)
            fixture_name = "bj2"
        else:
            raise ValueError(f"未知布局名 {layout_name!r}（合法：default / bj1 / bj1-3 / bj2）")
        # runtime 路径：fixture 冻结几何重锚到当前示教 obs 视野（直用 apply 只对
        # 非 runtime 路径——重锚数据不落盘，是 rig 装配期变换非新档案）
        fixture_data = LayoutStore(writable_root).load_data(fixture_name)
        # bj2 = 9-27 夜活体对齐终局布局，已与 runtime 点位/渲染配套验证（当晚全任务
        # 跑通），重锚（其相机轴落点数学与渲染存在合参差）反而平移破坏对齐——只
        # bj1 系 legacy 布局需要重锚
        if runtime_root is not None and layout_name != "bj2":
            fixture_data = reanchor_layout_to_waypoints(fixture_data, world, waypoints)
        world.apply_layout(fixture_data)
        if layout_name in ("bj1-3", "bj2"):
            # apply 后块 height 回退 edge（青/粉/棕 0.028）；高度进入世界的唯一通道是
            # apply_block_heights——与 runner 启动装配同口径全部等高（runner 经
            # resolved_block_heights 默认档案值，此处显式声明同一结果）
            world.apply_block_heights({block.color: DEFAULT_BLOCK_HEIGHT for block in world.blocks})
    # WebGL 渲染统一（#752/#923）：出图页由面板静态托管（与生产同构），renderer.page_url
    # 指向它；相机/渲染状态经 CaptureService 进快照（#923 后 renderer 零渲染参数状态，
    # vision_server 吃 CaptureService 而非裸 renderer——本行随 #923 签名迁移补齐）
    validated_distortion = validate_distortion(distortion) if distortion is not None else None
    # 2026-09-29 重基线：光与激活材质从生产源加载（simulator.yaml lighting +
    # fixtures/sim_profiles 激活档案），与 embodied-sim CLI 完全同源——testkit 内置
    # 默认（paper/steel 材质 + 内置光）渲染出的色块 HSV 系统性偏离实机档案窗
    # （bj2 实测红 S234/V139 vs 活体 S182/V70），采色引导/默认阈值全灭。
    # 2026-09-29 rig：粗定位偏移步长 40→10mm——TCP 口径挂装（dz≈-0.09 简并支路）
    # 下锚块恒贴图像短轴边缘，40mm 偏移帧必然出画；10mm 基线照样可解雅可比
    # （局部导数）。真机无此问题（其实际安装在简并流形另一点，+x 偏移向心）。
    import embodied_agent.calibration.homography.locate as _locate_mod

    _locate_mod.ROUGH_OFFSET_M = 0.005

    _lighting = load_lighting_config()
    _profile = ProfileStore(SIM_PROFILES_FIXTURE_ROOT).load_active()
    render_state = make_render_state(
        lighting=_lighting.definition,
        active_lighting=_lighting.active,
        active_materials=dict(_profile.materials),
        tray_line_width=_profile.tray_print["ring_line_width"],
        **({"distortion": validated_distortion} if validated_distortion is not None else {}),
        **({"camera_fov_deg": fov_deg} if fov_deg is not None else {}),
    )
    panel_url, panel_task, panel_server = await start_panel_server(world, render_state=render_state)
    renderer = WebGLRenderer(page_url=lambda: panel_url + "/capture.html?toolhead=off")
    # #1880：畸变场景渲染与真值模型同参（render_state → WebGL GLSL；synthesize →
    # VirtualCamera.project——一份模型两处实现，webgl 对拍测试锁定一致性）。
    # fov_deg（实机 FOV 对齐）：渲染 RenderState.camera_fov_deg 与合成同参注入，
    # 渲染视野与模型焦距一致（缺省 None = sim 默认 47.896°，#1904 后现行口径不变）
    capture = CaptureService(world, render_state, VirtualCamera(), renderer)
    arm_server = create_robot_server(
        world,
        "127.0.0.1",
        0,
        time_scale=TIME_SCALE,
        step_hz=STEP_HZ,
        execution_error_sigma_m=EXEC_ERROR_SIGMA_M,
    )
    vision_server = create_vision_server(capture, image_dir, "127.0.0.1", 0)
    await arm_server.start()
    await vision_server.start()
    # 预热（ADR 0025 决策 3；纪律与预算口径详见 tests/embodied_agent/e2e/AGENTS.md）：
    # WebGL 冷启 ~7s > VmClient 5s 事务超时，不预热则首个 CAPTURE 必超时（#1014）。
    # render_jpeg 阻塞等待浏览器，放线程池防阻塞事件循环（#752 同模式）
    await asyncio.to_thread(capture.prepare)

    # 相机模型真值 fixture：default_world 法兰初始位姿（真机拍照位反推）为标定
    # 基准，锚定面 = 托盘盘面上的块顶（ANCHOR_PLANE_Z，生产「块高=anchor−槽底」
    # 口径，等高 30mm 下与默认布局一致）；合成内部带 round-trip 自检并复位法兰到
    # 基准位姿。
    # 2026-09-30 重基线：runtime 路径参考位姿改示教 obs（TARGET_AREA_OBS）——
    # 重标口径（discard_model=False）下 locate 有模型分支在锚触直上位姿（obs
    # 姿态族）解算块心，合成基线参考位姿必须同族（ADR 0014 固定朝向）；旧
    # capture_home（FLANGE_DOWN 族）与示教族姿态差 ~90°，跨族解算块心跑飞
    # ~100mm（#1942 对心跟到飞点 → 归中位姿块出画，实测）
    capture_home = world.toolhead.flange
    model_reference = waypoints.get(TARGET_AREA_OBS) if runtime_root is not None else capture_home
    model = synthesize_ground_truth_model(
        world,
        model_reference,
        plane_z=ANCHOR_PLANE_Z,
        anchor_touch_z=ANCHOR_TOUCH_Z,
        fov_deg=fov_deg,
        distortion=validated_distortion,
    )
    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(
        model,
        plane_archives=PlaneArchives(
            slot_floor_touch_z=TRAY_FLOOR_TOUCH_Z,
            table_touch_z=TABLE_TOUCH_Z,
        ),
    )

    # 检测后端显式经 OpenCVDetectBackend.load_all 装配（config.vision_backend 在
    # 联动测试中零消费——非配置驱动，故不设该字段，避免误导读者）
    config = AppConfig(_env_file=None)
    vm_client = VmClient("127.0.0.1", vision_server.port, timeout=5.0, image_dir=str(image_dir))
    frame_source = VmFrameSource(vm_client)
    robot_client = RobotClient("127.0.0.1", arm_server.port, timeout=5.0)
    backend = OpenCVDetectBackend.load_all(
        store,
        image_dir=str(image_dir),
        frame_source=frame_source,
        color_profiles=ColorProfileStore(base_dir=str(colors_dir)),
    )
    # 未示教守卫（issue #1027）：HOME 模板已归零占位，e2e 复位/收尾 go_home 前须示教
    # （runtime_root 给定时 HOME 也被覆盖——rig 语义 HOME = capture_home 不变，
    # runtime waypoints.json 的 home 键不是仿真拍照基准）
    waypoints.set(HOME, capture_home, note="原点")

    vision = VisionService(vm_client, backend, frame_source=frame_source)

    # 生产同构热更新订阅（cli 组合根同款，#1884）：模型发布/丢弃 → vision 重载。
    # 漏接则标定回放发布后 backend 仍持旧基准（合成基线 capture_home 族与示教族
    # 差 ~90°，姿态守卫拒绝一切任务侧解算——发布产物对 rig.vision 不可见）
    def _reload_vision_on_model_change(change) -> None:
        if change.kind is ChangeKind.REMOVE:
            vision.remove_camera_model()
        else:
            vision.reload_camera_model()

    store.add_subscriber(_reload_vision_on_model_change)

    return LinkedRig(
        world=world,
        renderer=renderer,
        arm_server=arm_server,
        vision_server=vision_server,
        panel_task=panel_task,
        panel_server=panel_server,
        image_dir=image_dir,
        config=config,
        vm_client=vm_client,
        robot_client=robot_client,
        store=store,
        backend=backend,
        waypoints=waypoints,
        robot_service=RobotService(robot_client, waypoints, config),
        vision=vision,
        capture_home=capture_home,
    )
