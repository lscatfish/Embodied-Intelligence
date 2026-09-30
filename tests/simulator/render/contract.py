# SPDX-License-Identifier: Apache-2.0
"""WebGL/OptiX 共享渲染契约（#926 自动业务契约闸）：单点断言，两 adapter 复用。

只经 `SceneRenderer`/`CaptureService` 公开接口驱动 adapter（render/render_jpeg），
不读私有字段、不复制生产数学：

- 色检测走生产 `ColorDetector.detect_all`（HSV 阈值与颜色档案数学只 import 不复制；
  六色门消费契约摆位生产采样入库的颜色档案，见 `_CONTRACT_PROFILE_DIR`）；
- 投影 oracle 走公开 `VirtualCamera.project`/`project_camera`（相机数学单一源）；
- 渲染参数切换走生产 `RenderState.set_*` 与 `world.toolhead.light_on`（DO_00 真值）。

契约内容（每节先复位基态，顺序无关）：

1. 形状/dtype/内容合法：严格 expected 分辨率、BGR uint8、非空帧（min < max）；
2. 渲染无副作用：`world.panel_view()` 与渲染运行态（档位/激活材质/畸变）前后不变；
3. 固定标志点位置语义：六方块顶面中心经 `VirtualCamera.project` 投影，生产
   `ColorDetector.detect_all` 六色各恰 1 个（互相排除跨色检出，锁"橙黄不串色"）、
   检出中心与投影落点对齐（同一投影数学在两 adapter 上同一落点）；
4. 双光源正交：`ambient_only` 显著暗于 `default`；腕部光开/关改变亮度且不动环境档；
5. 材质档只影响对应表面：table 换 `white_paper` 后亮度显著变化、六色检出仍各恰 1
   （两 adapter 消费同一 `MaterialProfile`）；PBR 光泽（#959）：table 换
   `reflective`（roughness 0.15）后高光对比度显著强于 white_paper（0.85 漫反射）；
6. 畸变方向与公开 oracle 一致：非零五参数（桶形 k1 主项）下
   `project_camera`（带同系数）预测像素命中方块色域、针孔预测像素不命中——
   内容确实被 warp 到预测位置，非直通；
7. 任务卡纹理方向（#955）：不对称纹理卡（四象限 + 中心黑白条）上传后悬停
   出图，四象限采样与 `VirtualCamera.project` oracle 一致——UV 不镜像、不倒置。

本文件不是 pytest 收集文件（无 test_ 前缀）；WebGL/OptiX 的 GPU 测试文件经
`assert_renderer_contract` 消费（#926：删两引擎重复断言，契约单一实现）。
同步函数（内部直调 capture.render）；async 测试经 `asyncio.to_thread` 整体包一层。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace
from pathlib import Path

import cv2
import numpy as np
from render_testkit import make_render_state

from embodied_agent.vision.opencv.color_profile import ColorProfileStore
from embodied_agent.vision.opencv.detector import DEFAULT_THRESHOLDS, ColorDetector
from robot_protocol.pose import RobotPose
from simulator.render.camera import CAMERA_HEIGHT, CAMERA_WIDTH, VirtualCamera
from simulator.render.capture import CaptureService
from simulator.render.state import RenderState
from simulator.world.entities import CAMERA_DX_DEFAULT
from simulator.world.layout import FLANGE_HOME_Z, WORKBENCH_DEFAULT_X, WORKBENCH_DEFAULT_Y, default_world
from simulator.world.spring import FLANGE_DOWN_QUATERNION
from simulator.world.world import SimWorld

# 契约悬停位：光心正对来源区六方块条带中心（工作台局部 x=-0.15, y=0），法兰
# z=0.46（#1904 实机 FOV 47.9° 收窄视野后重调：0.40 下四块越帧缘 −51px；0.46 全块
# 余量 ≥99px 且距基座 0.882m 在工作半径 0.8865m 内——更高会触半径闸）——视野罩住
# 全部六块且托盘（局部 x=+0.18）在画面外，每色恰 1 个检出才可判"橙黄不串色"；
# x 方向预偏 −CAMERA_DX_DEFAULT（相机安装偏移，法兰朝下 yaw=0 时光心 = 法兰 +
# (dx, 0, 0)）
_CONTRACT_LOCAL_X = -0.15
_CONTRACT_LOCAL_Y = 0.0
_CONTRACT_FLANGE_Z = 0.46
# 畸变节摆位：世界初始拍照位（layout.py 常量）预偏 −x 0.08m——#1904 实机 FOV
# 47.9° 下原位方块整体出左缘（u=−323），预偏把条带拉回帧内左区（针孔余量 172px、
# 大半径保留畸变区分度，warp 最大位移 140px）；半径闸内（0.828m < 0.8865m）
_HOME_POSE = RobotPose(
    x=WORKBENCH_DEFAULT_X,
    y=WORKBENCH_DEFAULT_Y,
    z=FLANGE_HOME_Z,
    qw=FLANGE_DOWN_QUATERNION[0],
    qx=FLANGE_DOWN_QUATERNION[1],
    qy=FLANGE_DOWN_QUATERNION[2],
    qz=FLANGE_DOWN_QUATERNION[3],
)
# 畸变检查主项：桶形 k1=-0.5，边缘位移逾 140px，远超采样容差
_CONTRACT_DISTORTION = (-0.5, 0.0, 0.0, 0.0, 0.0)
_DISTORTION_POSE = replace(_HOME_POSE, x=_HOME_POSE.x - 0.08)
# 检出中心与投影落点容差（px）：方块 30mm 在 0.4m 悬停下 ~200px 宽，60px 锁
# 位置语义（两 adapter 同一投影数学同一落点）而容忍边缘亚像素差异
_CENTER_TOLERANCE_PX = 60.0


@dataclass(frozen=True)
class RendererContract:
    """一次契约执行的期望与驱动对象（fixture 由 make_contract_rig 构造）。"""

    world: SimWorld
    state: RenderState
    width: int = CAMERA_WIDTH
    height: int = CAMERA_HEIGHT
    label: str = "renderer"


def make_contract_rig() -> tuple[SimWorld, RenderState]:
    """固定契约 fixture（#926 自动闸与人工样图导出同一摆位）：默认布局世界 +
    默认渲染状态，法兰悬停到六方块条带正上方（常量见模块头）。

    返回 (world, state)；相机/渲染器由调用方按被测 adapter 构造
    （VirtualCamera 全分辨率 + WebGLRenderer/OptixRenderer → CaptureService）。
    """
    world = default_world(seed=42)
    center_x, center_y = world.table_to_base(_CONTRACT_LOCAL_X, _CONTRACT_LOCAL_Y)
    world.move_flange(
        RobotPose(
            x=center_x - CAMERA_DX_DEFAULT,
            y=center_y,
            z=_CONTRACT_FLANGE_Z,
            qw=FLANGE_DOWN_QUATERNION[0],
            qx=FLANGE_DOWN_QUATERNION[1],
            qy=FLANGE_DOWN_QUATERNION[2],
            qz=FLANGE_DOWN_QUATERNION[3],
        )
    )
    return world, make_render_state()


def _reset_baseline(state: RenderState, world: SimWorld) -> None:
    """共享渲染状态复位基态：lighting=default、腕部光开（DO_00 真值）、零畸变、
    默认材质——每节渲染前自复位，顺序无关、不依赖上一节残留。"""
    state.set_lighting("default")
    world.toolhead.light_on = True
    state.set_distortion((0.0, 0.0, 0.0, 0.0, 0.0))
    state.set_material("table", "painted_steel")
    state.set_material("tray_board", "tray_default")


def _state_signature(state: RenderState) -> tuple:
    """渲染运行态签名（档位 + 激活材质 + 畸变；无副作用断言消费）。"""
    view = state.view()
    return (view.lighting, dict(view.materials), view.distortion)


def sample_hsv(image: np.ndarray, u: float, v: float) -> tuple[int, int, int]:
    """(u, v) → 3×3 邻域中位采样的 HSV（抑制低采样数路径追踪噪点，锁色域归属）。

    像素采样 HSV 的共享原语（渲染契约 + e2e 九色锁色测试单一事实源，Standards
    评审 P1-1 收敛公开）。"""
    ui, vi = round(u), round(v)
    patch = image[vi - 1 : vi + 2, ui - 1 : ui + 2]
    bgr = tuple(int(c) for c in np.median(patch.reshape(-1, 3), axis=0))
    pixel = np.array([[bgr]], dtype=np.uint8)
    hsv = cv2.cvtColor(pixel, cv2.COLOR_BGR2HSV)[0, 0]
    return (int(hsv[0]), int(hsv[1]), int(hsv[2]))


def _hsv_in_color_range(hsv: tuple[int, int, int], color: str, profiles: dict[str, dict]) -> bool:
    """像素 HSV 是否命中契约颜色档案的色相域（档案 ranges import 自生产编译产物）。

    档案缺失色回退生产默认阈值（与检测管线 PROFILE_THEN_DEFAULT 缺省语义一致）。
    """
    h, s, _ = hsv
    profile = profiles.get(color.upper())
    if profile is not None:
        ranges = [r for matcher in profile["matchers"] for r in matcher["ranges"]]
        return any(r["H"][0] <= h <= r["H"][1] and s >= r["S"][0] - 5 for r in ranges)
    return any(r["H"][0] <= h <= r["H"][1] and s >= r["S"][0] - 5 for r in DEFAULT_THRESHOLDS[color.upper()])


def _highlight_contrast(image: np.ndarray) -> float:
    """高光对比度：模糊抑制路径追踪噪点后 p99.9 / 中位数（光滑面的光源镜面反射
    拉高峰值，漫反射面平坦 → 比值 ≈ 1；与绝对亮度解耦，锁 PBR roughness 生效）。"""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY).astype(np.float32)
    blurred = cv2.blur(gray, (9, 9))
    return float(np.percentile(blurred, 99.9)) / max(float(np.median(blurred)), 1.0)


def _block_marker_points(world: SimWorld) -> list[tuple[str, tuple[float, float, float], tuple[float, float]]]:
    """六方块固定标志点：颜色 + **顶面中心**世界坐标 + 针孔投影像素（公开 oracle）。

    顶面 = 块心上方半高（贴纸在块局部 +Z height/2 + 0.1mm；#1422 高度 per-block）。
    #1816 起默认等高 30mm（#1422 曾差异化 26~31mm），标记点按各块 `height` 取——
    与 #1422 前「全部 30mm、标记点不动」行为一致。
    """
    camera = VirtualCamera()
    view = camera.view_from_toolhead(world.toolhead)
    markers = []
    for block in world.blocks:
        pose = world.block_pose(block)
        point = (pose.x, pose.y, pose.z + block.height / 2.0)
        uv = camera.project(view, point)
        assert uv is not None, f"{block.color} 投影在近裁剪面后（契约摆位失效）"
        u, v = uv
        assert 2 < u < CAMERA_WIDTH - 2 and 2 < v < CAMERA_HEIGHT - 2, (
            f"{block.color} 投影 {(u, v)} 贴画面边缘（契约摆位失效，边缘采样无余量）"
        )
        markers.append((block.color.value.upper(), point, (u, v)))
    return markers


# 契约颜色档案（#1956）：三渲染引擎（raster/pathtrace/optix）对契约摆位帧的
# 生产采样入库（sample_color_region 生产采样链，每引擎一样本/色，编译为多
# matcher 并列）——六色门走档案路径检测，与实机生产方式（标定页采色档案、
# PROFILE_THEN_DEFAULT）同构；默认表是实机色带的兜底，渲染输出与实机带
# 存在引擎性偏差（raster 紫反照率 145 → 输出 153 撞死区）时以档案为准。
# 渲染观感/光照变化致检出失败时重采更新本档案，勿手改数值。
_CONTRACT_PROFILE_DIR = Path(__file__).parent / "contract_colors"
_CONTRACT_PROFILE_WAYPOINT = "contract"


def _contract_profiles(world: SimWorld) -> dict[str, dict]:
    """契约在帧内的方块色 → 编译档案（缺失色回退默认阈值路径）。"""
    store = ColorProfileStore(base_dir=_CONTRACT_PROFILE_DIR)
    profiles: dict[str, dict] = {}
    for color in {block.color.value.upper() for block in world.blocks}:
        compiled = store.profile_for(_CONTRACT_PROFILE_WAYPOINT, color)
        if compiled is not None:
            profiles[color] = compiled
    return profiles


def _assert_color_gate(image: np.ndarray, world: SimWorld, context: str) -> None:
    """生产 ColorDetector.detect_all（契约颜色档案路径）：六色各恰 1 个（互相
    排除跨色检出）且检出中心与投影落点对齐（固定标志点位置语义）。"""
    detector = ColorDetector()
    detections = detector.detect_all(image, detector.colors(), profiles=_contract_profiles(world))
    for color, _, (u, v) in _block_marker_points(world):
        found = detections.get(color, [])
        assert len(found) == 1, (
            f"[{context}] {color} 检出 {len(found)} 个（期望恰 1 个：契约摆位下托盘槽不在画面，"
            f"多检 = 跨色串色/噪点伪检出，少检 = {color} 块未被生产管线识别）"
        )
        center = found[0]
        # 检测出口为 dict（center_u/center_v，issue #357）；ColorCandidate 强类型
        # 只存在于 building 的 #1333 链路，未进入 final
        cu, cv = center["center_u"], center["center_v"]
        offset = math.hypot(cu - u, cv - v)
        assert offset <= _CENTER_TOLERANCE_PX, (
            f"[{context}] {color} 检出中心 ({cu:.0f}, {cv:.0f}) "
            f"偏离投影落点 ({u:.0f}, {v:.0f}) 达 {offset:.0f}px（> {_CENTER_TOLERANCE_PX}px，"
            f"投影/摆位/检出位置语义不一致）"
        )


def _assert_shape_and_content(capture: CaptureService, expected: RendererContract) -> np.ndarray:
    image = capture.render()
    assert image.dtype == np.uint8, f"[{expected.label}] dtype={image.dtype}（期望 uint8）"
    assert image.shape == (expected.height, expected.width, 3), (
        f"[{expected.label}] shape={image.shape}（期望 ({expected.height}, {expected.width}, 3)）"
    )
    assert image.size > 0 and int(image.min()) < int(image.max()), (
        f"[{expected.label}] 空帧/全一色 buffer（min={image.min()} max={image.max()}）"
    )
    return image


def assert_renderer_contract(capture: CaptureService, expected: RendererContract) -> None:
    """执行完整渲染契约（六节，见模块 docstring）；断言消息带 label 定位 adapter。"""
    world, state, label = expected.world, expected.state, expected.label

    # 1+2. 形状/dtype/内容合法 + 渲染无副作用（世界与渲染运行态前后不变）
    _reset_baseline(state, world)
    world_before = world.panel_view()
    state_before = _state_signature(state)
    _assert_shape_and_content(capture, expected)
    assert world.panel_view() == world_before, f"[{label}] 渲染改变了世界状态（快照语义被破坏）"
    assert _state_signature(state) == state_before, f"[{label}] 渲染改变了渲染运行态（档位/材质/畸变漂移）"

    # 3. 固定标志点 + 生产色检测（六色各恰 1、橙黄不串色、落点对齐）
    _reset_baseline(state, world)
    _assert_color_gate(capture.render(), world, label)

    # 4. 双光源正交：环境档对比 + 腕部光开关对比（环境档不受腕部光影响）
    _reset_baseline(state, world)
    world.toolhead.light_on = False  # 隔离环境光层变量
    state.set_lighting("default")
    bright = float(capture.render().mean())
    state.set_lighting("ambient_only")
    dark = float(capture.render().mean())
    assert dark < bright * 0.5, (
        f"[{label}] ambient_only 均值 {dark:.1f} 未显著暗于 default {bright:.1f}（环境光档语义失效）"
    )
    world.toolhead.light_on = True
    lit = float(capture.render().mean())
    world.toolhead.light_on = False
    unlit = float(capture.render().mean())
    assert lit > unlit * 1.5, f"[{label}] 腕部光开 {lit:.1f} 未显著亮于关 {unlit:.1f}（腕部光层语义失效）"
    assert state.view().lighting == "ambient_only", f"[{label}] 腕部光开关改变了环境光档（两层不正交）"

    # 5. 材质档只影响对应 surface：table 换 white_paper 亮度显著变化，方块色不受影响
    _reset_baseline(state, world)
    before_mean = float(capture.render().mean())
    state.set_material("table", "white_paper")
    after = capture.render()
    after_mean = float(after.mean())
    assert after_mean > before_mean + 5.0, (
        f"[{label}] table→white_paper 均值 {before_mean:.1f}→{after_mean:.1f} 变化不足（材质档未进入链路）"
    )
    _assert_color_gate(after, world, f"{label}/材质切换后")

    # 5b. PBR 光泽进入渲染链（#959）：table 换 reflective（roughness 0.15）后光源
    # 镜面反射产生高光——峰值/中位对比度显著高于 white_paper（roughness 0.85 漫反射）
    state.set_material("table", "reflective")
    glossy_contrast = _highlight_contrast(capture.render())
    paper_contrast = _highlight_contrast(after)
    assert glossy_contrast > paper_contrast * 1.2 + 0.05, (
        f"[{label}] reflective 高光对比度 {glossy_contrast:.2f} 未显著强于 white_paper {paper_contrast:.2f}"
        f"（PBR roughness 未进入渲染链）"
    )

    # 6. 畸变方向与 project_camera 同一模型（畸变预测像素命中、针孔落点已挪空）。
    # 在畸变节摆位执行（_DISTORTION_POSE，#1904 后原位块出左缘的预偏版）：方块贴
    # 画面左缘（归一化半径 ~0.9），k1=-0.5 的 warp 位移 ~140px 超方块可视半宽
    # （~93px）——条带居中位（§3 摆位）半径仅 ~0.3，位移 ~37px 与方块半宽同量级
    # 无法区分畸变/直通；托盘槽入画不影响本节逐点采样。
    _reset_baseline(state, world)
    world.move_flange(_DISTORTION_POSE)
    state.set_distortion(_CONTRACT_DISTORTION)
    image = _assert_shape_and_content(capture, expected)
    pinhole = VirtualCamera()
    distorted = VirtualCamera(distortion=_CONTRACT_DISTORTION)
    view = pinhole.view_from_toolhead(world.toolhead)
    distortion_profiles = _contract_profiles(world)
    max_shift, max_pin, max_color = 0.0, (0.0, 0.0), ""
    for color, point, _ in _block_marker_points(world):
        uv_dis = distorted.project(view, point)
        assert uv_dis is not None, f"[{label}] {color} 畸变投影在近裁剪面后"
        assert _hsv_in_color_range(sample_hsv(image, uv_dis[0], uv_dis[1]), color, distortion_profiles), (
            f"[{label}] {color} 畸变预测像素 {uv_dis} 未命中色域（warp 与 project_camera 不一致）"
        )
        uv_pin = pinhole.project(view, point)
        shift = math.hypot(uv_dis[0] - uv_pin[0], uv_dis[1] - uv_pin[1])
        if shift > max_shift:
            max_shift, max_pin, max_color = shift, uv_pin, color
    assert max_shift > 50.0, f"[{label}] warp 最大位移 {max_shift:.1f}px 不足，无法区分畸变/直通路径"
    assert not _hsv_in_color_range(sample_hsv(image, max_pin[0], max_pin[1]), max_color, distortion_profiles), (
        f"[{label}] 针孔预测像素 {max_pin} 仍命中 {max_color} 色域——内容未被 warp，疑为直通路径"
    )

    # 7. 任务卡纹理（#955）：不对称纹理卡四象限方向与公开投影 oracle 一致——
    # 上传 → 悬停卡上方 → render，UV 镜像/倒置任一错误都使采样落错象限；方向
    # 断言单一实现在 render_testkit.assert_card_quadrant_orientation（#960 建立，
    # WebGL raster/pathtrace 与 OptiX 三后端同一 fixture 同一断言）
    _reset_baseline(state, world)
    from render_testkit import assert_card_quadrant_orientation, asymmetric_card_png, hover_over_card

    world.set_card_image(1, asymmetric_card_png())
    hover_over_card(world, 1)
    assert_card_quadrant_orientation(capture.render(), world, 1, f"{label}/任务卡纹理")
