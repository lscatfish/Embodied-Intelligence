# SPDX-License-Identifier: Apache-2.0
"""观察点配置唯一真实实现（issue #1333 grilling 1/7：schema v2 平铺 sites 列表）。

观察点 = 机器人可到达并拍照的物理点位（``ObservationSite``），带粗略候选角色先验
（``candidate_roles``）；先验不是语义真值，运行时语义区域由探索模块推断
（``ObservationExplorer``，W3 接入）。配置落 ``runtime_config/observation_sites.json``，
文件 backed（仿 WaypointManager：init 加载、变更即存、缺失写默认文档）。

v1（``observation_stations.json``，areas.source/target 两区）→ v2 启动自动升级：
构造/补建时发现旧文件且新文件不存在即转换写 v2，旧文件保留不删
（删除时限：升级稳定一个里程碑后随 W3b 退役观察点旧实现一并删除）。

站位过滤纪律（未示教跳过 + 20mm 内去重）公共函数 = ``eligible_waypoints``
（detects 类别过滤已随 v1 站位链退役，由 ``sites_for(role)`` 承担），
本模块是唯一实现（原 ``prior.eligible_stations`` 已随 #1333 W3b-B2 退役）。
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable
from pathlib import Path

from embodied_agent.robot.waypoint import pose_is_taught
from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem
from embodied_agent.vision.models import ObservationSite
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import (
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TARGET_CARRY_OBS,
    TARGET_CARRY_OBS_ALT1,
    TARGET_CARRY_OBS_ALT2,
    TASK_CARD_OBS,
)

OBSERVATION_SITES_SCHEMA_VERSION = 2

# 候选角色全集（先验词汇表，不是语义真值）
VALID_CANDIDATE_ROLES = frozenset({"block_area", "tray_area", "task_card_1", "task_card_2", "target_carry"})

# 区名 → 观察角色先验（组合根校正/补偿适配与装配步共用，全仓库唯一实现）
AREA_CANDIDATE_ROLES: dict[str, str] = {"source": "block_area", "target": "tray_area"}

# 主观察位 site_id 常量（默认文档与 v1→v2 迁移映射的单一事实来源）
SOURCE_MAIN_SITE_ID = "source_main"
TARGET_MAIN_SITE_ID = "target_main"
TASK_CARD_SITE_ID = "task_card"

# 目标侧持块观察位（#1398）：携带观察独立角色，不默认复用空载 target_area_obs；
# 候选位按 priority 序供失败次数换点
TARGET_CARRY_ROLE = "target_carry"
TARGET_CARRY_SITE_ID = "target_carry"
TARGET_CARRY_ALT1_SITE_ID = "target_carry_alt1"
TARGET_CARRY_ALT2_SITE_ID = "target_carry_alt2"
CARRY_SITE_IDS = frozenset({TARGET_CARRY_SITE_ID, TARGET_CARRY_ALT1_SITE_ID, TARGET_CARRY_ALT2_SITE_ID})
# 固定位集合：持块观察位主/候选位并入——GUI 子点删除保护与 sub_waypoints 派生
# 一并覆盖（固定观察位不可按子点删除）
MAIN_SITE_IDS = frozenset({SOURCE_MAIN_SITE_ID, TARGET_MAIN_SITE_ID, TASK_CARD_SITE_ID}) | CARRY_SITE_IDS

# v1 旧配置文件名（与本文件同目录；升级后保留不删，见模块 docstring 删除时限）
_V1_FILENAME = "observation_stations.json"

_MAIN_SITE_LABELS = {
    SOURCE_MAIN_SITE_ID: "物块区主观察位",
    TARGET_MAIN_SITE_ID: "托盘区主观察位",
    TASK_CARD_SITE_ID: "任务卡观察位",
    TARGET_CARRY_SITE_ID: "托盘区持块观察位",
    TARGET_CARRY_ALT1_SITE_ID: "托盘区持块观察候选位1",
    TARGET_CARRY_ALT2_SITE_ID: "托盘区持块观察候选位2",
}
_SUB_NOTES = {"source": "源区补充位{n}", "target": "托盘区补充位{n}"}
_AREA_LABELS = {"source": "物块区", "target": "托盘区"}

# 站位就近去重阈值（米）：与 prior.py ``_STATION_DEDUP_M`` 同口径（W3b 后本处为唯一实现）
_SITE_DEDUP_M = 0.02


def sub_site_name(area: str, n: int) -> str:
    """子观察点自动命名公式（沿用生产 ``sub_station_name`` 语义）：{area}_sub_{n}。"""
    return f"{area}_sub_{n}"


def sub_site_note(area: str, n: int) -> str:
    """子观察点默认中文名公式：{区中文}补充位{n}（源区/托盘区）。"""
    return _SUB_NOTES[area].format(n=n)


class ObservationSiteStore:
    """文件 backed 观察点仓库（仿 WaypointManager：init 加载，变更即存）。

    配置落 ``observation_sites.json``（schema v2 平铺 sites）；文件缺失时若同目录
    存在 v1 ``observation_stations.json`` 则自动升级，否则写默认文档（三主位 +
    目标侧持块观察位，含候选，#1398）。
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._data = _ensure_document(self._path)

    @classmethod
    def create(cls, path: str | Path) -> ObservationSiteStore:
        """在 path 建立配置文档并返回仓库；文件已存在抛 FileExistsError。

        v1 升级优先于默认文档（组合根补建与直接构造共用同一入口）。
        """
        target = Path(path)
        if target.exists():
            raise FileExistsError(f"观察点配置已存在: {target}")
        _ensure_document(target)
        return cls(path)

    def save(self) -> None:
        self._path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")

    # ─── 查询 ───

    def sites(self) -> tuple[ObservationSite, ...]:
        """全部观察点（含 disabled），按文件序。"""
        return tuple(_site_from_dict(entry) for entry in self._data["sites"])

    def sites_for(self, role: str) -> tuple[ObservationSite, ...]:
        """某候选角色的可用观察点：enabled 过滤 + priority 升序（同 priority 保持文件序）。

        角色先验过滤取代旧 detects 类别过滤（MappingStation 退役，grilling 1/7）。
        """
        matched = (site for site in self.sites() if site.enabled and role in site.candidate_roles)
        return tuple(sorted(matched, key=lambda site: site.priority))

    def site_label(self, site_id: str) -> str:
        """观察点展示名（GUI）：主位/子点中文公式，未知 site_id 原样返回。"""
        if site_id in _MAIN_SITE_LABELS:
            return _MAIN_SITE_LABELS[site_id]
        area, sep, tail = site_id.partition("_sub_")
        if sep and tail.isdigit() and area in _SUB_NOTES:
            return sub_site_note(area, int(tail))
        return site_id

    def sub_waypoints(self) -> list[str]:
        """全部子观察点点位名（GUI 点位删除保护用），按文件序。"""
        return [entry["waypoint"] for entry in self._data["sites"] if entry["site_id"] not in MAIN_SITE_IDS]

    def base_site_id(self, site_id: str) -> str | None:
        """子观察点归属的主 site_id（source_sub_N → source_main）；主位/未知返回 None。"""
        area = site_id.partition("_sub_")[0]
        return f"{area}_main" if area in ("source", "target") else None

    # ─── 子观察点增删 ───

    def add_sub_site(self, base_site_id: str, *, occupied_names: Iterable[str] = ()) -> tuple[str, str]:
        """在指定主 site 后追加一个子观察点，返回 (waypoint 名, 默认中文名)。

        自动命名沿用生产 ``sub_station_name`` 语义：由 base 的区前缀派生
        ``{area}_sub_{n}``（n 取全表点位与调用方占用名中最小未占用正整数）；
        candidate_roles 与 priority（20 起按已有子点数递增）从所属主位派生。
        ``occupied_names`` 供 API 层并入 waypoints.json 存量点位名——避免自动
        命名撞上用户自建点位（撞名会让 waypoints.create 成为 no-op）。
        """
        area = _area_prefix_of_base(base_site_id)
        index = next((i for i, entry in enumerate(self._data["sites"]) if entry["site_id"] == base_site_id), None)
        if index is None:
            raise KeyError(f"未知观察点: {base_site_id}")
        base = self._data["sites"][index]
        occupied = {entry["waypoint"] for entry in self._data["sites"]} | set(occupied_names)
        n = 1
        while sub_site_name(area, n) in occupied:
            n += 1
        name = sub_site_name(area, n)
        note = sub_site_note(area, n)
        sub_count = sum(
            1
            for entry in self._data["sites"]
            if entry["site_id"] != base_site_id and entry["site_id"].startswith(f"{area}_sub_")
        )
        self._data["sites"].insert(
            index + 1,
            {
                "site_id": name,
                "waypoint": name,
                "priority": 20 + 10 * sub_count,
                "enabled": True,
                "candidate_roles": list(base["candidate_roles"]),
            },
        )
        self.save()
        return name, note

    def remove_sub_site(self, waypoint: str) -> str:
        """移除子观察点，返回其 site_id；不存在抛 KeyError，主观察位不可删（ValueError）。"""
        for index, entry in enumerate(self._data["sites"]):
            if entry["waypoint"] != waypoint:
                continue
            if entry["site_id"] in MAIN_SITE_IDS:
                raise ValueError(f"主观察位 {entry['site_id']} 不可删除，只能移除子观察点")
            del self._data["sites"][index]
            self.save()
            return entry["site_id"]
        raise KeyError(waypoint)


