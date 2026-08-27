# SPDX-License-Identifier: Apache-2.0
"""吸盘垂直度标定域：带载倾斜 ΔR 解算数学、持久化与标定会话。"""

from embodied_agent.calibration.verticality.math import (
    VERTICALITY_SCHEMA_VERSION,
    VerticalityStore,
    measure_tilt_correction,
)
from embodied_agent.calibration.verticality.session import (
    VERTICALITY_SEQUENCE,
    VerticalityCalibrationError,
    VerticalityCalibrationService,
    VerticalitySession,
)

__all__ = [
    "VERTICALITY_SCHEMA_VERSION",
    "VERTICALITY_SEQUENCE",
    "VerticalityCalibrationError",
    "VerticalityCalibrationService",
    "VerticalitySession",
    "VerticalityStore",
    "measure_tilt_correction",
]
