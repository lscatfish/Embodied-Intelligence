"""统一现场配置根的初始化与完整性校验。"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from embodied_agent.agent.tasks.observation_stations import (
    AREA_MAIN_STATIONS,
    OBSERVATION_STATIONS_SCHEMA_VERSION,
    ObservationStationStore,
)
from embodied_agent.calibration.camera_model_store import CameraModelStore
from embodied_agent.calibration.placement import PlacementCorrectionStore
from embodied_agent.motion.configuration import (
    MotionConfigurationError,
    MotionConfigurationRepository,
)
from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS
from embodied_agent.vision.opencv.color_profile import ColorSample

RUNTIME_CONFIG_SCHEMA_VERSION = 1

_LOGGER = logging.getLogger(__name__)


class RuntimeConfigError(ValueError):
    """现场配置包损坏、版本不支持或校验失败。"""


@dataclass(frozen=True)
class RuntimeConfigPaths:
    root: Path
    manifest: Path
    waypoints: Path
    observation_stations: Path
    motion_assignments: Path
    calibration: Path
    colors: Path
    camera_model: Path
    placement_correction: Path

    @classmethod
    def from_root(cls, root: Path | str) -> RuntimeConfigPaths:
        root_path = Path(root)
        calibration = root_path / "calibration"
        return cls(
            root=root_path,
            manifest=root_path / "manifest.json",
            waypoints=root_path / "waypoints.json",
            observation_stations=root_path / "observation_stations.json",
            motion_assignments=root_path / "motion" / "assignments.json",
            calibration=calibration,
            colors=calibration / "colors",
            camera_model=calibration / "camera_model.json",
            placement_correction=calibration / "placement_correction",
        )


def prepare_runtime_config(
    *,
    root: Path | str = "runtime_config",
) -> RuntimeConfigPaths:
    """返回唯一现场配置包；缺失项自动补默认并警告，损坏项校验失败抛错（#629）。"""
    paths = RuntimeConfigPaths.from_root(root)
    if paths.root.is_dir():
        restored = _restore_missing_defaults(paths)
        if restored:
            _LOGGER.warning(
                "现场配置缺失项已补默认内容: %s；缺失项原数据已不存在，若其中含示教点位/标定数据请重新执行",
                ", ".join(restored),
            )
        _validate_runtime_config(paths)
        return paths
    if paths.root.exists():
        raise RuntimeConfigError(f"现场配置根不是目录: {paths.root}")

    paths.root.parent.mkdir(parents=True, exist_ok=True)
    temporary_root = paths.root.with_name(f".{paths.root.name}.{uuid4().hex}.tmp")
    temporary = RuntimeConfigPaths.from_root(temporary_root)
    try:
        temporary.root.mkdir()
        _restore_missing_defaults(temporary)
        _validate_runtime_config(temporary)
        temporary.root.replace(paths.root)
    except Exception:
        if temporary.root.exists():
            shutil.rmtree(temporary_root)
        raise
    _validate_runtime_config(paths)
    return paths


def _restore_missing_defaults(paths: RuntimeConfigPaths) -> list[str]:
    """逐项补齐缺失的现场配置项，已有数据不动；返回补建项相对根的路径清单。

    全新根（整包生成走临时目录）与本根已存在两个场景共用：前者全部命中，后者缺哪补哪。
    """
    restored: list[str] = []
    for directory in (paths.colors, paths.placement_correction):
        if not directory.exists():
            directory.mkdir(parents=True)
            restored.append(directory.relative_to(paths.root).as_posix())
    entries: tuple[tuple[Path, Callable[[Path], object]], ...] = (
        (paths.manifest, _write_default_manifest),
        (paths.waypoints, _write_default_waypoints),
        (paths.observation_stations, ObservationStationStore.create),
        (paths.motion_assignments, MotionConfigurationRepository.create),
    )
    for path, writer in entries:
        if not path.exists():
            writer(path)
            restored.append(path.relative_to(paths.root).as_posix())
    return restored


