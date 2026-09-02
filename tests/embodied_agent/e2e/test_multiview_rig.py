# SPDX-License-Identifier: Apache-2.0
"""e2e rig 上直接驱动多目测量的调试入口（issue #1332 联动验证）。

验证链路：真实 OpenCV 检测仿真渲染图 + 仿真机械臂换位 + 多目质量闸 +
顶面接触高度对仿真世界真值。真值对照（方案 §10 L2）：世界状态是唯一
几何真值，多目 top_contact_z_m 与块顶接触真值（BLOCK_TOP_TOUCH_Z）比对。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "agent"))

from linked_rig_testkit import BLOCK_TOP_TOUCH_Z, start_linked_rig  # noqa: E402

from embodied_agent.vision.multiview import MultiViewHeightMeasurement, TaskMotionMultiviewAdapter  # noqa: E402
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import SOURCE_AREA_OBS  # noqa: E402


@pytest.mark.asyncio
@pytest.mark.xdist_group("render_gpu")
async def test_multiview_recovers_block_top_truth(tmp_path):
    """基线不足时换站恢复：粗拍+归中（光轴近块）→ 换横向站 → 三角化过闸，顶面真值 ±5mm。"""
    rig = await start_linked_rig(tmp_path)
    try:
        multiview = MultiViewHeightMeasurement(
            robot=rig.robot_service,
            vision=rig.vision,
            evidence_root=tmp_path / "evidence",
            settle_delay_s=0.0,
        )
        from embodied_agent.motion.configuration import MotionConfigurationRepository
        from embodied_agent.motion.executor import MotionManager
        from simulator.world.layout import FLANGE_DOWN_QUATERNION

        source_obs = RobotPose(-0.702, -0.018, 0.4, *FLANGE_DOWN_QUATERNION)
        side_obs = RobotPose(-0.552, -0.018, 0.4, *FLANGE_DOWN_QUATERNION)
        rig.waypoints.set(SOURCE_AREA_OBS, source_obs)
        rig.waypoints.set("source_sub_1", side_obs)
        manager = MotionManager(MotionConfigurationRepository.create(tmp_path / "motion.json"), rig.robot_service)
        motion = await manager.start_task2()

        measurement = await multiview.measure_block(
            "蓝",
            size_mm=30.0,
            waypoint="source_area_obs",
            stations=[SOURCE_AREA_OBS, "source_sub_1"],
            motion=TaskMotionMultiviewAdapter(motion, rig.robot_service, area="source"),
        )
        assert measurement.quality.status == "valid", measurement.quality
        assert measurement.top_contact_z_m == pytest.approx(BLOCK_TOP_TOUCH_Z, abs=5e-3)
    finally:
        await rig.aclose()
