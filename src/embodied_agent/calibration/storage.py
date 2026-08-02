"""运行时标定数据的单一顶级存储边界与一次性升级。"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from uuid import uuid4


def _validate_color_profile(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data["waypoint"], str) or not isinstance(data["colors"], dict):
            raise TypeError
        for profile in data["colors"].values():
            samples = profile["samples"]
            if not isinstance(samples, list):
                raise TypeError
            for sample in samples:
                if not isinstance(sample["area"], (int, float)) or not isinstance(sample["ranges"], list):
                    raise TypeError
                for color_range in sample["ranges"]:
                    for channel in ("H", "S", "V"):
                        bounds = color_range[channel]
                        if not isinstance(bounds, list) or len(bounds) != 2 or not all(isinstance(value, int) for value in bounds):
                            raise TypeError
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"颜色档案格式无效: {path}") from exc
    return data


def _checked_child(root: Path, *parts: str) -> Path:
    root = root.resolve()
    target = root.joinpath(*parts).resolve()
    if target == root or root not in target.parents:
        raise ValueError(f"标定迁移目标越界: {target}")
    return target


def migrate_calibration_storage(*, workspace_root: Path | str = ".") -> dict[str, int]:
    """迁移颜色档案并删除已确认废弃的旧校正数据。

    先完整校验所有颜色文件，逐文件原子复制并读回核验；只有全部成功后才删除旧颜色目录。
    旧 Homography、四自由度样本与生效偏移不迁移。其他 ``data/`` 内容永不触碰。
    """
    root = Path(workspace_root).resolve()
    old_colors = _checked_child(root, "data", "calibration", "colors")
    new_colors = _checked_child(root, "calibration_data", "colors")
    source_files: list[Path] = []
    if old_colors.is_dir():
        for entry in sorted(old_colors.iterdir()):
            if not entry.is_file() or not (entry.name.endswith(".json") or entry.name.endswith(".json.bak")):
                raise ValueError(f"旧颜色目录含未知条目，拒绝删除: {entry}")
            source_files.append(entry)
    validated = [(source, _validate_color_profile(source)) for source in source_files]

    migrated = 0
    for source, data in validated:
        destination = new_colors / source.name
        if destination.exists():
            if _validate_color_profile(destination) != data:
                raise FileExistsError(f"新旧颜色档案内容冲突，拒绝覆盖: {destination}")
            continue
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.{uuid4().hex}.tmp")
        try:
            shutil.copyfile(source, temporary)
            if _validate_color_profile(temporary) != data:
                raise OSError(f"颜色档案迁移读回校验失败: {source}")
            temporary.replace(destination)
            migrated += 1
        finally:
            temporary.unlink(missing_ok=True)

    if old_colors.exists():
        shutil.rmtree(old_colors)

    obsolete_removed = 0
    obsolete_targets = (
        _checked_child(root, "data", "calibration", "homography"),
        _checked_child(root, "data", "calibration", "samples.json"),
        _checked_child(root, "data", "calibration", "offset.json"),
    )
    for target in obsolete_targets:
        if target.is_dir():
            shutil.rmtree(target)
            obsolete_removed += 1
        elif target.is_file():
            target.unlink()
            obsolete_removed += 1
    return {"colors_migrated": migrated, "obsolete_removed": obsolete_removed}


__all__ = ["migrate_calibration_storage"]