def _area_prefix_of_base(base_site_id: str) -> str:
    """主 site 的区前缀：source_main→source、target_main→target；其他抛 KeyError。"""
    for area in ("source", "target"):
        if base_site_id == f"{area}_main":
            return area
    raise KeyError(f"未知主观察点: {base_site_id}")


def _site_from_dict(entry: dict) -> ObservationSite:
    return ObservationSite(
        site_id=entry["site_id"],
        waypoint=entry["waypoint"],
        priority=entry["priority"],
        enabled=entry["enabled"],
        candidate_roles=tuple(entry["candidate_roles"]),
    )


def _default_document() -> dict:
    """默认文档（全新安装）：三主位 + 目标侧持块观察位（主/候选，全部 enabled）。"""
    return {
        "schema_version": OBSERVATION_SITES_SCHEMA_VERSION,
        "sites": [
            {
                "site_id": SOURCE_MAIN_SITE_ID,
                "waypoint": SOURCE_AREA_OBS,
                "priority": 10,
                "enabled": True,
                "candidate_roles": ["block_area"],
            },
            {
                "site_id": TARGET_MAIN_SITE_ID,
                "waypoint": TARGET_AREA_OBS,
                "priority": 10,
                "enabled": True,
                "candidate_roles": ["tray_area"],
            },
            # 目标侧持块观察位（#1398）：主位 + 候选位，priority 序供失败次数换点
            {
                "site_id": TARGET_CARRY_SITE_ID,
                "waypoint": TARGET_CARRY_OBS,
                "priority": 10,
                "enabled": True,
                "candidate_roles": [TARGET_CARRY_ROLE],
            },
            {
                "site_id": TARGET_CARRY_ALT1_SITE_ID,
                "waypoint": TARGET_CARRY_OBS_ALT1,
                "priority": 20,
                "enabled": True,
                "candidate_roles": [TARGET_CARRY_ROLE],
            },
            {
                "site_id": TARGET_CARRY_ALT2_SITE_ID,
                "waypoint": TARGET_CARRY_OBS_ALT2,
                "priority": 30,
                "enabled": True,
                "candidate_roles": [TARGET_CARRY_ROLE],
            },
            {
                "site_id": TASK_CARD_SITE_ID,
                "waypoint": TASK_CARD_OBS,
                "priority": 10,
                "enabled": True,
                "candidate_roles": ["task_card_1", "task_card_2"],
            },
        ],
    }


