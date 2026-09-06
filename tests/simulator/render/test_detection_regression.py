# SPDX-License-Identifier: Apache-2.0
"""渲染真实性栈的检出链回归（issue #1420）：仿真出图 → agent 侧公开接口消费。

#1415~#1418（泡沫板材质/纸面 v2/打印斑驳/新光照/0.2mm 框线）改变渲染像素
分布后，检出业务不得回退——本文件在真实 headless Edge（raster 快路径）出图
上跑检出链回归，锁定：

1. 六色检出：`DetectionService.detect`（公开入口，DEFAULT_ONLY 默认阈值路径、
   无颜色档案——回归对象是默认阈值链）对六方块帧六色各恰 1 个检出，且每个
   检出归属自己的方块（无串色）；
2. 框线检测：`TrayLineDetector.detect_tray_line_candidates` 对托盘帧产出
   六槽线候选（默认 0.2mm 线宽下全部可检出），线证据恒在
   `OCCLUSION_EVIDENCE_VOCABULARY` 三词表（closed/partial_line/line_gap）；
3. 槽融合：`fuse_tray_slots`（公开纯函数，生产匹配/透传数学唯一实现）产出
   六槽候选齐全、全部 direct_line、`occlusion_evidence` 与 evidence_ids 标签
   尾词在三词表内且同源一致、槽中心经生产相机模型解算后与仿真世界真值一致
   （±1mm）。

**分层定位（tests/AGENTS.md 核心纪律）**：本文件是 L2/L3 链路回归。数值数学
不在本文件重复锁——检出数学（HSV 阈值/正方形门/线证据映射）由
tests/embodied_agent/vision/ 既有测试锁定；像素→世界解算数学由
tests/embodied_agent/vision/test_homography_calibration.py 等锁定；投影精度
（检出中心对投影落点 ≤60px）由 render/contract.py（WebGL/OptiX 单点业务契约）
锁定。与 contract.py 的差分关系（**两条不同的回归入口，各自保留的理由**）：

- 入口不同：contract 以 `capture.render()` 原始 buffer +
  `ColorDetector.detect_all` 锁渲染契约（每色恰 1、60px 投影对齐、双光源/
  材质/畸变正交）；本文件以 `capture.render_jpeg()` JPEG 字节解码 +
  `DetectionService.detect`（公开业务入口，DEFAULT_ONLY 默认阈值链）锁检出
  回归——JPEG 压缩伪影与公开入口的阈值链装配正是 #1420 的关注面，contract
  未覆盖该入口，故双入口并存（评审确认非重复实现）；
- 容差分档：120px 只判「检出就近归属自己的方块」（六框/六块相邻间距 >400px，
  归属语义明确），60px 投影精度由 contract 锁——本文件不重复断投影精度数值；
- 场景分工：contract 只罩六方块条带（托盘不在画面），本文件新增**托盘帧
  （六槽印刷色 + 同心框线 decal）**与 **JPEG 解码 → DetectionService → 槽线 →
  融合** 全链路，并锁槽线在真实性栈下的可检出性。

**测试装配口径**：`_down_pose`（法兰朝下位姿工厂）为 sim_world_testkit 既有
私有符号（单点实验口径），全仓 8+ 文件（test_e2e_assembly/test_motion_executor/
test_robot_server/test_vision_webgl 等）同构导入先例——属 testkit 内部共享件、
非生产对象内部结构，不触发「断言只走公开接口」红线（评审 P2-2 登记豁免）；
本文件不提升公开名（动 testkit 公共面涉及 8+ 文件迁移，单独立项）。

**色彩阈值消费**：检测经 `DetectionService()` 默认构造 → 生产
`ColorDetector` → `DEFAULT_THRESHOLDS`（`vision/opencv/detector.py` 模块级单点
定义，生产唯一加载路径）；测试不复制任何阈值数值。注：仓库内
`vision/opencv/color_thresholds.json` 是历史遗留文件（无生产加载入口、数值
落后于 `DEFAULT_THRESHOLDS` 的 #141 修正），不得直接读取。

**与 #1351 口径协调**：#1351 定闸口径 = 默认线宽 0.2mm（#1350/PR #1425）起、
**线证据质量（line_quality/词表分布）实测定闸**；本基线按默认 0.2mm 单档锁定
六槽线候选 6/6 齐全——线证据质量值属未校准管线参数（#1333 黑框线评估纪律），
本文件**不锁质量数值**，只锁结构性事实（六槽各有线候选、证据在词表内）。
#1351 若改 0.2/0.4 双档口径，本基线按新默认口径同步。槽心解算容差（1mm）是
另一维度——本文件对槽心 XY 平面通断的自设闸（实测 ≤0.2mm 的 5 倍余量），
与 #1351 的线证据定闸维度不同，不属 #1351 口径范围。

**基线变更流程**（真实性票 #1415~#1418 后续再改渲染分布、本测试红时）：
先判「检出语义是否真回归」——是则修渲染参数（检出链不能破）；确认是渲染分布
漂移而非检出语义回归的，按 tests/AGENTS.md 纪律更新本基线（放宽/调整断言须在
PR 说明中给出检出口径变化与实测证据）——不得直接删断言或把断言放宽到恒真。

skipif/串行：出图依赖 playwright + 系统 Edge（Windows 标配，`webgl_available()`
守卫只探测「playwright 可 import + 系统 Edge 存在」——**GPU 为实际运行所需但
未纳入守卫**，无 GPU 环境本测试会跑到失败而非 skip，与 webgl 四件同口径，
tests/AGENTS.md「skipif 登记」节登记；CI/他机跳过，本地全量是唯一验收口径）；
真 GPU 出图测试与 WebGL/OptiX 各件同 `xdist_group("render_gpu")` 串行组 +
`webgl_gpu` 标记（#926/#1180 登记见 tests/AGENTS.md）。
"""

