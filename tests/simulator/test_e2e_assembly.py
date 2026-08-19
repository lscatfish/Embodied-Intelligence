"""端到端装配联调（issue #409）：仿真世界里用真实硬件侧服务对象跑通任务二装配闭环。

本票是 tests/simulator 测试骨架的核心验收用例：**不改一行 src**，用真实的
RobotService + VisionService(OpenCV 后端) + HomographyCatalog，对仿真机械臂 TCP
服务端与仿真视觉 TCP 服务端（共享同一 SimWorld）跑通「6 方块按颜色入对槽」的完整
装配闭环。测试侧只做编排（find_tray → find_block → pick_at → place_at → confirm_placed），
不做任何检测/位姿合成算法——检测数学、homography 解算、抓放位姿合成全部走生产实现。

测试基建要点：
- 三件套中的两个 TCP 服务端起在 127.0.0.1 临时端口（port=0），共享同一 world；
  面板（web）不参与装配闭环，其覆盖见 test_sim_cli.py / test_panel_app.py。
- 固定 seed（world=42、renderer=42）使布局与渲染噪声可复现。
- time_scale=100 加速运动墙钟；AppConfig 的 grip/release settle 置 0（仿真无真空
  物理，settle 只是真机盲等时序），保证单测 <5s。

标定层由仿真世界 ground truth 生成（复用 #406 的路子，非复刻生产数学）：
- 方块/槽色块的世界坐标真值（SimWorld 已知）经 VirtualCamera 投影得到像素，
  与基坐标 mm 真值配对喂真实 HomographyModel.calibrate（合法标定输入）。
- 源区 source_area_obs 的 default 层：方块顶面平面（z=0.03）。
- 目标区 target_area_obs 的 tray_floor（槽色块平面 z=0.0065）与 tray_block_top
  （槽内物块顶面平面 z=0.03）双层，补上 #406 遗留的 detect_trays 双用途层全链路。

保真度约束（#406 实测）：偏离光轴的方块侧面色带会破坏「实心正方形」约束，故拍照位
一律让相机正对目标——源区逐块、目标区托盘（相机带默认安装偏移 dx=CAMERA_DX_DEFAULT，
法兰 X 预偏 −dx，ADR 0018；法兰 z 取工作半径内 0.4m）。
"""

from __future__ import annotations

from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import pytest_asyncio