# ─── v1 → v2 启动自动升级 ───
# 删除时限：升级稳定一个里程碑后随 W3b 退役观察点旧实现一并删除。


def _ensure_document(path: Path) -> dict:
    """确保配置文档存在并返回其内容：已存在读回；缺失时 v1 升级优先、否则写默认。"""
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if path.parent.exists():
        v1_path = path.parent / _V1_FILENAME
        if v1_path.exists():
            document = _migrate_v1_document(json.loads(v1_path.read_text(encoding="utf-8")))
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
            return document
    document = _default_document()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
    return document


def _migrate_v1_document(v1: dict) -> dict:
    """v1（areas.source/target 两区）→ v2（平铺 sites）映射转换。

    - source 主位 → site_id ``source_main``（roles=["block_area"]，priority 10）；
    - source 子观察点 → ``source_sub_N``（priority 20 起按序递增，同 roles）；
    - target 同理（roles=["tray_area"]）；
    - 任务卡观察点 → site_id ``task_card``（roles=["task_card_1","task_card_2"]，
      waypoint 沿用现行任务卡拍照链路点位 ``task_card_obs``）。
    """

    def _area_entries(area: str, main_site_id: str, role: str) -> list[dict]:
        entries = [
            {
                "site_id": main_site_id,
                "waypoint": v1["areas"][area]["main"],
                "priority": 10,
                "enabled": True,
                "candidate_roles": [role],
            }
        ]
        entries.extend(
            {
                "site_id": name,
                "waypoint": name,
                "priority": 20 + 10 * offset,
                "enabled": True,
                "candidate_roles": [role],
            }
            for offset, name in enumerate(v1["areas"][area]["sub_stations"])
        )
        return entries

    # source 区（主位 + 子点按配置序）→ target 区 → task_card，与默认文档顺序一致
    sites = [
        *_area_entries("source", SOURCE_MAIN_SITE_ID, "block_area"),
        *_area_entries("target", TARGET_MAIN_SITE_ID, "tray_area"),
        {
            "site_id": TASK_CARD_SITE_ID,
            "waypoint": TASK_CARD_OBS,
            "priority": 10,
            "enabled": True,
            "candidate_roles": ["task_card_1", "task_card_2"],
        },
    ]
    return {"schema_version": OBSERVATION_SITES_SCHEMA_VERSION, "sites": sites}


