# SPDX-License-Identifier: Apache-2.0
"""相机模型标定域：扫点会话、可达性判定、网格形状与拍照/杯尖偏心原语。"""

from embodied_agent.calibration.homography.capture_utils import (
    CaptureError,
    capture_for_session,
    capture_task_card,
    detect_frame,
)
from embodied_agent.calibration.homography.cup_eccentricity import (
    CupEccentricityError,
    solve_cup_eccentricity,
)
from embodied_agent.calibration.homography.errors import HomographySessionError
from embodied_agent.calibration.homography.grid_shapes import (
    DEFAULT_SHAPE,
    GRID_SHAPES,
    GridShape,
    resolve_shape,
    shapes_info,
)
from embodied_agent.calibration.homography.reachability import (
    SweepViolation,
    describe_gate_failure,
    describe_save_warning,
    find_unreachable,
    max_grid_step_mm,
    parse_tier_raises,
    tier_step_m,
    worst_violation,
)
from embodied_agent.calibration.homography.sweep import (
    HOMOGRAPHY_SEQUENCE,
    CameraCalibrationSession,
    HomographySweepService,
    SweepRecord,
)

__all__ = [
    "CameraCalibrationSession",
    "CaptureError",
    "CupEccentricityError",
    "DEFAULT_SHAPE",
    "GRID_SHAPES",
    "GridShape",
    "HOMOGRAPHY_SEQUENCE",
    "HomographySessionError",
    "HomographySweepService",
    "SweepRecord",
    "SweepViolation",
    "capture_for_session",
    "capture_task_card",
    "describe_gate_failure",
    "describe_save_warning",
    "detect_frame",
    "find_unreachable",
    "max_grid_step_mm",
    "parse_tier_raises",
    "resolve_shape",
    "shapes_info",
    "solve_cup_eccentricity",
    "tier_step_m",
    "worst_violation",
]
