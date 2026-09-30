# SPDX-License-Identifier: Apache-2.0
"""统一现场配置根的初始化与完整性校验。

现场配置项 = 可插拔条目（规范 §4 注册表 + 组合根，#813）：每个 owner 模块导出自己的
配置项描述符（``RuntimeConfigItem``），组合根（``cli.runtime_config_items()``）装配
条目表，本模块只认契约不认领域——不再 import 任何领域模块，配置项的具体知识
（创建默认 / 校验语义）全部归属 owner 模块。manifest 项为本模块自持。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal
from uuid import uuid4

RUNTIME_CONFIG_SCHEMA_VERSION = 1

_LOGGER = logging.getLogger(__name__)


class RuntimeConfigError(ValueError):
    """现场配置包损坏、版本不支持或校验失败。"""


@dataclass(frozen=True)
class RuntimeConfigItem:
    """现场配置项描述符：owner 模块导出、组合根装配，调度核心只认契约不认领域（#813）。

    - ``key``：相对配置根的路径（清单/告警文案用）
    - ``kind``：``file`` / ``dir``
    - ``create_default``：缺失时补建默认；``None`` = 只校验不补建（缺失=合法，
      如相机模型未标定）
    - ``validate``：损坏抛 ``RuntimeConfigError``；``create_default is None`` 时
      仅在校验已存在的文件
    """

    key: str
    kind: Literal["file", "dir"]
    create_default: Callable[[Path], None] | None
    validate: Callable[[Path], None]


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
    root: Path | str | None = None,
    items: tuple[RuntimeConfigItem, ...],
) -> RuntimeConfigPaths:
    """返回唯一现场配置包；缺失项自动补默认并警告，损坏项校验失败抛错（#629）。

    ``items`` 由组合根（``cli.runtime_config_items()``）装配的领域配置项描述符表，
    本函数并入自持的 manifest 项后统一补建与校验——只认契约不认领域（规范 §4，
    #813）。临时目录整包生成 + 失败清理语义不变。

    ``root`` 缺省（None）时取 ``EMBODIED_RUNTIME_CONFIG`` 环境变量（仿真联调/
    验证驱动切换口径的官方入口，make_sim_runtime 文档自始宣称），无变量则
    根目录 ``runtime_config``——显式传 root 的既有调用（测试夹具）行为不变。
    """
    if root is None:
        root = os.environ.get("EMBODIED_RUNTIME_CONFIG", "runtime_config")
    all_items = (_MANIFEST_ITEM, *items)
    paths = RuntimeConfigPaths.from_root(root)
    if paths.root.is_dir():
        restored = _restore_missing_defaults(paths, all_items)
        if restored:
            _LOGGER.warning(
                "现场配置缺失项已补默认内容: %s；缺失项原数据已不存在，若其中含示教点位/标定数据请重新执行",
                ", ".join(restored),
            )
        _validate_runtime_config(paths, all_items)
        return paths
    if paths.root.exists():
        raise RuntimeConfigError(f"现场配置根不是目录: {paths.root}")

    paths.root.parent.mkdir(parents=True, exist_ok=True)
    temporary_root = paths.root.with_name(f".{paths.root.name}.{uuid4().hex}.tmp")
    temporary = RuntimeConfigPaths.from_root(temporary_root)
    try:
        temporary.root.mkdir()
        _restore_missing_defaults(temporary, all_items)
        _validate_runtime_config(temporary, all_items)
        temporary.root.replace(paths.root)
    except Exception:
        if temporary.root.exists():
            shutil.rmtree(temporary_root)
        raise
    _validate_runtime_config(paths, all_items)
    return paths


def _restore_missing_defaults(paths: RuntimeConfigPaths, items: tuple[RuntimeConfigItem, ...]) -> list[str]:
    """逐项补齐缺失的现场配置项，已有数据不动；返回补建项相对根的路径清单。

    全新根（整包生成走临时目录）与本根已存在两个场景共用：前者全部命中，后者缺哪补哪。
    ``create_default is None`` 的项（如未标定相机模型）不补建。
    """
    restored: list[str] = []
    for item in items:
        if item.create_default is None:
            continue
        path = paths.root / item.key
        if path.exists():
            continue
        item.create_default(path)
        restored.append(path.relative_to(paths.root).as_posix())
    return restored


def _validate_runtime_config(paths: RuntimeConfigPaths, items: tuple[RuntimeConfigItem, ...]) -> None:
    missing = [
        item.key
        for item in items
        if item.create_default is not None
        and (not (paths.root / item.key).is_dir() if item.kind == "dir" else not (paths.root / item.key).is_file())
    ]
    if not paths.root.is_dir() or missing:
        raise RuntimeConfigError(f"现场配置根不完整: {paths.root}")
    for item in items:
        path = paths.root / item.key
        if item.create_default is None and not path.exists():
            continue  # 可缺失项（未标定相机模型）：只校验已存在的文件
        item.validate(path)


def _write_default_manifest(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"schema_version": RUNTIME_CONFIG_SCHEMA_VERSION}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _validate_manifest(path: Path) -> None:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeConfigError(f"现场配置 JSON 无效: {path.parent}") from exc
    if not isinstance(manifest, dict):
        raise RuntimeConfigError(f"现场配置格式无效: {path}")
    if manifest.get("schema_version") != RUNTIME_CONFIG_SCHEMA_VERSION:
        raise RuntimeConfigError(f"不支持的现场配置 schema_version: {manifest.get('schema_version')}")


# manifest 项自持（本模块的配置项），不随领域 items 归还；键即相对根路径
_MANIFEST_ITEM = RuntimeConfigItem(
    key="manifest.json",
    kind="file",
    create_default=_write_default_manifest,
    validate=_validate_manifest,
)


__all__ = ["RuntimeConfigError", "RuntimeConfigItem", "RuntimeConfigPaths", "prepare_runtime_config"]
