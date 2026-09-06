# SPDX-License-Identifier: Apache-2.0
"""仿真视觉 TCP 服务端 + WebGL 渲染链路回归（issue #406 / #752）。

原 test_vision_server.py 中依赖真实渲染内容的用例迁入本文件（协议层测试留在
test_vision_server.py，用 FakeJpegRenderer）：WebGL 渲染统一后，CAPTURE 出图与
检测输入源 = WebGLRenderer（headless Edge 出图）——「capture_filename/落盘经
vision_server 既有链路回归」在真实 WebGL 渲染下锁定：

- CAPTURE 按当前法兰位姿出图（两帧内容随位姿显著不同）；
- 真实 DetectionService（HSV 检测）对 CAPTURE 落盘合成图检出红块，中心在画面中央；
- detect_blocks 全链路（真实 VisionService + OpenCVDetectBackend + 全局相机模型，
  不经修改直连本服务）：CAPTURE 出图 → HSV 检测 → 解算基坐标。

无浏览器/GPU 环境 skipif（见 tests/AGENTS.md 登记）。测试基建：面板服务托管出图页
（render_testkit.start_panel_server），WebGLRenderer.page_url 指向它。
"""

from __future__ import annotations

import math

import cv2
import numpy as np
import pytest
import pytest_asyncio
from camera_ground_truth_testkit import synthesize_ground_truth_model
from render_testkit import (
    make_render_state,
    start_panel_server_thread,
    stop_panel_server_thread,
    webgl_available,
)
from sim_testkit_data import SOURCE_AREA_OBS
from sim_world_testkit import _down_pose

from embodied_agent.camera.store import CameraModelStore, PlaneArchives
from embodied_agent.vision.capture import VmFrameSource
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend
from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from embodied_agent.vision.service import VisionService
from embodied_agent.vision.vm.client import VmClient
from robot_protocol.pose import RobotPose
from simulator.net.vision_server import create_vision_server
from simulator.render.camera import VirtualCamera
from simulator.render.capture import CaptureService
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.world.entities import CAMERA_DX_DEFAULT, BlockColor
from simulator.world.layout import default_world
from simulator.world.spring import SUCTION_REST_LENGTH
from simulator.world.world import TABLE_SURFACE_Z

pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="WebGL 出图需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group(
        "render_gpu"
    ),  # 真 GPU 出图测试同组串行：多 headless 浏览器并发抢独显会互相拖超时（路径追踪着色器编译尤甚；#926 统一 render_gpu 组）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]

# 拍照悬停高度：相机正对红块上方 0.35m。红块在远侧 x=-0.702，相机带默认偏移
# （法兰预偏 −0.10 后法兰到基座距离 0.883，逼近工作半径上限 0.8865——z 不能再高）；
# 视野半宽 ≈0.20m 只罩住来源区局部（同色槽心距 0.295m 不进画面）。
_CAPTURE_Z = 0.35
# 方块顶面接触高度（#590）：杯尖贴上顶面时的法兰 Z = 台面 0 + 方块边长 0.03 + 弹簧静止长 0.06
_ANCHOR_Z = TABLE_SURFACE_Z + 0.03 + SUCTION_REST_LENGTH
# 台面接触高度（本场景无托盘存档需求，占位值取台面）
_TABLE_TOUCH_Z = TABLE_SURFACE_Z + SUCTION_REST_LENGTH


def _hover_over_red(world) -> RobotPose:
    """把法兰移到"相机光心正对红块"的拍照位（直接写世界，等价机械臂已运动到位）。

    相机带默认安装偏移（dx=CAMERA_DX_DEFAULT，dy=0；ADR 0018）：法兰朝下 yaw=0 时
    光心 = 法兰 + (dx, 0, 0)，故法兰 X 需预偏 −dx 才让相机正对目标——与真实系统
    带偏移相机时的观察位选择一致。
    """
    red = next(block for block in world.blocks if block.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)
    pose = _down_pose(bx - CAMERA_DX_DEFAULT, by, _CAPTURE_Z)
    world.move_flange(pose)
    return pose