# ─── 站位过滤纪律（公共函数，grilling 2/7 决议 1） ───


def eligible_waypoints(
    waypoints: Iterable[str],
    waypoint_pose: Callable[[str], RobotPose | None],
    *,
    dedup_m: float = _SITE_DEDUP_M,
    on_skip: Callable[[str, str], None] | None = None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """过滤观察点点位，返回 (有效点位名, [(跳过点位名, 原因)])。

    站位过滤核心纪律（本模块唯一实现，原 ``prior.eligible_stations`` 已退役）：
    未示教占位（位姿缺失或四元数范数无效）跳过；``dedup_m`` 内与已保留点位
    重复去重。类别/角色过滤由 ``ObservationSiteStore.sites_for(role)`` 承担
    （detects 随 MappingStation 退役消失）。``on_skip`` 注入跳过日志回调。
    """
    eligible: list[str] = []
    skipped: list[tuple[str, str]] = []
    visited: list[RobotPose] = []
    for name in waypoints:
        target = waypoint_pose(name)
        if not pose_is_taught(target):
            reason = "位姿无效(未示教占位)"
            skipped.append((name, reason))
            if on_skip is not None:
                on_skip(name, reason)
            continue
        if any(math.dist((target.x, target.y, target.z), (p.x, p.y, p.z)) < dedup_m for p in visited):
            reason = "与已保留站位重复,去重"
            skipped.append((name, reason))
            if on_skip is not None:
                on_skip(name, reason)
            continue
        eligible.append(name)
        visited.append(target)
    return eligible, skipped


# ─── 现场配置项描述符（规范 §4 注册表 + 组合根，#813） ───
# observation_sites.json 的创建/校验知识归属本模块（owner），runtime_config 只认契约。


def _create_observation_sites_default(path: Path) -> None:
    ObservationSiteStore.create(path)


def _validate_observation_sites(path: Path) -> None:
    """校验观察点配置结构：JSON dict、schema_version==2、sites 列表、字段类型齐、
    site_id/waypoint 无重复、candidate_roles ⊆ 合法角色集。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeConfigError(f"观察点配置 JSON 无效: {path}") from exc
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != OBSERVATION_SITES_SCHEMA_VERSION
        or not isinstance(data.get("sites"), list)
    ):
        raise RuntimeConfigError(f"观察点配置格式无效: {path}")
    site_ids: set[str] = set()
    waypoints: set[str] = set()
    for entry in data["sites"]:
        if not isinstance(entry, dict):
            raise RuntimeConfigError(f"观察点条目格式无效: {path}")
        if (
            not isinstance(entry.get("site_id"), str)
            or not isinstance(entry.get("waypoint"), str)
            or not isinstance(entry.get("priority"), int)
            or isinstance(entry.get("priority"), bool)
            or not isinstance(entry.get("enabled"), bool)
            or not isinstance(entry.get("candidate_roles"), list)
            or any(not isinstance(role, str) for role in entry["candidate_roles"])
        ):
            raise RuntimeConfigError(f"观察点条目字段类型无效: {path}")
        if entry["site_id"] in site_ids or entry["waypoint"] in waypoints:
            raise RuntimeConfigError(f"观察点 site_id/waypoint 重复: {path}")
        if not set(entry["candidate_roles"]) <= VALID_CANDIDATE_ROLES:
            raise RuntimeConfigError(f"观察点 candidate_roles 含未知角色: {path}")
        site_ids.add(entry["site_id"])
        waypoints.add(entry["waypoint"])


OBSERVATION_SITES_CONFIG_ITEM = RuntimeConfigItem(
    key="observation_sites.json",
    kind="file",
    create_default=_create_observation_sites_default,
    validate=_validate_observation_sites,
)


__all__ = [
    "AREA_CANDIDATE_ROLES",
    "CARRY_SITE_IDS",
    "MAIN_SITE_IDS",
    "OBSERVATION_SITES_CONFIG_ITEM",
    "OBSERVATION_SITES_SCHEMA_VERSION",
    "SOURCE_MAIN_SITE_ID",
    "TARGET_MAIN_SITE_ID",
    "TASK_CARD_SITE_ID",
    "TARGET_CARRY_ALT1_SITE_ID",
    "TARGET_CARRY_ALT2_SITE_ID",
    "TARGET_CARRY_ROLE",
    "TARGET_CARRY_SITE_ID",
    "VALID_CANDIDATE_ROLES",
    "ObservationSiteStore",
    "eligible_waypoints",
    "sub_site_name",
    "sub_site_note",
]