def _write_default_manifest(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"schema_version": RUNTIME_CONFIG_SCHEMA_VERSION}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _write_default_waypoints(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(DEFAULT_WAYPOINTS, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _validate_runtime_config(paths: RuntimeConfigPaths) -> None:
    required_files = (paths.manifest, paths.waypoints, paths.observation_stations, paths.motion_assignments)
    required_dirs = (paths.colors, paths.placement_correction)
    if (
        not paths.root.is_dir()
        or any(not path.is_file() for path in required_files)
        or any(not path.is_dir() for path in required_dirs)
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
    _validate_observation_stations(paths.observation_stations)
    try:
        MotionConfigurationRepository(paths.motion_assignments).load()
    except MotionConfigurationError as exc:
        raise RuntimeConfigError(str(exc)) from exc
    _validate_colors(paths.colors)
    _validate_camera_model(paths.camera_model)
    _validate_placement(paths.calibration)


def _validate_observation_stations(path: Path) -> None:
    """校验观测站位配置结构：JSON dict、schema_version==1、areas 恰含 source/target、
    main 等于固定主观察位名、sub_stations 为 str 列表、无重复、不等于任何 main、
    不得为内设点位。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeConfigError(f"观测站位配置 JSON 无效: {path}") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != OBSERVATION_STATIONS_SCHEMA_VERSION
        or not isinstance(data.get("areas"), dict)
    ):
        raise RuntimeConfigError(f"观测站位配置格式无效: {path}")
    areas = data["areas"]
    if set(areas) != {"source", "target"}:
        raise RuntimeConfigError(f"观测站位配置区定义无效: {path}")
    for area in ("source", "target"):
        area_cfg = areas.get(area)
        main = AREA_MAIN_STATIONS[area]
        if not isinstance(area_cfg, dict) or area_cfg.get("main") != main.waypoint:
            raise RuntimeConfigError(f"观测站位配置 {area} 主观察位无效: {path}")
        subs = area_cfg.get("sub_stations")
        if not isinstance(subs, list) or any(not isinstance(name, str) for name in subs):
            raise RuntimeConfigError(f"观测站位配置 {area} 子观察点格式无效: {path}")
        if len(subs) != len(set(subs)):
            raise RuntimeConfigError(f"观测站位配置 {area} 子观察点重复: {path}")
        if any(name == main.waypoint for name in subs):
            raise RuntimeConfigError(f"观测站位配置 {area} 子观察点不得等于主观察位: {path}")
        if any(name in DEFAULT_WAYPOINTS for name in subs):
            raise RuntimeConfigError(f"观测站位配置 {area} 子观察点不得为内设点位: {path}")


def _validate_colors(root: Path) -> None:
    for path in root.rglob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if path.parent != root or not isinstance(data, dict) or data.get("waypoint") != path.stem:
                raise ValueError
            colors = data["colors"]
            if not isinstance(colors, dict):
                raise ValueError
            for color, entry in colors.items():
                if not isinstance(color, str) or not isinstance(entry, dict) or not isinstance(entry["samples"], list):
                    raise ValueError
                for sample in entry["samples"]:
                    ColorSample.from_dict(sample)
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise RuntimeConfigError(f"颜色档案格式无效: {path}") from exc


def _validate_camera_model(path: Path) -> None:
    """全局相机模型文件（#590）：不存在 = 未标定（合法），存在则必须可通过指纹校验。"""
    if not path.exists():
        return
    if CameraModelStore(path).load() is None:
        raise RuntimeConfigError(f"全局相机模型文件无效（指纹不符或格式损坏）: {path}")


def _validate_placement(calibration_root: Path) -> None:
    store = PlacementCorrectionStore(calibration_root)
    try:
        settings = store.load_settings()
        margin = settings["approach_margin_mm"]
        if margin < 0.5 or margin > 10.0 or margin * 2 % 1 > 1e-9:
            raise ValueError("微调起始余量越界")
        store.load_session_marker()
        samples = store.load_samples()
        for sample in samples:
            if str(UUID(sample.id)) != sample.id:
                raise ValueError("样本 ID 不是规范 UUID")
        actual_sample_ids = {path.stem for path in store.samples_dir.glob("*.json")}
        if actual_sample_ids != {sample.id for sample in samples}:
            raise ValueError("样本 ID 与文件名不一致")
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        raise RuntimeConfigError(f"放置校正数据格式无效: {store.root}") from exc

    root = store.root.resolve()
    for sample in samples:
        for kind in ("block", "tray"):
            binding = sample.evidence.get(kind)
            if not isinstance(binding, dict):
                raise RuntimeConfigError(f"放置校正证据绑定缺失: {sample.id}/{kind}")
            relative = Path(str(binding.get("path", "")))
            expected_hash = binding.get("sha256")
            if relative.is_absolute() or ".." in relative.parts or not isinstance(expected_hash, str):
                raise RuntimeConfigError(f"放置校正证据绑定无效: {sample.id}/{kind}")
            target = (store.root / relative).resolve()
            try:
                target.relative_to(root)
            except ValueError as exc:
                raise RuntimeConfigError(f"放置校正证据路径越界: {sample.id}/{kind}") from exc
            if not target.is_file() or hashlib.sha256(target.read_bytes()).hexdigest() != expected_hash:
                raise RuntimeConfigError(f"放置校正证据文件或哈希无效: {sample.id}/{kind}")


__all__ = ["RuntimeConfigError", "RuntimeConfigPaths", "prepare_runtime_config"]