@pytest.fixture(scope="module")
def rig_base():
    """默认布局世界 + 面板线程 + WebGL 渲染器，module 级共享（issue #902）。

    原函数级 async fixture 每用例 launch 全新 headless Edge（预热 + 关闭各一次）+
    全新面板 + 全新世界——webgl_gpu 组串行下浏览器 teardown 开销与 #891 同源（本
    文件基线 teardown 每次 ~0.5-0.7s），纯浪费。拆两层后浏览器启动/预热/关闭只付
    一次（#889/#891 已验证模式）；每用例仅重建 TCP 视觉服务端 + VmClient
    （port=0 随机端口，连接零复用）。

    用同步 fixture 内一次 ``asyncio.run`` 装配，不经过 pytest-asyncio 的 loop 机制
    （其 1.4 的 function 级测试 loop 无法承载 async module fixture，实测 worker 崩死
    ——#889 已踩）。

    **面板必须线程版保活（#891 根因）**：raster 出图页每帧经 /api/cards/{slot}/image
    拉任务卡贴图——面板服务死则 evaluate 挂起踩 10s 超时。async 版面板随装配 loop
    关闭即死（#891 实测 4/9 失败）；故用 start_panel_server_thread：uvicorn 跑独立
    线程，装配关闭后面板存活至 teardown。预热（浏览器启动 + 出图页加载）在装配内
    完成。异常安全（#902 评审 S2）：装配预热失败与 teardown 均经 try/finally 兜底
    停面板线程（渲染器 close 幂等，浏览器未启动也安全），杜绝面板线程泄漏。

    状态纪律：world 跨用例共享，用例不得依赖 default_world 初值——本文件三用例均
    显式自设法兰位姿（_hover_over_red / move_flange，含合成相机模型的复位约定），
    渲染器光态恒为构造默认（vision 链路不出图光态切换，无 #891 复位需求）。
    """
    import asyncio

    world = default_world(seed=42)
    world.toolhead.light_on = (
        False  # 视觉解算链路锁解算数学：关腕部光对齐历史出图口径（光照亮度语义由 test_webgl_renderer 锁定）
    )
    panel_url, panel_server, panel_thread = start_panel_server_thread(world)
    state = make_render_state()
    capture = CaptureService(world, state, VirtualCamera(), WebGLRenderer(page_url=lambda: panel_url + "/capture.html"))

    async def _warm() -> None:
        await asyncio.to_thread(capture.render_jpeg)  # 预热：浏览器启动并加载出图页（prepare 同语义）

    try:
        asyncio.run(_warm())
    except BaseException:
        # 预热失败（浏览器启动/出图页加载抛错）：先回收渲染器、保证停面板线程再原样抛出——
        # 装配抛错不执行 teardown，泄漏在此自清理（对齐旧函数级 rig 的 try/finally 语义）
        try:
            capture.close()
        finally:
            stop_panel_server_thread(panel_server, panel_thread)
        raise
    yield world, capture
    try:
        capture.close()
    finally:
        stop_panel_server_thread(panel_server, panel_thread)


@pytest_asyncio.fixture
async def rig(rig_base, tmp_path):
    """仿真视觉 TCP 服务端 + 已连接 VmClient，函数级（每用例全新端口/连接）。

    渲染器与面板来自 module 级 rig_base（浏览器启动只付一次，#902）；TCP 服务端仍
    每用例全新（port=0 随机端口，连接零复用）。teardown 只关 client/server——
    渲染器与面板在 rig_base teardown 关（此层不重复关）。
    """
    world, capture = rig_base
    image_dir = tmp_path / "images"
    async with create_vision_server(capture, image_dir, "127.0.0.1", 0) as server:
        client = VmClient("127.0.0.1", server.port, timeout=5.0, image_dir=str(image_dir))
        yield world, server, client, image_dir
        await client.close()


@pytest.mark.asyncio
async def test_capture_uses_current_flange_pose(rig):
    """CAPTURE 按当前法兰位姿出图：红块正上方与回家位两帧内容显著不同（WebGL 渲染）。"""
    world, _, client, _ = rig
    _hover_over_red(world)
    overhead = cv2.imread(await client.capture_task_card())
    world.move_flange(_down_pose(-0.502, -0.018, 0.588))  # default_world 初始拍照位
    home = cv2.imread(await client.capture_task_card())
    assert float(np.mean(np.abs(overhead.astype(np.int16) - home.astype(np.int16)))) > 1.0


