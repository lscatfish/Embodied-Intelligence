# SPDX-License-Identifier: Apache-2.0
"""人工高度档案持久化（issue #1340 H1）：按颜色填写的人工块高，单位 mm。

配置文件 ``runtime_config/assembly/manual_block_heights.json``（runtime_config
是运行时目录不入库，测试用 tmp_path），schema_version=1：

.. code-block:: json

    {
      "schema_version": 1,
      "revision": 1,
      "updated_at": "...",
      "heights_mm": {"RED": null, "ORANGE": null, ...}   # 九种规范英文色名
    }

``heights_mm`` 值 ``null``=用户尚未填写（不是默认高度），已填必须是有限正数
（拒绝 0/负数/NaN/Infinity/字符串数字）；键只接受九种规范英文色名（单一事实源
``robot_protocol.colors.ZH_TO_EN`` 派生），未知键拒绝。写盘走
``atomic_io.write_json_verified()``；保存时 revision 与磁盘不一致明确报错。
来源模式是运行态选择，**不写进本文件**（进程默认 MULTIVIEW）。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Mapping

from embodied_agent.agent.height.models import ManualHeightProfile, utc_now_iso
from embodied_agent.atomic_io import write_json_verified
from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem
from robot_protocol.colors import ZH_TO_EN

MANUAL_HEIGHTS_SCHEMA_VERSION = 1

# 九种规范英文色名：由 robot_protocol.colors 共享词汇表派生，顺序即模板九键顺序
BLOCK_HEIGHT_COLORS: tuple[str, ...] = tuple(ZH_TO_EN.values())

# 相对现场配置根的路径（MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM 的 key）
CONFIG_RELATIVE_PATH = "assembly/manual_block_heights.json"


class ManualHeightRevisionError(ValueError):
    """保存时 revision 与磁盘当前 revision 不一致（并发修改保护，明确报错）。"""


def _coerce_positive_mm(value: object, *, color: str) -> float:
    """「合法毫米值」谓词（唯一实现）：非 bool 数值且有限正数，否则抛 ValueError。

    保存路径直抛 ValueError，读取路径由调用方包装为 RuntimeConfigError——
    错误类型各归其位，判定规则只维护一处（issue #1359 评审收敛）。
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{color} 高度必须是有限正数（毫米），收到: {value!r}")
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise ValueError(f"{color} 高度必须是有限正数（毫米），收到: {value!r}")
    return number


def _validated_heights_mm(heights_mm: Mapping[str, float | None]) -> dict[str, float]:
    """校验待保存人工高度：只接受九种规范色名与有限正数；未填写（None）不产生条目。

    拒绝 0/负数/NaN/Infinity/字符串数字/bool/未知键。
    """
    if not isinstance(heights_mm, Mapping):
        raise ValueError("heights_mm 必须是映射")
    result: dict[str, float] = {}
    for color, value in heights_mm.items():
        if color not in BLOCK_HEIGHT_COLORS:
            raise ValueError(f"未知颜色键: {color!r}（只接受九种规范英文色名）")
        if value is None:
            continue  # 未填写
        result[color] = _coerce_positive_mm(value, color=color)
    return result


def _full_template(heights: Mapping[str, float]) -> dict[str, float | None]:
    """补全为九键全量模板：只填已填写颜色，未填写颜色落盘为 null。"""
    return {color: heights.get(color) for color in BLOCK_HEIGHT_COLORS}


def _payload_for(profile: ManualHeightProfile) -> dict:
    return {
        "schema_version": MANUAL_HEIGHTS_SCHEMA_VERSION,
        "revision": profile.revision,
        "updated_at": profile.updated_at,
        "heights_mm": _full_template(profile.heights_mm),
    }


