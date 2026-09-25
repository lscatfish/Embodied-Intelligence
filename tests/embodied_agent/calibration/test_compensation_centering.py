# SPDX-License-Identifier: Apache-2.0
"""补偿会话归中双拍接入测试（issue #673 期 5 / #783 拆块）：学习会话三处测量走
CenteredMeasurement，残差口径不变（取精拍帧）。

自 test_compensation_session 拆出（issue #783 债务 7）；共享装配收敛
compensation_testkit，归中专用 fake（CenteringCompensation*）与常量随本块居住。
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

# 跨目录导入测试工具（tests/vision 与 tests/agent 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from camera_model_testkit import (  # noqa: E402
    ANCHOR_TOUCH,
    consistent_detection,
    synthetic_model,
)
from compensation_testkit import _make_service, _start_kwargs  # noqa: E402
from step_testkit import (  # noqa: E402
    BIAS,
    FakeCompensationMotion,
    FakeCompensationRobot,
    FakeCompensationVision,
)

from embodied_agent.calibration.compensation.session import CompensationStage  # noqa: E402
from embodied_agent.motion.optical_centering import CenteredMeasurement  # noqa: E402
from embodied_agent.vision.service import PlacementMeasurement  # noqa: E402

# 合成模型与平面口径（与 test_centered_measurement 同源，camera_model_testkit 单一事实来源）
_CENTERING_SLOT_FLOOR = ANCHOR_TOUCH - 0.03
# 复检粗拍的一次性远场误差（+X 3mm）：精拍（光心附近）零误差——残差必须取精拍帧
_COARSE_RECHECK_ERROR_M = 0.003


class CenteringCompensationMotion(FakeCompensationMotion):
    """补归中微移记录的运动 fake：move_to_centered_observation 只留痕。"""

    def __init__(self):
        super().__init__()
        self.centering_moves = 0

    async def move_to_centered_observation(self, pose, *, area):
        self.centering_moves += 1
        return True


def _pixel_at(obj, pose, *, block_top: bool = False) -> dict:
    """对象世界位置经 cv2 投影 oracle 落像素（与生产解算链路同一数学，不复刻公式）。

    block_top=True 落在落槽块顶平面（复检口径，2026-09-25 红块事故后生产语义）。
    """
    plane = _CENTERING_SLOT_FLOOR + 0.03 if block_top else _CENTERING_SLOT_FLOOR
    return consistent_detection((obj.x, obj.y), plane_touch_z=plane, pose=pose)


class CenteringCompensationVision(FakeCompensationVision):
    """双拍可用 fake：补归中接缝（effective_model/slot_floor/find_block_detailed），
    选中候选与复检最近点挂生产同构像素 dict；复检粗拍叠加一次性远场误差。"""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.measure_calls = 0

    def effective_model(self):
        return synthetic_model()

    def slot_floor_touch_z(self):
        return _CENTERING_SLOT_FLOOR

    def slot_block_top_touch_z(self):
        """落槽块顶已知平面（2026-09-25 红块事故）：槽底 + 块高 30mm（testkit 口径）。"""
        return _CENTERING_SLOT_FLOOR + 0.03

    async def find_tray_detailed(self, color, capture_pose, *, waypoint, hint_xy=None, exclude_near=None):
        result = await super().find_tray_detailed(color, capture_pose, waypoint=waypoint, exclude_near=exclude_near)
        selected = result.selected
        candidates = [
            SimpleNamespace(
                excluded=candidate.excluded,
                selected=candidate.obj is selected,
                obj=candidate.obj,
                pixel=_pixel_at(candidate.obj, capture_pose) if candidate.obj is selected else None,
            )
            for candidate in result.candidates
        ]
        return SimpleNamespace(selected=selected, candidates=candidates, selection_reason=result.selection_reason)

    async def find_block_detailed(self, color, capture_pose, *, waypoint, hint_xy=None, exclude_near=None):
        block = await super().find_block(color, capture_pose, waypoint=waypoint)
        if block is None:
            return SimpleNamespace(selected=None, candidates=[], selection_reason="not_found")
        return SimpleNamespace(
            selected=block,
            candidates=[
                SimpleNamespace(excluded=False, selected=True, obj=block, pixel=_pixel_at(block, capture_pose))
            ],
            selection_reason="first_available",
        )

    async def measure_placement(self, block_color, capture_pose, *, waypoint, expected_xy):
        self.measure_calls += 1
        measurement = await super().measure_placement(
            block_color, capture_pose, waypoint=waypoint, expected_xy=expected_xy
        )
        if measurement.measured is None:
            return measurement
        measured = measurement.measured
        if self.measure_calls % 2 == 1:  # 奇数拍 = 粗拍：一次性远场误差
            measured = SimpleNamespace(x=measured.x + _COARSE_RECHECK_ERROR_M, y=measured.y, angle=measured.angle)
        return PlacementMeasurement(
            measured=measured,
            distance_m=measurement.distance_m,
            image_path=measurement.image_path,
            failure=measurement.failure,
            pixel=_pixel_at(measured, capture_pose, block_top=True),
        )


class TestCenteredMeasurementIntegration:
    """学习会话开双拍：三处测量（找槽/找块/复检）各双拍，残差口径不变（取精拍帧）。"""

    @pytest.mark.asyncio
    async def test_learn_session_double_shot_keeps_residual_definition(self, tmp_path, config):
        """归中开启：每块 3 次归中微移；样本残差 = 精拍实测 − 指令目标（粗拍误差不泄漏）。"""
        motion = CenteringCompensationMotion()
        # 台面/块高存档齐备（找块双拍平面口径 = 台面 + 块高）
        vision = CenteringCompensationVision(table_touch_z=0.041, block_height=0.03)
        robot = FakeCompensationRobot()
        centering_logs: list[tuple[str, str]] = []
        harness = _make_service(
            tmp_path,
            config,
            vision=vision,
            motion=motion,
            robot=robot,
            measurement=CenteredMeasurement(
                robot=robot,
                vision=vision,
                config=config,
                log=lambda action, message: centering_logs.append((action, message)),
            ),
        )

        view = await harness.service.start(**_start_kwargs(rounds=1))

        assert view["stage"] == CompensationStage.COMPLETE.value
        samples = [s for s in harness.service.session.samples if s.status == "ok"]
        assert len(samples) == 2
        # 每块三处测量各双拍：找槽 + 找块 + 复检 = 3 次归中微移 × 2 块
        assert motion.centering_moves == 6
        # 复检双拍证据：每块 measure 调用 2 次（粗拍带误差、精拍真值）
        assert vision.measure_calls == 4
        # 残差口径不变：dx = 精拍实测 − 指令目标（块 1 零经验 → dx = 物理偏置 2mm；
        # 若粗拍 +3mm 误差泄漏进残差，这里会是 5mm）
        first = samples[0]
        assert first.deviation.dx_mm == pytest.approx(BIAS[0] * 1000.0, abs=1e-6)
        # 归中证据链日志：粗拍位置 → 归中移位量 → 精拍位置（每块三处 ≥6 条）
        assert sum(1 for action, _message in centering_logs if action == "task_optical_centering") >= 6
