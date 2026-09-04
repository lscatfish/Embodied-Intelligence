# SPDX-License-Identifier: Apache-2.0
"""静态托盘构型档案持久化（#1339 W1 / issue #1376）。

档案目录 = ``runtime_config/tray_profile/``（配置项 key ``tray_profile``，
kind=dir，create_default=None——**未建档合法**，构型未就绪 NOT_READY 的唯一
来源，不补默认）。档案命名 ``rev-{revision:04d}.json``，revision ≥ 1 单调递减
不可（单调递增）；**旧档案不可变**——save 只产生新 revision 文件，绝不覆盖或
删除旧档案（存档日志式，防误回滚；运行时学习/覆盖档案是禁止的，见 builder）。

序列化契约（schema_version=1）：

.. code-block:: json

    {
      "schema_version": 1,
      "profile_id": "uuid4().hex",
      "revision": 1,
      "model_id": "...",
      "created_at": "...",
      "evidence_ids": [],
      "geometry_digest": "0123456789ab",
      "slots": [{"slot_id": "T_RED", "x_m": 0.015, "y_m": 0.02, "direction_deg": 0.0}, ...]
    }

``geometry_digest`` 写盘时存储、每次读取重算比对——手改槽坐标不改指纹会在
读取时暴露（档案完整性自校验）。
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path

from embodied_agent.agent.tray_profile.models import (
    TRAY_PROFILE_SLOT_IDS,
    TrayConstellationProfile,
    TraySlotLocal,
    compute_geometry_digest,
)
from embodied_agent.atomic_io import write_text_atomic
from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem

TRAY_PROFILE_SCHEMA_VERSION = 1

# 相对现场配置根的路径（TRAY_PROFILE_CONFIG_ITEM 的 key = 目录名）
CONFIG_RELATIVE_DIR = "tray_profile"

_ARCHIVE_RE = re.compile(r"rev-(\d+)\.json\Z")


def profile_to_json(profile: TrayConstellationProfile) -> str:
    """档案 → 规范 JSON 文本（indent=2 / sort_keys / ensure_ascii=False + 尾随换行）。"""
    payload = {
        "schema_version": TRAY_PROFILE_SCHEMA_VERSION,
        "profile_id": profile.profile_id,
        "revision": profile.revision,
        "model_id": profile.model_id,
        "created_at": profile.created_at,
        "evidence_ids": list(profile.evidence_ids),
        "geometry_digest": profile.geometry_digest,
        "slots": [
            {
                "slot_id": slot.slot_id,
                "x_m": slot.x_m,
                "y_m": slot.y_m,
                "direction_deg": slot.direction_deg,
            }
            for slot in profile.slots
        ],
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _finite_number(value: object, field: str) -> float:
    """有限数字解析（唯一谓词）：拒绝 bool/非数值/NaN/Infinity/字符串数字。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuntimeConfigError(f"托盘构型档案槽 {field} 必须是有限数字，收到 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise RuntimeConfigError(f"托盘构型档案槽 {field} 必须是有限数字，收到 {value!r}")
    return number


def _slot_from_json(entry: object) -> TraySlotLocal:
    """JSON 槽条目 → TraySlotLocal（只做结构映射，内容校验统一归 _validate_profile）。"""
    if not isinstance(entry, dict):
        raise RuntimeConfigError("托盘构型档案槽条目必须是对象")
    return TraySlotLocal(
        slot_id=entry.get("slot_id"),
        x_m=entry.get("x_m"),
        y_m=entry.get("y_m"),
        direction_deg=entry.get("direction_deg"),
    )


def _validate_profile(profile: TrayConstellationProfile) -> None:
    """档案级校验（唯一实现）：写读单点对称，save 写前与读取共用。

    校验内容：revision ≥ 1 整数（拒绝 bool）；profile_id/model_id/created_at
    非空字符串；evidence_ids 全为字符串；恰六槽且 slot_id 无重复、集合恰为
    六色槽键；每槽 slot_id 非空字符串、x_m/y_m 有限（拒绝 bool/NaN/Infinity/
    非数值）、direction_deg 为 None 或有限数；geometry_digest 为 12 位字符串；
    最后重算 ``compute_geometry_digest`` 与档案字段比对（防手改槽几何）。

    任何不合法抛 RuntimeConfigError（ValueError 子类）：save 写前经本函数
    拒收「永远读不回」的档案（空 model_id/NaN 坐标/非整数 revision 等），
    profile_from_json 读取后经本函数拒绝损坏档案——写读校验同一口径。
    """
    if not isinstance(profile.revision, int) or isinstance(profile.revision, bool) or profile.revision < 1:
        raise RuntimeConfigError("托盘构型档案 revision 必须为 ≥1 的整数")
    if not isinstance(profile.profile_id, str) or not profile.profile_id:
        raise RuntimeConfigError("托盘构型档案 profile_id 无效")
    if not isinstance(profile.model_id, str) or not profile.model_id:
        raise RuntimeConfigError("托盘构型档案 model_id 无效")
    if not isinstance(profile.created_at, str) or not profile.created_at:
        raise RuntimeConfigError("托盘构型档案 created_at 无效")
    if not all(isinstance(item, str) for item in profile.evidence_ids):
        raise RuntimeConfigError("托盘构型档案 evidence_ids 必须是字符串列表")
    if len(profile.slots) != len(TRAY_PROFILE_SLOT_IDS):
        raise RuntimeConfigError(f"托盘构型档案 slots 必须恰六条，收到 {len(profile.slots)}")
    slot_ids = [slot.slot_id for slot in profile.slots]
    if len(set(slot_ids)) != len(slot_ids):
        raise RuntimeConfigError("托盘构型档案 slot_id 重复")
    if set(slot_ids) != set(TRAY_PROFILE_SLOT_IDS):
        raise RuntimeConfigError("托盘构型档案 slot_id 集合必须恰为六色槽键")
    for slot in profile.slots:
        if not isinstance(slot.slot_id, str) or not slot.slot_id:
            raise RuntimeConfigError("托盘构型档案槽 slot_id 无效")
        _finite_number(slot.x_m, "x_m")
        _finite_number(slot.y_m, "y_m")
        if slot.direction_deg is not None:
            _finite_number(slot.direction_deg, "direction_deg")
    if not isinstance(profile.geometry_digest, str) or len(profile.geometry_digest) != 12:
        raise RuntimeConfigError("托盘构型档案 geometry_digest 无效")
    if compute_geometry_digest(profile.slots) != profile.geometry_digest:
        raise RuntimeConfigError("托盘构型档案 geometry_digest 与槽几何不符（疑似手改档案，完整性自校验失败）")


def profile_from_json(text: str) -> TrayConstellationProfile:
    """反序列化并校验档案文本；任何不合法抛 RuntimeConfigError（唯一读取口径）。

    本函数只做 JSON 结构解析（顶层对象/schema_version/列表字段），构造出
    ``TrayConstellationProfile`` 后统一交 ``_validate_profile`` 做字段校验与
    digest 重算——与 save 写前校验同一单点，写读对称。
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise RuntimeConfigError("托盘构型档案 JSON 无效") from exc
    if not isinstance(data, dict):
        raise RuntimeConfigError("托盘构型档案顶层必须是对象")
    if data.get("schema_version") != TRAY_PROFILE_SCHEMA_VERSION:
        raise RuntimeConfigError(f"不支持的托盘构型档案 schema_version: {data.get('schema_version')!r}")
    evidence_ids = data.get("evidence_ids")
    if not isinstance(evidence_ids, list):
        raise RuntimeConfigError("托盘构型档案 evidence_ids 必须是字符串列表")
    slots_data = data.get("slots")
    if not isinstance(slots_data, list):
        raise RuntimeConfigError("托盘构型档案 slots 必须是列表")
    profile = TrayConstellationProfile(
        profile_id=data.get("profile_id"),
        revision=data.get("revision"),
        model_id=data.get("model_id"),
        slots=tuple(_slot_from_json(entry) for entry in slots_data),
        created_at=data.get("created_at"),
        evidence_ids=tuple(evidence_ids),
        geometry_digest=data.get("geometry_digest"),
    )
    _validate_profile(profile)
    return profile


def _archive_files(root: Path) -> list[tuple[Path, int]]:
    """目录内全部档案文件 (path, revision)；目录缺失/为空 → []。

    只认 ``rev-<数字>.json`` 命名（revision 为 4 位以上数字），其他文件忽略。
    """
    if not root.is_dir():
        return []
    archives: list[tuple[Path, int]] = []
    for path in sorted(root.glob("rev-*.json")):
        match = _ARCHIVE_RE.fullmatch(path.name)
        if match is not None:
            archives.append((path, int(match.group(1))))
    return archives


def _parse_profile_file(path: Path) -> TrayConstellationProfile:
    """读取并校验单个档案文件；损坏抛 RuntimeConfigError（load/validate 共用）。"""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise RuntimeConfigError(f"托盘构型档案读取失败: {path}") from exc
    try:
        return profile_from_json(text)
    except RuntimeConfigError as exc:
        raise RuntimeConfigError(f"{path}: {exc}") from exc


def _validate_dir(path: Path) -> None:
    """配置项损坏校验：目录内每个 rev-*.json 可解析且与档案 digest 一致。

    缺失目录合法（create_default=None，未建档 = NOT_READY）；空目录合法。
    """
    if not path.is_dir():
        raise RuntimeConfigError(f"托盘构型档案路径不是目录: {path}")
    for archive_path, _revision in _archive_files(path):
        _parse_profile_file(archive_path)


TRAY_PROFILE_CONFIG_ITEM = RuntimeConfigItem(
    key=CONFIG_RELATIVE_DIR,
    kind="dir",
    create_default=None,
    validate=_validate_dir,
)


class TrayProfileStore:
    """静态托盘构型档案读写的文件门面：单调 revision、旧档案不可变、损坏明确报错。

    ``load()`` 返回不可变 ``TrayConstellationProfile``；目录不存在或无档案 →
    ``None``（构型未就绪 NOT_READY 的唯一来源，不抛错）。``save()`` 只接受
    revision 严格大于磁盘最新值的档案（拒绝覆盖旧档案），写盘前经
    ``_validate_profile`` 做与读取同一口径的全量档案校验（空 model_id/NaN
    坐标/非整数 revision 等拒绝落盘），原子写 ``rev-{n:04d}.json``。
    """

    def __init__(self, root: Path) -> None:
        self._root = Path(root)

    def latest_revision(self) -> int:
        """当前最大档案 revision；0 = 无档案。"""
        revisions = [revision for _path, revision in _archive_files(self._root)]
        return max(revisions, default=0)

    def load(self) -> TrayConstellationProfile | None:
        """读目录内全部 rev-*.json（逐个校验）返回最大 revision 档案；无档案 → None。

        校验含 geometry_digest 完整性重算比对——任何档案被手改都会在读取时以
        RuntimeConfigError 暴露（不静默带伤使用）。文件名 revision 与档案内
        revision 不一致 / 重复 revision 同样报错。
        """
        archives = _archive_files(self._root)
        if not archives:
            return None
        profiles: list[TrayConstellationProfile] = []
        for archive_path, file_revision in archives:
            profile = _parse_profile_file(archive_path)
            if profile.revision != file_revision:
                raise RuntimeConfigError(
                    f"{archive_path}: 档案 revision {profile.revision} 与文件名 {file_revision} 不一致"
                )
            profiles.append(profile)
        revisions = [profile.revision for profile in profiles]
        if len(set(revisions)) != len(revisions):
            raise RuntimeConfigError(f"托盘构型档案目录含重复 revision: {sorted(revisions)}")
        return max(profiles, key=lambda profile: profile.revision)

    def save(self, profile: TrayConstellationProfile) -> None:
        """原子写新 revision 档案；拒绝覆盖旧 revision 与非法档案（抛 ValueError）。

        - ``profile.revision <= latest_revision()``：旧档案不可覆盖，必须新 revision；
        - ``_validate_profile(profile)``：写读同一单点校验（空 model_id/profile_id/
          NaN·Infinity 坐标/非整数或 <1 的 revision/bool/非法槽集/digest 不符
          全部在此拒收，抛 RuntimeConfigError）——不落盘「永远读不回」的档案。
        """
        latest = self.latest_revision()
        if profile.revision <= latest:
            raise ValueError(
                f"托盘构型档案 revision 必须超过磁盘最新 {latest}（新档案必须新 revision，"
                f"旧档案不可覆盖），收到 {profile.revision}"
            )
        _validate_profile(profile)
        archive_path = self._root / f"rev-{profile.revision:04d}.json"
        write_text_atomic(archive_path, profile_to_json(profile))


__all__ = [
    "CONFIG_RELATIVE_DIR",
    "TRAY_PROFILE_CONFIG_ITEM",
    "TRAY_PROFILE_SCHEMA_VERSION",
    "TrayProfileStore",
    "profile_from_json",
    "profile_to_json",
]