def _create_default(path: Path) -> None:
    """创建全 null 模板（九键皆未填写，revision=1）；缺失时由配置框架补建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": MANUAL_HEIGHTS_SCHEMA_VERSION,
        "revision": 1,
        "updated_at": utc_now_iso(),
        "heights_mm": {color: None for color in BLOCK_HEIGHT_COLORS},
    }
    write_json_verified(path, payload, error_message=f"人工高度模板落盘校验失败: {path}")


def _parse_manual_profile(path: Path) -> ManualHeightProfile:
    """读取并校验配置；损坏抛 RuntimeConfigError（load 与 validate 共用，唯一实现）。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeConfigError(f"人工高度配置 JSON 无效: {path}") from exc
    revision = data.get("revision") if isinstance(data, dict) else None
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != MANUAL_HEIGHTS_SCHEMA_VERSION
        or not isinstance(revision, int)
        or isinstance(revision, bool)
        or not isinstance(data.get("updated_at"), str)
        or not isinstance(data.get("heights_mm"), dict)
    ):
        raise RuntimeConfigError(f"人工高度配置格式无效: {path}")
    heights: dict[str, float] = {}
    for color, value in data["heights_mm"].items():
        if color not in BLOCK_HEIGHT_COLORS:
            raise RuntimeConfigError(f"人工高度配置含未知颜色键: {color!r}")
        if value is None:
            continue  # 未填写
        try:
            heights[color] = _coerce_positive_mm(value, color=color)
        except ValueError as exc:
            raise RuntimeConfigError(str(exc)) from exc
    return ManualHeightProfile(revision=revision, heights_mm=heights, updated_at=data["updated_at"])


def _validate(path: Path) -> None:
    """配置项损坏校验：只校验已存在文件（缺失由 create_default 补建）。"""
    _parse_manual_profile(path)


MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM = RuntimeConfigItem(
    key=CONFIG_RELATIVE_PATH,
    kind="file",
    create_default=_create_default,
    validate=_validate,
)


class ManualHeightProfileStore:
    """人工高度档案读写的文件门面：原子写、revision 冲突保护、损坏明确报错。

    ``load()`` 返回不可变 ``ManualHeightProfile``（heights_mm 只读映射，只含
    已填写颜色）；``save()`` 校验值后以 ``expected_revision + 1`` 落盘并返回新
    快照。store 不持有来源模式——模式是运行态，由 BlockHeightService 拥有。
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def load(self) -> ManualHeightProfile:
        """读取人工档案；文件缺失时创建全 null 模板并返回（revision=1）。"""
        if not self._path.exists():
            _create_default(self._path)
        return _parse_manual_profile(self._path)

    def save(
        self,
        *,
        expected_revision: int,
        heights_mm: Mapping[str, float | None],
    ) -> ManualHeightProfile:
        """校验并保存：revision 与磁盘当前不一致抛 ManualHeightRevisionError。

        ``heights_mm`` 接受九种规范色名子集（缺失颜色按未填写处理），值接受
        null=未填写或有限正数——null 入参是对规格 ``Mapping[str, float]`` 的
        显式拓宽，缺失键同视为未填写；落盘为九键全量模板（原子写 + 写后校验）。
        """
        current = self.load()
        if current.revision != expected_revision:
            raise ManualHeightRevisionError(
                f"人工高度配置 revision 冲突：期望 {expected_revision}，磁盘当前 {current.revision}"
            )
        validated = _validated_heights_mm(heights_mm)
        profile = ManualHeightProfile(
            revision=expected_revision + 1,
            heights_mm=validated,
            updated_at=utc_now_iso(),
        )
        write_json_verified(
            self._path,
            _payload_for(profile),
            error_message=f"人工高度配置落盘校验失败: {self._path}",
        )
        return profile


__all__ = [
    "BLOCK_HEIGHT_COLORS",
    "CONFIG_RELATIVE_PATH",
    "MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM",
    "MANUAL_HEIGHTS_SCHEMA_VERSION",
    "ManualHeightProfileStore",
    "ManualHeightRevisionError",
]
