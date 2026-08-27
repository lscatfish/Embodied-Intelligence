# SPDX-License-Identifier: Apache-2.0
"""放置补偿域：估计器数学、可插拔算法缝、经验管家、存档与六块双模式会话。"""

from embodied_agent.calibration.compensation.core import (
    CompensationDeviation,
    EmaIntegrator,
    GatedIngestionPolicy,
    IngestionVerdict,
    PassthroughPolicy,
    SharedYawEstimator,
    ToolPushEstimator,
    frame_yaw_error_deg,
    grip_angle_regression,
    transport_rotation_deg,
)
from embodied_agent.calibration.compensation.estimator import (
    CompensationEstimator,
    IngestionReceipt,
    estimator_class,
    estimator_from_payload,
    register_estimator,
)
from embodied_agent.calibration.compensation.experience import CompensationExperience
from embodied_agent.calibration.compensation.models import CompensationSample
from embodied_agent.calibration.compensation.report import build_session_view, render_session_report
from embodied_agent.calibration.compensation.sequence import COMPENSATION_SEQUENCE
from embodied_agent.calibration.compensation.session import (
    CompensationSession,
    CompensationSessionError,
    CompensationStage,
    PlaceBlockDeps,
    PlaceBlockFlow,
    PlacementCompensationService,
    PlacementCompensationSnapshot,
    observe_board_in_session,
)
from embodied_agent.calibration.compensation.store import (
    COMPENSATION_SCHEMA_VERSION,
    ExperienceState,
    PlacementCompensationStore,
)

__all__ = [
    "COMPENSATION_SCHEMA_VERSION",
    "COMPENSATION_SEQUENCE",
    "CompensationDeviation",
    "CompensationEstimator",
    "CompensationExperience",
    "CompensationSample",
    "CompensationSession",
    "CompensationSessionError",
    "CompensationStage",
    "EmaIntegrator",
    "ExperienceState",
    "GatedIngestionPolicy",
    "IngestionReceipt",
    "IngestionVerdict",
    "PassthroughPolicy",
    "PlaceBlockDeps",
    "PlaceBlockFlow",
    "PlacementCompensationService",
    "PlacementCompensationSnapshot",
    "PlacementCompensationStore",
    "SharedYawEstimator",
    "ToolPushEstimator",
    "build_session_view",
    "estimator_class",
    "estimator_from_payload",
    "frame_yaw_error_deg",
    "grip_angle_regression",
    "observe_board_in_session",
    "register_estimator",
    "render_session_report",
    "transport_rotation_deg",
]