from __future__ import annotations

import math

import cv2
import numpy as np
import pytest
from camera_ground_truth_testkit import synthesize_ground_truth_model
from render_testkit import (
    make_render_state,
    start_panel_server_thread,
    stop_panel_server_thread,
    webgl_available,
)
from sim_world_testkit import (
    _down_pose,
)  # 先例豁免（评审 P2-2 登记）：testkit 内部私有符号（单点实验口径），全仓 8+ 文件同构导入（test_e2e_assembly/test_motion_executor/test_robot_server/test_vision_webgl 等）；非生产对象内部结构，不属「断言只走公开接口」红线；不提升公开（动 testkit 公共面涉及 8+ 文件迁移，单独立项）

from embodied_agent.vision.models import ColorCandidate
from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy
from embodied_agent.vision.opencv.tray_lines import OCCLUSION_EVIDENCE_VOCABULARY, TrayLineDetector
from embodied_agent.vision.service import fuse_tray_slots
from robot_protocol.colors import EN_TO_ZH
from robot_protocol.pose import RobotPose
from simulator.render.camera import VirtualCamera
from simulator.render.capture import CaptureService
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.world.entities import CAMERA_DX_DEFAULT, PLATE_THICKNESS, SLOT_COLORS, BlockColor
from simulator.world.layout import TRAY_DEFAULT_X, TRAY_DEFAULT_Y, default_world
from simulator.world.spring import SUCTION_REST_LENGTH

pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="WebGL 出图需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group(
        "render_gpu"
    ),  # 真 GPU 出图测试同组串行：多 headless 浏览器并发抢独显互相拖超时（#926 统一 render_gpu 组）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]

