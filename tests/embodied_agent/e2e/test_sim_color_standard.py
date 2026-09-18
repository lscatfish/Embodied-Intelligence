# SPDX-License-Identifier: Apache-2.0
"""仿真九色渲染标准锁色（用户 2026-09-18 实测色卡，替换 #1330 工程近似值）。

色源单一事实源 = simulator/web/static/scene/entities.js COLOR_RGB（OptiX 侧
params.py 镜像由 test_params.py 锁两表一致）。本测试在真实渲染链上收口：

- bj1-3 rig（九块全台面）起 WebGL 真出图，悬停九块簇上方拍源区帧（探位保证
  九块全入帧且托盘槽色块出帧——同帧多候选会污染逐色「恰 1 检出」断言）；
- 生产检测面 detect_multi_sync（默认阈值路径，profile_state 须为 default）
  逐色断言恰 1 检出、检出中心与生产 VirtualCamera 投影落点对齐；
- 检出中心采样 HSV（3×3 中位，同 render/contract.py 口径）：须落本色列域、
  不落其余八色任何域（九色互斥串色矩阵）、且本次定稿引入的 V/H 判别段
  （detector.py DEFAULT_THRESHOLDS 头注）中段非贴边。

判别段中段表只锁 2026-09-18 定稿新增的判别边界（青绿 H 界、粉紫/橙棕 V 界、
绿/紫 V 下限放宽段）；六色历史 H 段界（issue #141 橙黄 24/25）不在此重复锁。
预期值由 2026-09-18 探针实测定稿（每色实测 HSV 见 detector.py 头注），改色值/
改光照预设/改阈值域须同步本表与 detector.py。
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

pytest.importorskip("cv2")

# 本目录 / tests/simulator 入 sys.path（rig testkit 与 render_testkit 符号，
# 同 test_bj1_layout_rig 跨目录复用先例）
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "simulator"))

from linked_rig_testkit import start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402

from embodied_agent.vision.opencv.detector import DEFAULT_THRESHOLDS  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402
from simulator.render.camera import (  # noqa: E402
    CAMERA_HEIGHT,
    CAMERA_WIDTH,
    VirtualCamera,
)
from simulator.world.spring import FLANGE_DOWN_QUATERNION  # noqa: E402

# 探位（法兰基系坐标）：光心对准九块簇中心 (−0.20, +0.10)（相机安装偏移
# CAMERA_DX_DEFAULT=0.10 沿基 X 预补偿），z=0.45——v 向半宽 ≈0.154 罩住块簇
# y 展布 [−0.01, +0.15]，同时把托盘（bj1-3 fixture 坐标为工作台局部系，托盘
# 基系位姿 ≈ (−0.207, −0.174)，最近槽色块 y≈−0.086）推出帧外
_PROBE_FLANGE_X = -0.30
_PROBE_FLANGE_Y = 0.10
_PROBE_FLANGE_Z = 0.45
_PROBE_WAYPOINT = "color_std_probe"

# 块顶面中心投影落点与帧缘最小余量（px）：边缘采样无余量 = 探位失效
_EDGE_MARGIN_PX = 150.0
# 检出中心与投影落点容差（px）：块 30mm 在 0.45m 悬停下 ~170px 宽（contract.py
# 同款口径取 60px，锁位置语义而容忍边缘亚像素差异）
_CENTER_TOLERANCE_PX = 60.0

# 判别段中段期望（H/S/V 通道 → (下, 上) 开区间断言；None 通道不锁）——只含
# 2026-09-18 定稿引入的 V 判别边界与 V 下限放宽段；H 判别（青绿界 85、粉紫
# 橙棕 H 同族不可分）由下方「互斥串色矩阵」断言覆盖，不再单独锁中段
_MIDBAND: dict[str, dict[str, tuple[int, int]]] = {
    "green": {"V": (90, 255)},  # V 下限放宽段
    "purple": {"V": (80, 155)},  # 粉紫 V 界 + V 下限放宽段
    "pink": {"V": (200, 255)},  # 粉紫 V 界
    "orange": {"V": (200, 255)},  # 橙棕 V 界
    "brown": {"V": (100, 160), "S": (170, 255)},  # 橙棕 V 界
}

_NINE = ["red", "orange", "yellow", "green", "blue", "purple", "cyan", "pink", "brown"]

pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="锁色渲染需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group("render_gpu"),  # 真 GPU 出图测试同组串行（#926）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁快速通道
]


def _in_ranges(hsv: tuple[int, int, int], ranges: list[dict[str, tuple[int, int]]]) -> bool:
    """像素 HSV 是否完全落入 HSV 三通道域（域数值 import 自生产，不复制）。"""
    h, s, v = hsv
    return any(
        r["H"][0] <= h <= r["H"][1] and r["S"][0] <= s <= r["S"][1] and r["V"][0] <= v <= r["V"][1] for r in ranges
    )


def _sample_hsv(image, u: float, v: float) -> tuple[int, int, int]:
    """(u, v) → 3×3 邻域中位采样 HSV（render/contract.py 同口径）。"""
    ui, vi = round(u), round(v)
    patch = image[vi - 1 : vi + 2, ui - 1 : ui + 2]
    bgr = tuple(int(c) for c in np.median(patch.reshape(-1, 3), axis=0))
    hsv = cv2.cvtColor(np.array([[bgr]], dtype=np.uint8), cv2.COLOR_BGR2HSV)[0, 0]
    return (int(hsv[0]), int(hsv[1]), int(hsv[2]))


@pytest.mark.asyncio
@pytest.mark.timeout(120)
async def test_nine_color_render_standard(tmp_path: Path) -> None:
    """九色渲染标准（2026-09-18 实测色卡）在真实渲染 + 默认阈值检测链上单命中。"""
    rig = await start_linked_rig(tmp_path, layout_name="bj1-3")
    try:
        assert len(rig.world.blocks) == 9
        pose = RobotPose(
            x=_PROBE_FLANGE_X,
            y=_PROBE_FLANGE_Y,
            z=_PROBE_FLANGE_Z,
            qw=FLANGE_DOWN_QUATERNION[0],
            qx=FLANGE_DOWN_QUATERNION[1],
            qy=FLANGE_DOWN_QUATERNION[2],
            qz=FLANGE_DOWN_QUATERNION[3],
        )
        rig.waypoints.set(_PROBE_WAYPOINT, pose, note="九色锁色探位")
        await rig.robot_service.goto_waypoint(_PROBE_WAYPOINT)
        frame = await rig.vision.capture_task_card()
        assert Path(frame).is_file()
        image = cv2.imread(str(frame))
        assert image is not None, f"无法读取渲染帧: {frame}"

        # 生产投影：九块顶面中心落点 + 帧缘余量（公开 VirtualCamera，不复制相机数学）
        camera = VirtualCamera()
        view = camera.view_from_toolhead(rig.world.toolhead)
        projected: dict[str, tuple[float, float]] = {}
        for block in rig.world.blocks:
            p = rig.world.block_pose(block)
            uv = camera.project(view, (p.x, p.y, p.z + block.height / 2.0))
            assert uv is not None, f"{block.color.value} 投影在近裁剪面后（探位失效）"
            u, v = uv
            margin = min(u, v, CAMERA_WIDTH - u, CAMERA_HEIGHT - v)
            assert margin >= _EDGE_MARGIN_PX, (
                f"{block.color.value} 投影 ({u:.0f}, {v:.0f}) 帧缘余量 {margin:.0f}px"
                f" < {_EDGE_MARGIN_PX}px（探位失效：托盘入帧或块贴边都会污染逐色断言）"
            )
            projected[block.color.value] = (u, v)

        # 生产检测面：默认阈值路径（探位无颜色档案，profile_state 须为 default）
        result = await asyncio.to_thread(rig.backend.detect_multi_sync, str(frame), _NINE, _PROBE_WAYPOINT)
        for color in _NINE:
            detections, profile_state = result[color]
            assert profile_state == "default", f"{color} 应走默认阈值路径，得到 {profile_state}"
            assert len(detections) == 1, (
                f"{color} 检出 {len(detections)} 个（期望恰 1：块簇外无同色目标——"
                f"托盘须出帧；多点 = 串色/伪检出，0 = 色值或阈值域漂移，帧: {frame}）"
            )
            det = detections[0]
            pu, pv = projected[color]
            offset = ((det["center_u"] - pu) ** 2 + (det["center_v"] - pv) ** 2) ** 0.5
            assert offset <= _CENTER_TOLERANCE_PX, (
                f"{color} 检出中心 ({det['center_u']:.0f}, {det['center_v']:.0f}) "
                f"偏离投影落点 ({pu:.0f}, {pv:.0f}) 达 {offset:.0f}px"
            )

            hsv = _sample_hsv(image, det["center_u"], det["center_v"])
            ranges_by_color = {c.upper(): r for c, r in DEFAULT_THRESHOLDS.items()}
            assert _in_ranges(hsv, ranges_by_color[color.upper()]), (
                f"{color} 实测 HSV {hsv} 不在本色域（色值与阈值域脱钩，帧: {frame}）"
            )
            aliens = [
                other for other, ranges in ranges_by_color.items() if other != color.upper() and _in_ranges(hsv, ranges)
            ]
            assert not aliens, f"{color} 实测 HSV {hsv} 同时命中 {aliens}（串色，帧: {frame}）"

            band = _MIDBAND.get(color, {})
            channels = {"H": hsv[0], "S": hsv[1], "V": hsv[2]}
            for channel, (lo, hi) in band.items():
                assert lo < channels[channel] < hi, (
                    f"{color} 实测 {channel}={channels[channel]} 不在判别中段 ({lo}, {hi})"
                    f"（贴边 = 域界与色值裕量不足，帧: {frame}）"
                )
    finally:
        await rig.aclose()
