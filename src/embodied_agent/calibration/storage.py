"""统一现场配置迁移的兼容入口。"""

from __future__ import annotations

from pathlib import Path

from embodied_agent.motion.configuration import LegacyMotionProfiles
from embodied_agent.runtime_config import prepare_runtime_config


def migrate_calibration_storage(*, workspace_root: Path | str = ".") -> dict[str, int]:
    """非破坏地把旧点位和标定数据复制到统一现场配置根。

    新代码应在组合根直接调用 ``prepare_runtime_config``。保留本入口只为兼容
    已有调用；它不会删除、回退读取或双写任何旧目录。
    """
    workspace = Path(workspace_root)
    runtime_root = workspace / "runtime_config"
    created = not runtime_root.exists()
    calibration_data = workspace / "calibration_data"
    older_calibration = workspace / "data" / "calibration"
    legacy_calibration = calibration_data if calibration_data.exists() else older_calibration
    prepare_runtime_config(
        root=runtime_root,
        legacy_waypoints=workspace / "data" / "waypoints.json",
        legacy_calibration=legacy_calibration,
        legacy_motion=LegacyMotionProfiles(
            hover="MEDIUM",
            descend="MEDIUM",
            ascend="MEDIUM",
            travel="MEDIUM",
            calibration="SLOW",
        ),
    )
    return {"runtime_config_created": int(created)}


__all__ = ["migrate_calibration_storage"]
