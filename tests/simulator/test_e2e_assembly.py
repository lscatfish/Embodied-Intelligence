# SPDX-License-Identifier: Apache-2.0
"""端到端装配联调（issue #409）：仿真世界里用真实硬件侧服务对象跑通任务二装配闭环。

本票是 tests/simulator 测试骨架的核心验收用例：**不改一行 src**，用真实的
RobotService + VisionService(OpenCV 后端) + 全局相机模型（CameraModelStore），
对仿真机械臂 TCP 服务端与仿真视觉 TCP 服务端（共享同一 SimWorld）跑通
「6 方块按颜色入对槽」的完整装配闭环。测试侧只做编排（find_tray → find_block →
pick_at → place_at → 落槽测量复测），不做任何检测/位姿合成算法——检测数学、
全局相机模型解算、抓放位姿合成全部走生产实现。

测试基建要点：
- 三件套中的两个 TCP 服务端起在 127.0.0.1 临时端口（port=0），共享同一 world；
  面板（web）不参与装配闭环，其覆盖见 test_sim_cli.py / test_panel_app.py。
- 固定 seed（world=42、renderer=42）使布局与渲染噪声可复现。
- time_scale=100 加速运动墙钟；AppConfig 的 grip/release settle 置 0（仿真无真空
  物理，settle 只是真机盲等时序），保证单测 <5s。

全局相机模型由仿真世界 ground truth 生成（camera_ground_truth_testkit 单一实现，
#697 期 1 与联动 e2e 共享，非复刻生产数学）：
- 标定位（基座近处、与拍照位同取向同高度）上，方块顶面平面（z=块高 16mm）3×3 网格点
  在三档法兰高度（标准 +5cm/+10cm）下经 VirtualCamera 投影得像素，与基坐标 mm
  真值配对喂 GlobalCameraModel.calibrate（含畸变自标定的生产求解原样调用）。
- 平面存档（#590）：槽底接触高度（槽色块平面 + 弹簧静止长）与台面接触高度。
- 运行时单目估高按 30mm 顶面先验逐检测出 Z（掩码含侧面色带 → 系统性偏早停，
  抓取下压量吃回弹簧）；放置深度 = 槽底存档 + 本块高度。注意：抓放高度在此直接
  用逐帧检测 Z 合成（pick: 顶面 Z − 下压量；place: 槽底 + 检测块高），是仿真夹具
  的简化口径，非生产 assemble_pick_target/assemble_place_target 公式复刻——生产
  用标定块高（anchor_touch_z − slot_floor_touch_z，模型常量，参考系不同）；生产
  公式由 vision L1 测试锁定，本测试只验证闭环入槽，不锁组装公式。

保真度约束（#406 实测）：偏离光轴的方块侧面色带会破坏「实心正方形」约束，故拍照位
一律让相机正对目标——源区逐块、目标区托盘（相机安装偏移取生产真相源 simulator.yaml
经 load_toolhead_mount 加载，#1144：法兰 X 预偏 −dx、Y 预偏 +dy 使光心正对目标，
ADR 0018；法兰 z 取工作半径内 0.28m）。腕部光：装配闭环显式锁灯关——仿真渲染在
生产默认灯开（#763「好识别默认场景」）下源区方块 OpenCV 漏检（#1171 二分实证），
灯开口径待 #1171 修复后解锁；光照语义本身由 test_webgl_renderer 锁定。
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
import pytest_asyncio
from camera_ground_truth_testkit import synthesize_ground_truth_model
from render_testkit import hover_over_card, make_capture_service, start_panel_server, stop_panel_server, webgl_available
from sim_testkit_data import SOURCE_AREA_OBS, TARGET_AREA_OBS
from sim_world_testkit import _down_pose

from embodied_agent.camera.model import GlobalCameraModel
from embodied_agent.camera.store import CameraModelStore, PlaneArchives
from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.robot.service import RobotService
from embodied_agent.robot.waypoint import WaypointManager
from embodied_agent.vision.capture import VmFrameSource
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm.client import VmClient
from robot_protocol.colors import to_zh
from robot_protocol.pose import RobotPose
from simulator.config.mount import load_toolhead_mount
from simulator.net.robot_server import create_robot_server
from simulator.net.vision_server import create_vision_server
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.world.entities import (
    PLATE_THICKNESS,
    SLOT_COLORS,
    BlockColor,
    BlockState,
)
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, default_world
from simulator.world.spring import SUCTION_REST_LENGTH
from simulator.world.world import TABLE_SURFACE_Z

# 本文件是「从合成图真检出方块并抓放入槽」的端到端装配闭环，依赖真实 WebGL 渲染
# （headless Edge 出图）——无浏览器/GPU 环境（CI、他机）整体跳过（tests/AGENTS.md 登记）
# 全量并发隔离（issue #733）：本 rig 与联动 e2e 都起 headless Edge 出图，若不同组
# 串行会并发抢独显互相拖超时（全量 -n auto 下 task2 linked flow 的 60s wait_until
# 超时即此因），故并入 webgl_gpu 组（与 e2e 三个联动文件同组语义）
pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="WebGL 出图需 playwright + 系统 Edge（无浏览器/GPU 环境跳过，见 tests/AGENTS.md）",
    ),
    pytest.mark.xdist_group(
        "render_gpu"
    ),  # 真 GPU 出图测试同组串行：多 headless 浏览器/OptiX 并发抢独显会互相拖超时（issue #733；#926 统一 render_gpu 组）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]

# 固定种子：布局/渲染噪声可复现（world 微扰流与 renderer 噪声各用独立随机源）
_SEED = 42
# 时间加速因子：运动墙钟除以它，保证单测 <5s
_TIME_SCALE = 100.0
# 插值步进频率（仿真时间轴，Hz）：默认 20 会让每步 asyncio.wait_for 在 Windows 上
# 吃 ~5ms 定时器开销（steps = 仿真时长 × step_hz 与墙钟无关），运动墙钟被 steps 放大。
# 降到 2（每秒 2 个插值步）不影响最终到位位姿与抓放语义，仅变粗中间轨迹，测试只关心到位。
_STEP_HZ = 2.0
# 拍照悬停高度（基坐标系 z，米）：工作半径内。2026-09-28 由 0.28 提到 0.35（实机
# 精拍高度档）——新挂装（dz −94mm 支架分支）下 0.28 的暗背景占比触发 #141 低饱和
# 自适应增强，S 全图顶满 255 把绿窗吞掉（85k→481 万像素）；0.35 构图与实机一致不触发。
# 0.28m 使视野半宽 ≈0.16m——足够覆盖托盘板（±0.13m），又把源区与目标区隔开：
# 相机逐块正对拍照时，最近方块到其同色槽心 0.195m > 视野半宽，槽色块不进画面
# （否则同色槽被误当方块）；同时逐块/逐槽相机正对拍照避偏离光轴侧面色带。
_CAPTURE_Z = 0.35

# 方块顶面平面（基坐标系 z，米）：台面 0 + 块高（DEFAULT_BLOCK_HEIGHT，2026-09-27
# 实测 16mm 等高；源区与槽内物块共用——顶面边长 30/28mm 不表示高度，#1330）
_BLOCK_TOP_Z = TABLE_SURFACE_Z + DEFAULT_BLOCK_HEIGHT
# 托盘槽色块平面（基坐标系 z，米）：槽色块画在托盘板上方 0.0005 处
_TRAY_FLOOR_Z = PLATE_THICKNESS + 0.0005

# 接触高度语义（#590）：平面高度记为「杯尖贴上该平面时的法兰 Z」=
# 平面基坐标 z + 弹簧静止长（杯尖 = 法兰 − SUCTION_REST_LENGTH）
_BLOCK_TOP_TOUCH_Z = _BLOCK_TOP_Z + SUCTION_REST_LENGTH
_TRAY_FLOOR_TOUCH_Z = _TRAY_FLOOR_Z + SUCTION_REST_LENGTH
_TABLE_TOUCH_Z = TABLE_SURFACE_Z + SUCTION_REST_LENGTH

# 标定档位生成位（基座近处）：全局相机模型只取向与高度关系（XY 平移不变），
# 且各档抬升须留在工作半径内（远侧托盘上方 +10cm 会超程）
_CALIB_XY = (0.30, 0.0)

# 装配中间解算与 ground truth 的容差（米）：参考 #406 的 <5mm 量级
_POS_TOLERANCE_M = 0.005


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


def _ground_truth_model(world) -> GlobalCameraModel:
    """用仿真世界 ground truth 生成全局相机模型。

    合成实现已收敛至 camera_ground_truth_testkit 单一实现（#697 期 1，同一功能
    禁止重复实现），与 Agent↔Simulator 联动 e2e 共享；本测试保持原有标定几何
    （标定位基座近处 z=0.28、锚定面 = 方块顶面 z=块高 16mm）。testkit 内含 round-trip
    自检（新世界点投影 → 生产模型反解，防字段语义错配的静默漂移）。
    """
    reference_pose = _down_pose(_CALIB_XY[0], _CALIB_XY[1], _CAPTURE_Z)
    return synthesize_ground_truth_model(
        world,
        reference_pose,
        plane_z=_BLOCK_TOP_Z,
        anchor_touch_z=_BLOCK_TOP_TOUCH_Z,
    )


@pytest_asyncio.fixture
async def assembly_rig(tmp_path):
    """起面板服务（托管出图页 capture.html + 任务卡 API）+ 仿真机械臂/视觉 TCP 服务
    （共享同一世界），发布 ground truth 全局相机模型，构造真实
    RobotClient/VmClient/RobotService/VisionService。

    WebGL 渲染（issue #752）：vision_server 注入 WebGLRenderer（headless Edge 出图，
    page_url 指向面板托管的出图页）；无浏览器/GPU 环境 skipif（模块级 pytestmark）。
    """
    # 生产几何（#1144）：mount 从 simulator.yaml 真相源加载（与 embodied-sim 生产
    # 启动同链路），不用内置占位值——yaml 再改时本闭环自动跟随，几何漂移在此红
    world = default_world(seed=_SEED, mount=load_toolhead_mount())
    # 腕部光显式关闭（#1147 处置结论）：仿真渲染在灯开（生产默认，#763）下源区
    # 方块 OpenCV 漏检（#1171 二分实证：灯开红灯关绿，与 mount 几何正交）——闭环
    # 锁灯关口径直到 #1171 修复；显式引用替代原先模糊的「历史出图口径」注释
    world.toolhead.light_on = False
    panel_url, panel_task, panel_server = await start_panel_server(world)
    capture = make_capture_service(world, renderer=WebGLRenderer(page_url=lambda: panel_url + "/capture.html"))
    image_dir = tmp_path / "images"
    colors_dir = tmp_path / "colors"

    robot_server = create_robot_server(world, "127.0.0.1", 0, time_scale=_TIME_SCALE, step_hz=_STEP_HZ)
    vision_server = create_vision_server(capture, image_dir, "127.0.0.1", 0)
    await robot_server.start()
    await vision_server.start()
    # 预热（ADR 0025 决策 3；纪律与预算口径详见 tools/task2_verify/README.md，
    # #1014 同模式）：WebGL 冷启 ~7s > VmClient 5s 事务超时；render_jpeg 阻塞等待
    # 浏览器，放线程池防阻塞事件循环（#752 同模式）
    await asyncio.to_thread(capture.prepare)

    robot_client = RobotClient("127.0.0.1", robot_server.port, timeout=10.0)
    assert await robot_client.establish()
    vm = VmClient("127.0.0.1", vision_server.port, timeout=5.0, image_dir=str(image_dir))

    # 仿真无真空/残压物理：settle 只是真机盲等时序，置 0 避免 6 步 ×2s 的纯 sleep；
    # 挡位取 FAST 进一步压缩运动墙钟（time_scale 已把墙钟 ÷100）。
    # z_lower_m 显式置 0：仿真工作台在 z=0（真机 .env 的 0.1m 会挡住抓取高度 0.09），
    # 构造参数显式覆盖 .env（pydantic-settings 优先级：init 实参 > env_file）。
    # grip_press_m 覆盖为 1cm：仿真渲染的方块侧面色带被 HSV 掩码捕获 → 估高系统
    # 性偏高 4~7mm（生产默认 4mm 按 spec ±2mm 噪声假设保守取值，真机验收实测后调）。
    config = AppConfig(
        grip_settle_s=0.0,
        release_settle_s=0.0,
        z_lower_m=0.0,
        grip_press_m=0.010,
        speed_gear_hover="FAST",
        speed_gear_descend="FAST",
        speed_gear_ascend="FAST",
        speed_gear_travel="FAST",
    )
    waypoints = WaypointManager(str(tmp_path / "waypoints.json"))
    robot = RobotService(robot_client, waypoints, config)

    model = _ground_truth_model(world)
    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(
        model,
        plane_archives=PlaneArchives(
            slot_floor_touch_z=_TRAY_FLOOR_TOUCH_Z,
            table_touch_z=_TABLE_TOUCH_Z,
        ),
    )
    frame_source = VmFrameSource(vm)
    backend = OpenCVDetectBackend.load_all(
        store,
        image_dir=str(image_dir),
        frame_source=frame_source,
        color_profiles=ColorProfileStore(base_dir=colors_dir),
    )
    vision = VisionService(vm, backend, frame_source=frame_source)

    yield SimpleNamespace(world=world, robot=robot, vision=vision, config=config)

    await vision.close()
    await robot.close()
    capture.close()
    await stop_panel_server(panel_task, panel_server)
    await robot_server.close()
    await vision_server.close()


async def _move_and_observe(robot: RobotService, world, x: float, y: float) -> RobotPose:
    """直线移动到观察位（相机正对目标，z=0.28），返回实测法兰位姿（供视觉解算与位姿校验）。

    相机安装偏移从世界工具头读取（生产 yaml mount 注入，#1144）：法兰 X 预偏
    −dx、Y 预偏 +dy 使光心正对目标（法兰朝下姿态 = 绕 X 转 180°，安装偏移局部
    Y 映射基系 −Y，docs/design/coordinate-system.md §1），避偏轴侧面色带破坏
    「实心正方形」约束（与标定位同一口径）。
    """
    toolhead = world.toolhead
    await robot.move_line_to(_down_pose(x - toolhead.camera_dx, y + toolhead.camera_dy, _CAPTURE_Z))
    return await robot.get_pose()


# ---------- 装配闭环 ----------


@pytest.mark.asyncio
async def test_assembly_six_blocks_into_matching_slots(assembly_rig):
    """顺序执行 6 色「定位托盘 → 定位方块 → 抓取 → 放置 → 复测」，断言 6 方块全部
    落入颜色匹配的槽（BlockState.IN_SLOT 且 slot_at 颜色一致，即 color_matched=True）。

    全程用真实 RobotService / VisionService / 全局相机模型，测试侧仅编排调用链；
    抓放高度用逐帧检测 Z 直接合成（pick: 顶面 Z − 下压量吃回估高早停；place:
    槽底 + 检测块高），为仿真夹具简化口径而非生产组装公式（生产用标定块高
    anchor − slot，参考系不同；公式由 vision L1 测试锁定）。
    """
    world = assembly_rig.world
    robot = assembly_rig.robot
    vision = assembly_rig.vision

    tray_obs_x, tray_obs_y = _tray_base_xy(world)
    table_touch = vision.table_plane_touch_z()

    for block_color in SLOT_COLORS:
        color_zh = to_zh(block_color.value)

        # 1) 目标区：定位托盘槽（移到托盘正上方再拍，槽底存档平面解算）
        tray_pose = await _move_and_observe(robot, world, tray_obs_x, tray_obs_y)
        tray = await vision.find_tray(color_zh, tray_pose, waypoint=TARGET_AREA_OBS)
        assert tray is not None, f"{color_zh} 托盘槽未检出"
        assert tray.color == color_zh
        slot_x, slot_y = _slot_base_xy(world, block_color)
        assert tray.x == pytest.approx(slot_x, abs=_POS_TOLERANCE_M)
        assert tray.y == pytest.approx(slot_y, abs=_POS_TOLERANCE_M)

        # 2) 源区：定位方块（移到该方块正上方再拍，避侧面色带破坏正方形约束）
        block_x, block_y = _block_base_xy(world, block_color)
        block_pose = await _move_and_observe(robot, world, block_x, block_y)
        block = await vision.find_block(color_zh, block_pose, waypoint=SOURCE_AREA_OBS)
        assert block is not None, f"{color_zh} 方块未检出"
        assert block.color == color_zh
        assert block.x == pytest.approx(block_x, abs=_POS_TOLERANCE_M)
        assert block.y == pytest.approx(block_y, abs=_POS_TOLERANCE_M)

        # 3) 抓取（下压量吃回） → 4) 放置（深度 = 槽底 + 块高）
        #    块高用仿真世界真值（issue #1332：单目检测 z 已退役，检测 z 是台面
        #    解算平面而非块顶；生产链路 = 多目逐实例测量，公式由 vision L1 锁定，
        #    多目真值对照见 e2e/test_multiview_rig.py）。
        #    tray_key 路由自动补偿层 B，缺省行为与无补偿一致。
        pick_target = replace(block.to_pick_target(), z=_BLOCK_TOP_TOUCH_Z - assembly_rig.config.grip_press_m)
        assert await robot.pick_at(pick_target)
        place_target = replace(tray.to_place_target(), z=tray.z + (_BLOCK_TOP_TOUCH_Z - table_touch))
        assert await robot.place_at(place_target, tray_key=f"T_{block_color.value}")

        # 5) 复测：移到该槽正上方（避侧面色带），验证块落预期槽位（OpenCV 后端走落槽测量；
        #    confirm_placed bool 包装已随 #1333 W3b-B2 退役，此处直接消费测量结果）
        confirm_pose = await _move_and_observe(robot, world, tray.x, tray.y)
        measurement = await vision.measure_placement(
            color_zh,
            confirm_pose,
            waypoint=TARGET_AREA_OBS,
            expected_xy=vision.base_position(tray),
        )
        assert measurement.failure is None, f"{color_zh} 放置复测失败"

    # 最终世界态：6 方块全部入槽且槽颜色匹配（color_matched=True 的等价不变量）
    assert all(block.state is BlockState.IN_SLOT for block in world.blocks)
    for block in world.blocks:
        assert world.tray.slot_at(block.x, block.y) is block.color


# ---------- 任务卡拍照（任务一最简闭环，轻量验证） ----------


@pytest.mark.asyncio
async def test_task_card_capture_non_empty(tmp_path):
    """自带一张 cv2 生成的小图（不依赖 data/）设为 TaskCard.image 后 CAPTURE，
    断言拍到非空图（与占位卡相比画面发生改变）。

    capture 页每次渲染前刷新任务卡贴图（同源面板 API /api/cards/{slot}/image），
    上传图片后下一次 CAPTURE 即拍到自定义卡图（WebGL 渲染，issue #752）。"""
    # 生产几何（#1144，与 assembly_rig 同口径）；腕部光保持默认灯开——本用例
    # 只断言画面变化不跑检测，顺带给出图链保留一档灯开渲染覆盖
    world = default_world(seed=_SEED, mount=load_toolhead_mount())
    panel_url, panel_task, panel_server = await start_panel_server(world)
    capture = make_capture_service(world, renderer=WebGLRenderer(page_url=lambda: panel_url + "/capture.html"))
    image_dir = tmp_path / "images"
    try:
        # 预热：首个 CAPTURE 不吃冷启动（ADR 0025 决策 3，#1014 同模式）
        await asyncio.to_thread(capture.prepare)
        async with create_vision_server(capture, image_dir, "127.0.0.1", 0) as server:
            client = VmClient("127.0.0.1", server.port, timeout=5.0, image_dir=str(image_dir))
            # 悬停机位到卡位 1 正上方再拍（#1424：#1423 改 A5 后默认卡位与默认机位
            # 几何解耦——A5 卡默认机位下不完全入框；本用例测的是「任务卡拍摄链路
            # 工作」（上传 → 渲染 → 画面变化），与默认机位无关，悬停后卡全幅入框，
            # 断言阈值不变、灵敏度不降；z=0.50 高于 helper 默认（yaml mount
            # camera_dx=0.0 与 helper 的 −CAMERA_DX_DEFAULT 预偏不同轴，0.40m 下
            # 卡上缘刚出框，0.50m 实测四角全在框内）
            hover_over_card(world, 1, z=0.50)
            # 占位卡基线
            base = cv2.imread(await client.capture_task_card())

            # cv2 现场生成任务卡小图（亮橙底 + 黑边框），写入卡位 1——走生产唯一
            # 写口 set_card_image（#1146：与面板上传链路同口径，不裸写属性绕锁）
            card = np.full((180, 240, 3), (0, 200, 255), dtype=np.uint8)
            cv2.rectangle(card, (10, 10), (230, 170), (0, 0, 0), 3)
            ok, buffer = cv2.imencode(".jpg", card)
            assert ok
            world.set_card_image(1, bytes(buffer))

            custom = cv2.imread(await client.capture_task_card())
            assert base is not None and base.shape == (2048, 3072, 3)
            assert custom is not None and custom.shape == (2048, 3072, 3)
            # 拍到的任务卡贴图非空：与占位卡基线画面有显著差异
            assert float(np.mean(np.abs(custom.astype(np.int16) - base.astype(np.int16)))) > 1.0
            await client.close()
    finally:
        capture.close()
        await stop_panel_server(panel_task, panel_server)
