"""统一现场配置根的初始化、一次性迁移与完整性校验。"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

from embodied_agent.agent.tasks.observation_stations import (
    AREA_MAIN_STATIONS,
    LEGACY_SAMPLE_WAYPOINTS,
    OBSERVATION_STATIONS_SCHEMA_VERSION,
    ObservationStationStore,
)
from embodied_agent.calibration.homography_catalog import HomographyCatalog
from embodied_agent.calibration.placement import PlacementCorrectionStore
from embodied_agent.motion.configuration import (
    LegacyMotionProfiles,
    MotionConfigurationError,
    MotionConfigurationRepository,
)
from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS
from embodied_agent.vision.opencv.color_profile import ColorSample

RUNTIME_CONFIG_SCHEMA_VERSION = 1


class RuntimeConfigError(ValueError):
    """现场配置包不完整、版本不支持或迁移校验失败。"""


@dataclass(frozen=True)
class RuntimeConfigPaths:
    root: Path
    manifest: Path
    waypoints: Path
    observation_stations: Path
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
            observation_stations=root_path / "observation_stations.json",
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
        _migrate_observation_stations(paths)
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
        # 旧点位文件可能残留 4 个遗留斜采样键，与旧根迁移同口径剥离（issue #550）
        _strip_legacy_waypoints_file(temporary.waypoints)
        _copy_calibration(Path(legacy_calibration), temporary.calibration)
        for directory in (temporary.colors, temporary.homography, temporary.placement_correction):
            directory.mkdir(parents=True, exist_ok=True)
        MotionConfigurationRepository.create(temporary.motion_assignments, legacy=legacy_motion)
        ObservationStationStore.create(temporary.observation_stations)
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


def _migrate_observation_stations(paths: RuntimeConfigPaths) -> None:
    """已存在根的一次性迁移（issue #550）：补建观测站位配置 + 剥离 4 个遗留斜采样位。

    stations 文件缺失 → 创建默认配置（两区主观察位、零子观察点）并经
    ``_strip_legacy_waypoints_file`` 从 waypoints.json 剥离 4 个遗留键（存在才剥，
    一刀切含已示教坐标）后写回；stations 文件已存在 → 不动（此后这 4 个名字若再
    出现即用户自建点位，不碰）。剥离实现与新根拷贝路径共用同一函数（见
    ``_strip_legacy_waypoints_file``），保证两条初始化路径迁移口径一致。
    """
    if paths.observation_stations.exists():
        return
    ObservationStationStore.create(paths.observation_stations)
    _strip_legacy_waypoints_file(paths.waypoints)


def _strip_legacy_waypoints_file(path: Path) -> None:
    """从点位文件剥离 4 个遗留斜采样键并写回（存在才剥，含已示教坐标一刀切）。

    新根拷贝（prepare_runtime_config 新根分支）与旧根迁移（_migrate_observation_stations）
    共用同一剥离实现，禁止复制第二份。文件无法解析或非 dict 时静默跳过，交由后续
    _validate_runtime_config 以 RuntimeConfigError 统一报格式问题（保持既有错误语义）。
    """
    try:
        waypoints = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    if not isinstance(waypoints, dict):
        return
    if not any(name in waypoints for name in LEGACY_SAMPLE_WAYPOINTS):
        return
    for name in LEGACY_SAMPLE_WAYPOINTS:
        waypoints.pop(name, None)
    path.write_text(json.dumps(waypoints, ensure_ascii=False, indent=2), encoding="utf-8")


def _validate_runtime_config(paths: RuntimeConfigPaths) -> None:
    required_files = (paths.manifest, paths.waypoints, paths.observation_stations, paths.motion_assignments)
    required_dirs = (paths.colors, paths.homography, paths.placement_correction)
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
    _validate_homography(paths.homography)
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


def _validate_homography(root: Path) -> None:
    catalog = HomographyCatalog(root)
    loaded = {
        (Path(layer.ref.scope.waypoint) / (layer.ref.scope.purpose or "") / f"{layer.ref.name}.json").as_posix()
        for waypoint in catalog.inventory().waypoints
        for scope in waypoint.scopes
        for layer in scope.layers
    }
    actual = {path.relative_to(root).as_posix() for path in root.rglob("*.json") if path.name != "_meta.json"}
    if actual != loaded:
        invalid = sorted(actual - loaded)
        raise RuntimeConfigError(f"Homography 标定层格式或指纹无效: {invalid}")

    for path in root.rglob("_meta.json"):
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeConfigError(f"Homography 默认层目录无效: {path}") from exc
        if not isinstance(meta, dict):
            raise RuntimeConfigError(f"Homography 默认层目录无效: {path}")
        if len(path.relative_to(root).parts) != 2:
            raise RuntimeConfigError(f"Homography 默认层目录位置无效: {path}")
        waypoint = path.parent.relative_to(root).as_posix()
        default = meta.get("default_layer")
        if default is not None and f"{waypoint}/{default}.json" not in loaded:
            raise RuntimeConfigError(f"Homography 默认层引用无效: {path}")
        purpose_defaults = meta.get("purpose_defaults", {})
        if not isinstance(purpose_defaults, dict) or any(
            f"{waypoint}/{purpose}/{layer}.json" not in loaded for purpose, layer in purpose_defaults.items()
        ):
            raise RuntimeConfigError(f"Homography 用途默认层引用无效: {path}")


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