# 六方块条带悬停位（与 render/contract.py 契约摆位同源）：光心正对六方块
# 散摆区中心（默认摆位 x∈[-0.20,-0.10]/y∈[-0.10,0.10] 的几何中心），法兰
# z=0.40——视野罩住全部六块，托盘（局部 x=+0.18）不在画面，六色干净可判。
_BLOCK_FRAME_LOCAL_X = -0.15
_BLOCK_FRAME_LOCAL_Y = 0.0
_BLOCK_FRAME_FLANGE_Z = 0.40
# 托盘帧：光心正对托盘中心（默认位姿局部 (0.18, 0)），z=0.40 时视野
# 半宽 ≈0.23m/半高 ≈0.15m，罩住六槽（环内区 ±0.12m × ±0.078m）留足余量；
# 六方块散摆区（距托盘中心 x ≥ 0.28m）与任务卡（y ≥ 0.22m）均不在画面。
_TRAY_FRAME_FLANGE_Z = 0.40
# 检出归属误差容差（px）：六框/六块在画面内相邻间距 >400px，120px 只判
# 「检出的确落在自己方块/槽的投影邻域」——投影精度不在此锁（contract.py
# 以 60px 锁投影对齐，L0 相机数学另有专测）。
_POSITION_MATCH_TOLERANCE_PX = 120.0
# 融合解算容差（米）：合成相机模型（生产 calibrate 求解，测试共享
# camera_ground_truth_testkit 单点实现）在针孔零畸变下**探验实测**复现误差
# ≤0.2mm（实测参考值，非本测试断点）；1mm 留 5 倍余量仍容 JPEG/检出中心
# 亚像素抖动（testkit 自身 round-trip 自检容差 0.5mm），语义错配漂移为 cm 级
# 必红。本闸是槽心 XY 平面通断的自设口径，与 #1351 线证据定闸及 #1332
# 放置高度 ±5mm 维度均不同，不援引为同口径。
_SLOT_CENTER_TOLERANCE_M = 0.001
# 槽底平面真值：槽即托盘板印刷面，板面高 = 台面（z=0）+ 板厚
_SLOT_FLOOR_PLANE_Z = PLATE_THICKNESS
# 锚定平面接触高度 = 杯尖触槽底时的法兰 Z（默认 mount_drop=0 无倾角口径，
# 与 camera_ground_truth_testkit 同语义）
_ANCHOR_TOUCH_Z = _SLOT_FLOOR_PLANE_Z + SUCTION_REST_LENGTH
# 相机模型合成基准位姿（贴近基座、具足工作半径余量；模型对拍照位姿横向平移
# 不变，检测拍照位由 capture_pose 显式传入）
_SYNTH_REFERENCE_POSE = _down_pose(0.30, 0.0, 0.40)


def _blocks_frame_pose(world) -> RobotPose:
    """六方块条带帧悬停机位（法兰朝下，相机光心 x 预偏 -CAMERA_DX_DEFAULT）。"""
    bx, by = world.table_to_base(_BLOCK_FRAME_LOCAL_X, _BLOCK_FRAME_LOCAL_Y)
    return _down_pose(bx - CAMERA_DX_DEFAULT, by, _BLOCK_FRAME_FLANGE_Z)


def _tray_frame_pose(world) -> RobotPose:
    """托盘帧悬停机位（法兰朝下，相机光心 x 预偏 -CAMERA_DX_DEFAULT）。"""
    tx, ty = world.table_to_base(TRAY_DEFAULT_X, TRAY_DEFAULT_Y)
    return _down_pose(tx - CAMERA_DX_DEFAULT, ty, _TRAY_FRAME_FLANGE_Z)


def _render_jpeg_frame(capture: CaptureService) -> np.ndarray:
    """出图（生产 WebGLRenderer raster 快路径）→ JPEG 字节 → 解码 BGR。

    与生产 `cv2.imread` 等价路径（JPEG 解码：压缩伪影进入检测链是回归
    关注点，非 numpy 传输）。"""
    jpeg = capture.render_jpeg()
    return cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)


def _project_block_top(world, color: BlockColor) -> tuple[float, float]:
    """方块顶面中心的投影像素（公开 oracle：VirtualCamera.project）。

    顶面 = 块心上方半高（贴纸在块局部 +Z height/2）；投影数学由
    VirtualCamera 单点持有（与 contract.py 同一 oracle，此处只作归属
    标注，不锁投影精度）。"""
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    block = next(b for b in world.blocks if b.color is color)
    pose = world.block_pose(block)
    uv = camera.project(view, (pose.x, pose.y, pose.z + block.height / 2.0))
    assert uv is not None, f"{color} 投影在近裁剪面后（摆位失效）"
    return uv


def _slot_truth_centers(world) -> dict[BlockColor, tuple[float, float]]:
    """六槽中心世界真值（生产 Tray.slot_center 工作台局部 + table_to_base）。"""
    return {color: world.table_to_base(*world.tray.slot_center(color)) for color in SLOT_COLORS}