@pytest.mark.asyncio
async def test_detection_service_finds_block_in_capture(rig):
    """真实 DetectionService（HSV 检测）对 CAPTURE 落盘的合成图检出红块，中心在画面中央。"""
    world, _, client, _ = rig
    _hover_over_red(world)
    image = cv2.imread(await client.capture_task_card())
    detections, status = DetectionService().detect(image, "红", policy=SearchPolicy.DEFAULT_ONLY)
    assert status == "default"
    assert len(detections) == 1
    det = detections[0]
    # final 检测出口为 dict（center_u/center_v，issue #357）；#1333 后为 ColorCandidate（.center_px）
    det_u = det["center_u"] if isinstance(det, dict) else det.center_px[0]
    det_v = det["center_v"] if isinstance(det, dict) else det.center_px[1]
    assert det_u == pytest.approx(1536.0, abs=5.0)
    assert det_v == pytest.approx(1024.0, abs=5.0)


@pytest.mark.asyncio
async def test_vision_service_detect_blocks_full_chain(rig, tmp_path):
    """detect_blocks 全链路：真实 VisionService + OpenCVDetectBackend 不经修改直连
    本服务——CAPTURE 出图 → HSV 检测 → 全局相机模型解算基坐标（WebGL 渲染输入源）。

    全局相机模型由 camera_ground_truth_testkit 单一实现从仿真世界 ground truth 合成
    （#697 期 1，与 test_e2e_assembly / 联动 e2e 共享，含 round-trip 自检；非复刻
    检测数学）：方块顶面平面 3×3 网格点 × 三档法兰高度经 VirtualCamera 投影得像素，
    与基坐标真值（mm）配对喂 GlobalCameraModel.calibrate（生产求解原样调用）。
    """
    world, _, client, image_dir = rig
    capture_pose = _hover_over_red(world)
    red = next(block for block in world.blocks if block.color is BlockColor.RED)
    bx, by = world.table_to_base(red.x, red.y)

    # 标定档位生成在基座近处：全局相机模型只取向与高度关系（XY 平移不变），
    # 而红块远侧上方 +10cm 会超工作半径（#406 实测 0.883 已逼近 0.8865 上限）。
    plane_z = TABLE_SURFACE_Z + red.edge
    reference_pose = _down_pose(0.30, 0.0, _CAPTURE_Z)
    model = synthesize_ground_truth_model(
        world,
        reference_pose,
        plane_z=plane_z,
        anchor_touch_z=_ANCHOR_Z,
    )
    # 合成结束已复位到标定基准位；这里再移到红块正上方拍照位
    world.move_flange(capture_pose)

    store = CameraModelStore(tmp_path / "camera_model.json")
    store.publish(
        model,
        plane_archives=PlaneArchives(slot_floor_touch_z=_TABLE_TOUCH_Z, table_touch_z=_TABLE_TOUCH_Z),
    )
    frame_source = VmFrameSource(client)
    backend = OpenCVDetectBackend.load_all(
        store,
        image_dir=str(image_dir),
        frame_source=frame_source,
        color_profiles=ColorProfileStore(base_dir=tmp_path / "colors"),
    )
    service = VisionService(client, backend, frame_source=frame_source)

    blocks = await service.detect_blocks("红", capture_pose, waypoint=SOURCE_AREA_OBS)
    assert len(blocks) == 1
    block = blocks[0]
    assert block.color == "红"
    assert block.x == pytest.approx(bx, abs=0.005)
    assert block.y == pytest.approx(by, abs=0.005)
    # z = 单目面积口径估平面接触高度（final 旧检测链无 #1332 台面平面存档语义，
    # 估计值落在标定锚面 _ANCHOR_Z 附近；渲染真实性增强对检出面积有 ±mm 级
    # 影响，下界放 5mm 吸收漂移）。块在光心正下方（r≈0），高度差引起的透视
    # XY 偏移可忽略，上方 XY 断言不受影响。
    assert _ANCHOR_Z - 0.005 <= block.z <= _ANCHOR_Z + 0.008
    # 红块 yaw=0、工作台 yaw=0：世界系规范角 ≈ 0（正方形折叠到 [-45,45)）
    assert math.isclose(block.angle, 0.0, abs_tol=2.0)