from embodied_agent.calibration.homography_catalog import (
    PURPOSE_TRAY_BLOCK_TOP,
    PURPOSE_TRAY_FLOOR,
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.vision.colors import to_zh
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.homography import HomographyModel
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm_client import VmClient
from robot_protocol.pose import RobotPose
from simulator.net.robot_server import create_robot_server
from simulator.net.vision_server import create_vision_server
from simulator.render.camera import VirtualCamera
from simulator.render.renderer import PinholeRenderer
from simulator.world.entities import (
    BLOCK_EDGE,
    CAMERA_DX_DEFAULT,
    PLATE_THICKNESS,
    SLOT_COLORS,
    BlockColor,
    BlockState,
)
from simulator.world.layout import default_world
from simulator.world.spring import SUCTION_REST_LENGTH
from simulator.world.world import TABLE_SURFACE_Z

# 法兰朝下工作姿态（docs/design/coordinate-system.md §1）
_DOWN = (0.0, 1.0, 0.0, 0.0)
# 固定种子：布局/渲染噪声可复现（world 微扰流与 renderer 噪声各用独立随机源）
_SEED = 42
# 时间加速因子：运动墙钟除以它，保证单测 <5s
_TIME_SCALE = 100.0
# 插值步进频率（仿真时间轴，Hz）：默认 20 会让每步 asyncio.wait_for 在 Windows 上
# 吃 ~5ms 定时器开销（steps = 仿真时长 × step_hz 与墙钟无关），运动墙钟被 steps 放大。
# 降到 2（每秒 2 个插值步）不影响最终到位位姿与抓放语义，仅变粗中间轨迹，测试只关心到位。
_STEP_HZ = 2.0
# 拍照悬停高度（基坐标系 z，米）：工作半径内。
# 0.28m 使视野半宽 ≈0.16m——足够覆盖托盘板（±0.13m），又把源区与目标区隔开：
# 相机逐块正对拍照时，最近方块到其同色槽心 0.195m > 视野半宽，槽色块不进画面
# （否则同色槽被误当方块）；同时逐块/逐槽相机正对拍照避偏离光轴侧面色带。
_CAPTURE_Z = 0.28

# 方块顶面平面（基坐标系 z，米）：台面 0 + 方块边长 0.03（源区与槽内物块共用）
_BLOCK_TOP_Z = TABLE_SURFACE_Z + BLOCK_EDGE
# 托盘槽色块平面（基坐标系 z，米）：槽色块画在托盘板上方 0.0005 处
_TRAY_FLOOR_Z = PLATE_THICKNESS + 0.0005

# 抓取工作高度（anchor_z，米）：方块顶面 0.03 + 弹簧静止长 0.06 − 压缩量 0.02。
# 仿真 grip 需弹簧压缩 ≥ 密封量 0.01（issue #405 grip 用例同款 0.07 高度），
# 压缩 0.02 即密封——这是标定层的合法输入（杯尖压贴物块顶面时的法兰 Z）。
_SOURCE_ANCHOR_Z = 0.07
# 放置工作高度（anchor_z，米）：槽内物块顶面 0.036 + 弹簧静止长 0.06（release 不需密封）
_PLACE_ANCHOR_Z = PLATE_THICKNESS + BLOCK_EDGE + SUCTION_REST_LENGTH
# 托盘底板层 anchor_z：槽底 0.006 + 弹簧静止长 0.06（业务路径被槽内物块顶层覆写，仅作元数据）
_TRAY_FLOOR_ANCHOR_Z = PLATE_THICKNESS + SUCTION_REST_LENGTH

_SOURCE_WAYPOINT = "source_area_obs"
_TARGET_WAYPOINT = "target_area_obs"
_DEFAULT_LAYER = "default"

# 装配中间解算与 ground truth 的容差（米）：参考 #406 的 <5mm 量级
_POS_TOLERANCE_M = 0.005


def _down_pose(x: float, y: float, z: float) -> RobotPose:
    return RobotPose(x=x, y=y, z=z, qw=_DOWN[0], qx=_DOWN[1], qy=_DOWN[2], qz=_DOWN[3])


def _block_base_xy(world, color: BlockColor) -> tuple[float, float]:
    """方块基坐标系真值（工作台局部系 → 基系）。"""
    block = next(b for b in world.blocks if b.color is color)
    return world.table_to_base(block.x, block.y)


def _tray_base_xy(world) -> tuple[float, float]:
    """托盘中心基坐标系真值。"""
    return world.table_to_base(world.tray.x, world.tray.y)


def _slot_base_xy(world, color: BlockColor) -> tuple[float, float]:
    """槽心基坐标系真值。"""
    sx, sy = world.tray.slot_center(color)
    return world.table_to_base(sx, sy)


def _publish_ground_truth_layer(
    world,
    catalog: HomographyCatalog,
    *,
    waypoint: str,
    purpose: str | None,
    layer: str,
    plane_z: float,
    anchor_z: float,
    calibration_pose: RobotPose,
) -> None:
    """用仿真世界 ground truth 生成一个标定层（真实 HomographyModel.calibrate 喂地面真值点对）。

    法兰移到标定位，方块/槽色块所在平面（plane_z）上 3×3 网格点经 VirtualCamera
    投影得像素，与基坐标 mm 真值配对求解 homography。这是合法标定输入，不是复刻
    生产检测数学——生产 homography 求解本身（HomographyModel.calibrate）原样调用。
    """
    world.move_flange(calibration_pose)
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    # 网格以相机光心为中心（带默认安装偏移 dx=CAMERA_DX_DEFAULT，光心 ≠ 法兰 XY，ADR 0018）
    cx, cy = view.center[0], view.center[1]
    pairs = [
        (camera.project(view, (cx + dx, cy + dy, plane_z)), ((cx + dx) * 1000.0, (cy + dy) * 1000.0))
        for dx in (-0.1, 0.0, 0.1)
        for dy in (-0.1, 0.0, 0.1)
    ]
    model = HomographyModel()
    assert model.calibrate(pairs) < 1.0, "合成场景重投影误差应接近 0"
    catalog.publish(
        LayerDraft(
            ref=LayerRef(LayerScope(waypoint, purpose), layer),
            model=model,
            anchor_z=anchor_z,
            calibration_pose=calibration_pose,
        )
    )


def _publish_calibration(world, calib_dir) -> None:
    """生成源区 default 层 + 目标区 tray_floor/tray_block_top 双层标定。"""
    catalog = HomographyCatalog(calib_dir)
    # 相机带默认安装偏移（dx=CAMERA_DX_DEFAULT，dy=0）：法兰朝下 yaw=0 时光心 =
    # 法兰 + (dx, 0, 0)，标定位/观察位的法兰 X 一律预偏 −dx 让相机正对目标（ADR 0018）
    # 源区：方块顶面平面，标定位取"相机正对红块"（观察位参照）
    src_x, src_y = _block_base_xy(world, BlockColor.RED)
    src_calib = _down_pose(src_x - CAMERA_DX_DEFAULT, src_y, _CAPTURE_Z)
    _publish_ground_truth_layer(
        world,
        catalog,
        waypoint=_SOURCE_WAYPOINT,
        purpose=None,
        layer=_DEFAULT_LAYER,
        plane_z=_BLOCK_TOP_Z,
        anchor_z=_SOURCE_ANCHOR_Z,
        calibration_pose=src_calib,
    )
    # 目标区：托盘底板层（XY）+ 槽内物块顶层（放置工作高度），标定位取"相机正对托盘"
    tray_x, tray_y = _tray_base_xy(world)
    tray_calib = _down_pose(tray_x - CAMERA_DX_DEFAULT, tray_y, _CAPTURE_Z)
    _publish_ground_truth_layer(
        world,
        catalog,
        waypoint=_TARGET_WAYPOINT,
        purpose=PURPOSE_TRAY_FLOOR,
        layer=_DEFAULT_LAYER,
        plane_z=_TRAY_FLOOR_Z,
        anchor_z=_TRAY_FLOOR_ANCHOR_Z,
        calibration_pose=tray_calib,
    )
    _publish_ground_truth_layer(
        world,
        catalog,
        waypoint=_TARGET_WAYPOINT,
        purpose=PURPOSE_TRAY_BLOCK_TOP,
        layer=_DEFAULT_LAYER,
        plane_z=_BLOCK_TOP_Z,
        anchor_z=_PLACE_ANCHOR_Z,
        calibration_pose=tray_calib,
    )


@pytest_asyncio.fixture
async def assembly_rig(tmp_path):
    """起仿真机械臂 + 视觉 TCP 服务（共享同一世界），生成 ground truth 标定层，
    构造真实 RobotClient/VmClient/RobotService/VisionService。"""
    world = default_world(seed=_SEED)
    renderer = PinholeRenderer(seed=_SEED)
    image_dir = tmp_path / "images"
    calib_dir = tmp_path / "calib"
    colors_dir = tmp_path / "colors"

    robot_server = create_robot_server(world, "127.0.0.1", 0, time_scale=_TIME_SCALE, step_hz=_STEP_HZ)
    vision_server = create_vision_server(world, renderer, image_dir, "127.0.0.1", 0)
    await robot_server.start()
    await vision_server.start()

    robot_client = RobotClient("127.0.0.1", robot_server.port, timeout=10.0)
    assert await robot_client.establish()
    vm = VmClient("127.0.0.1", vision_server.port, timeout=5.0, image_dir=str(image_dir))

    # 仿真无真空/残压物理：settle 只是真机盲等时序，置 0 避免 6 步 ×2s 的纯 sleep；
    # 挡位取 FAST 进一步压缩运动墙钟（time_scale 已把墙钟 ÷100）。
    # z_lower_m 显式置 0：仿真工作台在 z=0（真机 .env 的 0.1m 会挡住抓取高度 0.07），
    # 构造参数显式覆盖 .env（pydantic-settings 优先级：init 实参 > env_file）。
    config = AppConfig(
        grip_settle_s=0.0,
        release_settle_s=0.0,
        z_lower_m=0.0,
        speed_gear_hover="FAST",
        speed_gear_descend="FAST",
        speed_gear_ascend="FAST",
        speed_gear_travel="FAST",
    )
    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    robot = RobotService(robot_client, waypoints, config)

    _publish_calibration(world, calib_dir)
    backend = OpenCVDetectBackend.load_all(
        catalog=HomographyCatalog(calib_dir),
        image_dir=str(image_dir),
        vm_client=vm,
        color_profiles=ColorProfileStore(base_dir=colors_dir),
    )
    vision = VisionService(vm, backend)

    yield SimpleNamespace(world=world, robot=robot, vision=vision)

    await vision.close()
    await robot.close()
    await robot_server.close()
    await vision_server.close()


async def _move_and_observe(robot: RobotService, x: float, y: float) -> RobotPose:
    """直线移动到观察位（相机正对目标，z=0.4），返回实测法兰位姿（供视觉解算与位姿校验）。

    相机带默认安装偏移：法兰 X 预偏 −CAMERA_DX_DEFAULT 使光心正对目标，
    避免偏轴侧面色带破坏「实心正方形」约束（与标定位同一口径）。
    """
    await robot.move_line_to(_down_pose(x - CAMERA_DX_DEFAULT, y, _CAPTURE_Z))
    return await robot.get_pose()


# ---------- 装配闭环 ----------


@pytest.mark.asyncio
async def test_assembly_six_blocks_into_matching_slots(assembly_rig):
    """顺序执行 6 色「定位托盘 → 定位方块 → 抓取 → 放置 → 复测」，断言 6 方块全部
    落入颜色匹配的槽（BlockState.IN_SLOT 且 slot_at 颜色一致，即 color_matched=True）。

    全程用真实 RobotService / VisionService / HomographyCatalog，测试侧仅编排调用链。
    """
    world = assembly_rig.world
    robot = assembly_rig.robot
    vision = assembly_rig.vision

    tray_obs_x, tray_obs_y = _tray_base_xy(world)

    for block_color in SLOT_COLORS:
        color_zh = to_zh(block_color.value)

        # 1) 目标区：定位托盘槽（移到托盘正上方再拍）
        tray_pose = await _move_and_observe(robot, tray_obs_x, tray_obs_y)
        tray = await vision.find_tray(color_zh, tray_pose, waypoint=_TARGET_WAYPOINT)
        assert tray is not None, f"{color_zh} 托盘槽未检出"
        assert tray.color == color_zh
        slot_x, slot_y = _slot_base_xy(world, block_color)
        assert tray.x == pytest.approx(slot_x, abs=_POS_TOLERANCE_M)
        assert tray.y == pytest.approx(slot_y, abs=_POS_TOLERANCE_M)

        # 2) 源区：定位方块（移到该方块正上方再拍，避侧面色带破坏正方形约束）
        block_x, block_y = _block_base_xy(world, block_color)
        block_pose = await _move_and_observe(robot, block_x, block_y)
        block = await vision.find_block(color_zh, block_pose, waypoint=_SOURCE_WAYPOINT)
        assert block is not None, f"{color_zh} 方块未检出"
        assert block.color == color_zh
        assert block.x == pytest.approx(block_x, abs=_POS_TOLERANCE_M)
        assert block.y == pytest.approx(block_y, abs=_POS_TOLERANCE_M)

        # 3) 抓取 → 4) 放置（tray_key 路由自动补偿层 B，缺省行为与无补偿一致）
        assert await robot.pick_at(block.to_pick_target())
        assert await robot.place_at(tray.to_place_target(), tray_key=f"T_{block_color.value}")

        # 5) 复测：移到该槽正上方（避侧面色带），验证块落预期槽位（OpenCV 后端走落槽测量）
        confirm_pose = await _move_and_observe(robot, tray.x, tray.y)
        placed = await vision.confirm_placed(
            color_zh,
            confirm_pose,
            waypoint=_TARGET_WAYPOINT,
            block_color=color_zh,
            expected_xy=vision.base_position(tray),
        )
        assert placed, f"{color_zh} 放置复测失败"

    # 最终世界态：6 方块全部入槽且槽颜色匹配（color_matched=True 的等价不变量）
    assert all(block.state is BlockState.IN_SLOT for block in world.blocks)
    for block in world.blocks:
        assert world.tray.slot_at(block.x, block.y) is block.color


# ---------- 任务卡拍照（任务一最简闭环，轻量验证） ----------


@pytest.mark.asyncio
async def test_task_card_capture_non_empty(tmp_path):
    """自带一张 cv2 生成的小图（不依赖 data/）设为 TaskCard.image 后 CAPTURE，
    断言拍到非空图（与占位卡相比画面发生改变）。"""
    world = default_world(seed=_SEED)
    image_dir = tmp_path / "images"
    async with create_vision_server(world, PinholeRenderer(seed=_SEED), image_dir, "127.0.0.1", 0) as server:
        client = VmClient("127.0.0.1", server.port, timeout=5.0, image_dir=str(image_dir))
        # 占位卡基线
        base = cv2.imread(await client.capture_task_card())

        # cv2 现场生成任务卡小图（亮橙底 + 黑边框），写入卡位 1
        card = np.full((180, 240, 3), (0, 200, 255), dtype=np.uint8)
        cv2.rectangle(card, (10, 10), (230, 170), (0, 0, 0), 3)
        ok, buffer = cv2.imencode(".jpg", card)
        assert ok
        world.task_cards[0].image = bytes(buffer)

        custom = cv2.imread(await client.capture_task_card())
        assert base is not None and base.shape == (960, 1280, 3)
        assert custom is not None and custom.shape == (960, 1280, 3)
        # 拍到的任务卡贴图非空：与占位卡基线画面有显著差异
        assert float(np.mean(np.abs(custom.astype(np.int16) - base.astype(np.int16)))) > 1.0
        await client.close()
