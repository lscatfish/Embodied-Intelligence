# SPDX-License-Identifier: Apache-2.0
"""放置校正域：六自由度刚体校正数学与样本存档、ΔT_mean 迁移、键盘点动会话。"""

from embodied_agent.calibration.placement.correction import (
    DEFAULT_CALIBRATION_ROOT,
    PlacementCorrectionStore,
    PlacementSample,
    mean_correction,
    relative_correction,
    resolve_calibration_fingerprints,
)
from embodied_agent.calibration.placement.migration import (
    PlacementMigrationPlan,
    PlacementMigrationService,
    plan_placement_migration,
    run_placement_migration,
    split_swing_twist,
)
from embodied_agent.calibration.placement.session import (
    PLACEMENT_SEQUENCE,
    PlacementCorrectionError,
    PlacementCorrectionService,
    PlacementSession,
    build_session_view,
    build_status_view,
)

__all__ = [
    "DEFAULT_CALIBRATION_ROOT",
    "PLACEMENT_SEQUENCE",
    "PlacementCorrectionError",
    "PlacementCorrectionService",
    "PlacementCorrectionStore",
    "PlacementMigrationPlan",
    "PlacementMigrationService",
    "PlacementSample",
    "PlacementSession",
    "build_session_view",
    "build_status_view",
    "mean_correction",
    "plan_placement_migration",
    "relative_correction",
    "resolve_calibration_fingerprints",
    "run_placement_migration",
    "split_swing_twist",
]