@pytest.fixture(scope="module")
def render_regression_rig():
    """默认布局世界 + 面板线程 + WebGL raster 出图服务（module 级共享）。

    浏览器启动/预热/关闭只付一次（#889/#891 已验证模式）：同步 fixture 内
    直接预热（render_jpeg 为同步方法，无事件循环在场——与 webgl 四件
    经 asyncio.run 装配同语义，本文件测试均为同步函数无需 asyncio）。
    面板必须线程版保活（#891：raster 出图页经 /api/cards 拉任务卡贴图，
    面板死则 evaluate 挂起）；异常安全同 test_vision_webgl（预热失败自清理）。

    状态纪律：world 跨用例共享，测试各自显式自设法兰位姿；渲染状态
    （make_render_state 默认：default 光照/零畸变/0.2mm 框线）与
    toolhead.light_on=True（DO_00 真值）跨用例共享且本文件不修改——
    回归对象就是真实性栈默认状态。"""
    world = default_world(seed=42)
    panel_url, panel_server, panel_thread = start_panel_server_thread(world)
    capture = CaptureService(
        world,
        make_render_state(),
        VirtualCamera(),
        WebGLRenderer(page_url=lambda: panel_url + "/capture.html"),
    )
    try:
        capture.render_jpeg()  # 预热：浏览器启动并加载出图页（首帧全量纹理）
    except BaseException:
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


def _detect_six_slot_colors(image: np.ndarray) -> dict[BlockColor, ColorCandidate]:
    """默认阈值路径六色各恰 1 个检出（DetectionService 公开入口）。

    返回 {槽色: 候选}；候选中心 = 色块质心（BGR 画面，行序无关）。"""
    service = DetectionService()
    found: dict[BlockColor, ColorCandidate] = {}
    for color in SLOT_COLORS:
        zh = EN_TO_ZH[color.value.upper()]
        detections, status = service.detect(image, zh, policy=SearchPolicy.DEFAULT_ONLY)
        assert status == "default", f"{color} 走档案路径（本回归只锁默认阈值链）"
        assert len(detections) == 1, (
            f"{color} 检出 {len(detections)} 个（期望恰 1 个：多检 = 串色/噪点伪检出，"
            f"少检 = {color} 未被生产管线识别，真实性栈回归）"
        )
        found[color] = detections[0]
    return found


def test_six_color_detection_over_blocks_frame(render_regression_rig) -> None:
    """六色检出回归：六方块帧（默认布局/默认光照）六色各恰 1 个、各归其块。"""
    world, capture = render_regression_rig
    world.move_flange(_blocks_frame_pose(world))
    image = _render_jpeg_frame(capture)

    found = _detect_six_slot_colors(image)

    # 归属标注（无串色）：每个检出中心最近的投影落点必须是自己的方块
    projected = {color: _project_block_top(world, color) for color in SLOT_COLORS}
    for color, det in found.items():
        best: BlockColor | None = None
        best_offset = float("inf")
        for other, (u, v) in projected.items():
            offset = math.hypot(det.center_px[0] - u, det.center_px[1] - v)
            if offset < best_offset:
                best, best_offset = other, offset
        assert best is not None, f"{color} 检出无投影邻居（projected 恒 6 元素，不可达）"
        assert best == color, (
            f"{color} 检出中心 ({det.center_px[0]:.0f}, {det.center_px[1]:.0f}) 就近归属 "
            f"{best.value}（期望 {color.value}：串色/检出落点偏移）"
        )
        assert best_offset <= _POSITION_MATCH_TOLERANCE_PX, (
            f"{color} 检出中心距投影落点 {best_offset:.0f}px（> {_POSITION_MATCH_TOLERANCE_PX:.0f}px）——"
            f"检出位置语义与方块真值脱钩（真实性栈把块检出推到哪去了）"
        )


