# SPDX-License-Identifier: Apache-2.0
"""放置域公共件：相对校正数学、标定指纹解析、放置高度偏移存取。

手动六自由度校正会话/样本/ΔT_mean 迁移已整套退役（issue #594，ADR 0013 收官）。
"""

from embodied_agent.calibration.placement.correction import (
    DEFAULT_CALIBRATION_ROOT,
    PlaceHeightOffsetStore,
    relative_correction,
    resolve_calibration_fingerprints,
)

__all__ = [
    "DEFAULT_CALIBRATION_ROOT",
    "PlaceHeightOffsetStore",
    "relative_correction",
    "resolve_calibration_fingerprints",
]
