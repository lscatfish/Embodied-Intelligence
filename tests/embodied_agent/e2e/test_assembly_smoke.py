# SPDX-License-Identifier: Apache-2.0
"""端到端冒烟主链路：真实 TCP 客户端 ↔ 仿真双服务端（机械臂 + 视觉渲染），全栈走通。

覆盖核心接缝（不依赖真机）：
- 探活复用业务连接：probe 后业务连接建立（单客户端语义下不假离线）；
- 视觉检测链路（#697 期 1 由 vm_smoke 照片池切换为渲染链路）：VmClient CAPTURE
  → vision_server 渲染当前世界 → OpenCVDetectBackend 本地检测 + 全局相机模型
  解算 → 绝对坐标米，对引擎方块真值断言（L2 只断行为与真值一致，不重复锁数学）；
- 机器人命令链路：RobotClient → RobotService → GETPOSE/MOVEJ。

拍照链路接缝自 #697 期 2 起由任务一主链路 L2 覆盖（test_task1_linked_flow，
任务流内断言 CAPTURE 落盘新渲染图），本文件不再单列冒烟用例。

全栈装配（双服务端 + 相机模型真值 + 真实客户端/服务对象）共享
linked_rig_testkit（#697 期 2 收敛，与任务主链路 L2 同一 rig）。
vm_smoke 的真照片回归角色保留在 vision 测试（#573 定案），不再进 e2e 目录。

语音与任务编排不在本测试范围（test_agent_flow / test_task1_linked_flow 覆盖）。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest
import pytest_asyncio

from embodied_agent.vision.models import VisionObject
from robot_protocol.placement_math import wrap_yaw_deviation_deg
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import SOURCE_AREA_OBS
from simulator.world.entities import CAMERA_DX_DEFAULT, BlockColor
from simulator.world.spring import FLANGE_DOWN_QUATERNION

# 本目录入 sys.path（联动 rig 装配 testkit，#697 期 2 收敛单一实现）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from linked_rig_testkit import start_linked_rig  # noqa: E402
from render_testkit import webgl_available  # noqa: E402

# 联动 e2e 依赖真实 WebGL 出图（#752 渲染统一）：无浏览器/GPU 环境整体跳过
# （环境在线性例外，tests/AGENTS.md 已登记；真机部署机有 Edge）
pytestmark = [
    pytest.mark.skipif(
        not webgl_available(),
        reason="联动 e2e 需 playwright + 系统 Edge + GPU（无浏览器/GPU 环境跳过，见 tests/AGENTS.md 登记）",
    ),
    pytest.mark.xdist_group(
        "render_gpu"
    ),  # 真 GPU 出图测试同组串行：多 headless 浏览器并发抢独显会互相拖超时（#926 统一 render_gpu 组，与 simulator 侧 GPU 用例同组）
    pytest.mark.webgl_gpu,  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
]

# 检测观察悬停高度（基坐标系 z，米）：视野半宽 ≈0.21m——单块正对拍照下其余
# 色块/任务卡不出画面，托盘槽色（同色干扰源）不入画
_OBSERVE_Z = 0.4

# 检测结果与引擎真值的容差（米）：渲染噪声 ±2px 级 + 检测边界，设计文档期 1
# 口径 ≤10mm 起步（#697 Q2）；角度容差（度）同噪声量级
_POS_TOLERANCE_M = 0.01
_ANGLE_TOLERANCE_DEG = 5.0
# 估高系统性偏差容差（米）：渲染掩码含侧面色带 → 单目估高偏高 4~7mm 量级
# （test_e2e_assembly 同口径实测），容差放宽到 15mm
_Z_TOLERANCE_M = 0.015


def _down_pose(x: float, y: float, z: float) -> RobotPose:
    """法兰朝下工作姿态位姿（docs/design/coordinate-system.md §1）。"""
    return RobotPose(
        x=x,
        y=y,
        z=z,
        qw=FLANGE_DOWN_QUATERNION[0],
        qx=FLANGE_DOWN_QUATERNION[1],
        qy=FLANGE_DOWN_QUATERNION[2],
        qz=FLANGE_DOWN_QUATERNION[3],
    )


@pytest_asyncio.fixture
async def stack(tmp_path):
    """真实全栈 rig（装配见 linked_rig_testkit：仿真双服务端 + 相机模型真值
    + 真实客户端/OpenCV 检测后端，客户端保持惰性连接）。"""
    rig = await start_linked_rig(tmp_path)
    try:
        yield {
            "config": rig.config,
            "vm_client": rig.vm_client,
            "robot_client": rig.robot_client,
            "vision": rig.backend,
            "robot_service": rig.robot_service,
            "world": rig.world,
            "image_dir": rig.image_dir,
            "capture_home": rig.capture_home,
        }
    finally:
        await rig.aclose()


class TestProbeReusesBusinessConnection:
    """探活复用业务连接（红徽标 bug 修复的 E2E 验证）。"""

    @pytest.mark.asyncio
    async def test_robot_probe_establishes_business_connection(self, stack):
        assert stack["robot_client"].is_connected is False
        assert await stack["robot_client"].probe() is True
        assert stack["robot_client"].is_connected is True
        # 探活建立的即业务连接：后续业务命令走同一连接正常服役
        assert await stack["robot_client"].grip() is True

    @pytest.mark.asyncio
    async def test_vision_probe_then_business_same_connection(self, stack):
        assert await stack["vm_client"].probe() is True
        assert stack["vm_client"].is_connected is True
        # 探活后业务拍照仍走同一连接：CAPTURE 渲染当前世界并正常返回新图
        # （vision_server 不实现 VM 颜色命令，业务视觉一律走 CAPTURE→OpenCV 链路）
        path = await stack["vm_client"].capture_task_card()
        assert path
        assert Path(path).name.startswith("00_")


class TestVisionChainAbsoluteCoords:
    @pytest.mark.asyncio
    async def test_detect_matches_engine_ground_truth(self, stack):
        world = stack["world"]
        # 检测目标取 BLUE：默认布局里距基座最近（工作半径内可预偏到位），单色画面干净
        block = next(b for b in world.blocks if b.color is BlockColor.BLUE)
        block_x, block_y = world.table_to_base(block.x, block.y)

        # 移动到该块正上方观察位：法兰 X 预偏 −相机安装偏移使光心正对目标，
        # 避免偏轴侧面色带破坏「实心正方形」检测约束——本 rig 沿用内置占位
        # mount dx=0.10（sim 侧 test_e2e_assembly 已切 simulator.yaml 真相源，
        # #1144；agent rig 切 yaml 属遗留，见 devlog 2026-08-31）
        assert await stack["robot_service"].move_to(_down_pose(block_x - CAMERA_DX_DEFAULT, block_y, _OBSERVE_Z))
        capture_pose = await stack["robot_service"].get_pose()

        objects: list[VisionObject] = await stack["vision"].detect("BLUE", SOURCE_AREA_OBS, capture_pose)
        assert len(objects) == 1  # 默认布局每色一块；托盘槽色不入画面
        obj = objects[0]
        # 绝对坐标对引擎真值（世界局部系 → 基系）
        assert obj.x == pytest.approx(block_x, abs=_POS_TOLERANCE_M)
        assert obj.y == pytest.approx(block_y, abs=_POS_TOLERANCE_M)
        # z = 台面解算平面接触高度（issue #1332：方块 XY 用台面存档解算，z 非块高；
        # 块顶真值见多目链路——test_multiview_recovery / 仿真真值对照）
        from linked_rig_testkit import TABLE_TOUCH_Z

        assert obj.z == pytest.approx(TABLE_TOUCH_Z, abs=_Z_TOLERANCE_M)
        # 朝向对引擎真值 yaw 折叠后的规范角（obj.angle 为 canonical 角 [-45°,45°)；
        # 用生产 wrap_yaw_deviation_deg 折叠真值再断言，消除布局把 BLUE yaw 改到
        # 规范区间外的脆性耦合）
        assert obj.angle == pytest.approx(wrap_yaw_deviation_deg(math.degrees(block.yaw)), abs=_ANGLE_TOLERANCE_DEG)
        assert obj.capture_pose is capture_pose


class TestRobotChain:
    @pytest.mark.asyncio
    async def test_get_pose_and_move(self, stack):
        svc = stack["robot_service"]
        flange = stack["world"].toolhead.flange
        pose = await svc.get_pose()
        assert pose.x == pytest.approx(flange.x)  # 仿真世界默认法兰位姿
        assert await svc.move_to(RobotPose(x=0.35, y=-0.1, z=0.2, qw=1.0)) is True
