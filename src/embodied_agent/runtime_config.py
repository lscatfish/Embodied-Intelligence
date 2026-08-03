"""统一现场配置根的初始化、一次性迁移与完整性校验。"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from embodied_agent.motion.configuration import (
    LegacyMotionProfiles,
    MotionConfigurationError,
    MotionConfigurationRepository,
)
from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS

RUNTIME_CONFIG_SCHEMA_VERSION = 1


class RuntimeConfigError(ValueError):
    """现场配置包不完整、版本不支持或迁移校验失败。"""


@dataclass(frozen=True)
class RuntimeConfigPaths:
    root: Path
    manifest: Path
    waypoints: Path
    motion_assignments: Path
    calibration: Path
    colors: Path
    homography: Path
    placement_correction: Path

    @classmethod
    def from_root(cls, root: Path | str) -> RuntimeConfigPaths:
        root_path = Path(root)
        calibration = root_path / "calibration"
        return cls(
            root=root_path,
            manifest=root_path / "manifest.json",
            waypoints=root_path / "waypoints.json",
            motion_assignments=root_path / "motion" / "assignments.json",
            calibration=calibration,
            colors=calibration / "colors",
            homography=calibration / "homography",
            placement_correction=calibration / "placement_correction",
        )


def prepare_runtime_config(
    *,
    root: Path | str = "runtime_config",
    legacy_waypoints: Path | str = "data/waypoints.json",
    legacy_calibration: Path | str = "calibration_data",
    legacy_motion: LegacyMotionProfiles,
) -> RuntimeConfigPaths:
    """返回唯一现场配置包；仅在新根完全不存在时复制旧数据并生成。"""
    paths = RuntimeConfigPaths.from_root(root)
    if paths.root.exists():
        _validate_runtime_config(paths)
        return paths

    paths.root.parent.mkdir(parents=True, exist_ok=True)
    temporary_root = paths.root.with_name(f".{paths.root.name}.{uuid4().hex}.tmp")
    temporary = RuntimeConfigPaths.from_root(temporary_root)
    try:
        temporary.root.mkdir()
        temporary.manifest.write_text(
            json.dumps({"schema_version": RUNTIME_CONFIG_SCHEMA_VERSION}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        _copy_waypoints(Path(legacy_waypoints), temporary.waypoints)
        _copy_calibration(Path(legacy_calibration), temporary.calibration)
        for directory in (temporary.colors, temporary.homography, temporary.placement_correction):
            directory.mkdir(parents=True, exist_ok=True)
        MotionConfigurationRepository.create(temporary.motion_assignments, legacy=legacy_motion)
        _validate_runtime_config(temporary)
        temporary.root.replace(paths.root)
    except Exception:
        if temporary.root.exists():
            shutil.rmtree(temporary.root)
        raise
    _validate_runtime_config(paths)
    return paths


def _copy_waypoints(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if source.exists():
        if not source.is_file():
            raise RuntimeConfigError(f"旧点位路径不是文件: {source}")
        shutil.copyfile(source, destination)
        if source.read_bytes() != destination.read_bytes():
            raise RuntimeConfigError(f"点位迁移读回校验失败: {source}")
        return
    destination.write_text(json.dumps(DEFAULT_WAYPOINTS, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _copy_calibration(source: Path, destination: Path) -> None:
    if not source.exists():
        destination.mkdir(parents=True)
        return
    if not source.is_dir():
        raise RuntimeConfigError(f"旧标定路径不是目录: {source}")
    shutil.copytree(source, destination)
    if _tree_fingerprints(source) != _tree_fingerprints(destination):
        raise RuntimeConfigError(f"标定迁移读回校验失败: {source}")


def _tree_fingerprints(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _validate_runtime_config(paths: RuntimeConfigPaths) -> None:
    required_files = (paths.manifest, paths.waypoints, paths.motion_assignments)
    required_dirs = (paths.colors, paths.homography, paths.placement_correction)
    if not paths.root.is_dir() or any(not path.is_file() for path in required_files) or any(
        not path.is_dir() for path in required_dirs
    ):
        raise RuntimeConfigError(f"现场配置根不完整: {paths.root}")
    try:
        manifest = json.loads(paths.manifest.read_text(encoding="utf-8"))
        waypoints = json.loads(paths.waypoints.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeConfigError(f"现场配置 JSON 无效: {paths.root}") from exc
    if manifest.get("schema_version") != RUNTIME_CONFIG_SCHEMA_VERSION:
        raise RuntimeConfigError(f"不支持的现场配置 schema_version: {manifest.get('schema_version')}")
    if not isinstance(waypoints, dict):
        raise RuntimeConfigError(f"点位配置格式无效: {paths.waypoints}")
    try:
        MotionConfigurationRepository(paths.motion_assignments).load()
    except MotionConfigurationError as exc:
        raise RuntimeConfigError(str(exc)) from exc


__all__ = ["RuntimeConfigError", "RuntimeConfigPaths", "prepare_runtime_config"]