def test_tray_slot_lines_and_fusion(render_regression_rig) -> None:
    """托盘帧全链回归：六槽候选齐全 → 槽线候选 6/6（0.2mm 默认线宽）→
    融合（fuse_tray_slots：六槽齐全、线证据三词表内且同源一致、槽心与真值 ±1mm）。"""
    world, capture = render_regression_rig
    tray_pose = _tray_frame_pose(world)
    world.move_flange(tray_pose)
    image = _render_jpeg_frame(capture)

    # 六槽彩色候选（槽印刷色块，DetectionService 默认阈值路径）
    candidates = list(_detect_six_slot_colors(image).values())

    # 槽黑框线检测（公开接口；0.2mm 线宽下六槽环均可检出 = 本回归基线）
    line_detector = TrayLineDetector()
    lines = line_detector.detect_tray_line_candidates(image, candidates)
    assert len(lines) == 6, (
        f"槽线候选 {len(lines)}/6（期望 6：默认 0.2mm 线宽下六槽同心框全可检出）——"
        f"线证据在真实性栈下丢失（渲染参数回退或检出回归，见模块 docstring 基线变更流程）"
    )
    for line in lines:
        assert line.occlusion_evidence in OCCLUSION_EVIDENCE_VOCABULARY, (
            f"槽线证据 {line.occlusion_evidence!r} 不在三词表 {sorted(OCCLUSION_EVIDENCE_VOCABULARY)}"
        )

    # 融合：生产匹配/透传数学 + 槽底平面解算（相机模型经公开 testkit 从世界
    # ground truth 合成，生产 calibrate 原样求解——模块 docstring 分层定位）
    model = synthesize_ground_truth_model(
        world,
        _SYNTH_REFERENCE_POSE,
        plane_z=_SLOT_FLOOR_PLANE_Z,
        anchor_touch_z=_ANCHOR_TOUCH_Z,
    )
    slots = fuse_tray_slots(candidates, lines, tray_pose, model, _ANCHOR_TOUCH_Z)
    assert len(slots) == 6, f"融合槽候选 {len(slots)}/6（期望 6：颜色候选不丢、线只增不改）"

    truths = _slot_truth_centers(world)
    for slot, color in zip(slots, SLOT_COLORS, strict=True):
        assert slot.color == color.value.upper(), f"槽颜色 {slot.color} != {color}"
        assert slot.source == "direct_line", (
            f"{color} 槽 source={slot.source}（期望 direct_line：六槽线证据齐全，"
            f"线检出丢失会退化为 direct_color——见模块 docstring 基线变更流程）"
        )
        assert slot.occlusion_evidence in OCCLUSION_EVIDENCE_VOCABULARY, (
            f"{color} 槽线证据 {slot.occlusion_evidence!r} 不在三词表 "
            f"{sorted(OCCLUSION_EVIDENCE_VOCABULARY)}（词表漂移，产出应恒在词表内）"
        )
        assert len(slot.evidence_ids) == 1, f"{color} 槽 evidence_ids={slot.evidence_ids}（期望恰 1 条 tray_line 标签）"
        suffix = slot.evidence_ids[0].split(":")[-1]
        assert suffix == slot.occlusion_evidence, (
            f"{color} 槽标签尾词 {suffix!r} 与 occlusion_evidence {slot.occlusion_evidence!r} "
            f"不一致（同源漂移：标签与槽证据应取同一 tray_line 词表值）"
        )
        assert suffix in OCCLUSION_EVIDENCE_VOCABULARY, (
            f"{color} 槽 evidence_ids={slot.evidence_ids}（tray_line:<quality>:<证据> 标签尾词须在词表内）"
        )
        truth_x, truth_y = truths[color]
        error_m = math.hypot(slot.center_xy_m[0] - truth_x, slot.center_xy_m[1] - truth_y)
        assert error_m <= _SLOT_CENTER_TOLERANCE_M, (
            f"{color} 槽中心解算 ({slot.center_xy_m[0]:.4f}, {slot.center_xy_m[1]:.4f}) "
            f"偏离真值 ({truth_x:.4f}, {truth_y:.4f}) 达 {error_m * 1000:.1f}mm"
            f"（> {_SLOT_CENTER_TOLERANCE_M * 1000:.0f}mm：检出/融合/解算链路节拍漂移）"
        )
