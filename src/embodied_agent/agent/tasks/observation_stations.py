# SPDX-License-Identifier: Apache-2.0
"""任务二观测站位配置（issue #550）：站位清单产品化为 runtime_config 配置数据。

**v1 旧链路过渡保留（#1333 W3b-B2）**：任务二链路（executor/explorer）已切
observation/sites.py（schema v2 唯一真实实现）；本 v1 模块仅剩 gui.server
`self.stations` 实例与补偿/放置校正会话的 StationProvider 注入系消费，随
gui.server 实例一起在 B3 扫尾批次退役（届时本文件与 v1 配置注册一并删除）。

站位集合从代码常量（旧 DEFAULT_MAPPING_STATIONS）迁移为运行时配置
observation_stations.json——2 个固定主观察位（source/target 两区）各挂 0~N 个子
观察点（子点位 = waypoints.json 里的点位名），兑现 ADR 0014「现场加站位不动代码」。
子点位只示教坐标，标定属主（calibration_owner）与检测类别（detects）从所属区
主观察位派生，配置文件不存这两个字段，用户零额外配置。

本模块是区定义常量与子点位派生逻辑的单一事实来源：
- ``AREA_MAIN_STATIONS``：两区主观察位（source 自属主物块位，target 复用建档主站位）
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS
from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS

Area = Literal["source", "target"]

OBSERVATION_STATIONS_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class MappingStation:
    """观测站位:示教点位 + 标定属主观察位 + 检测类别。

    标定层与颜色标定档案都挂在标定属主下;站位只是不同站位,经观察位 XY 补偿
    复用属主标定层(同 Z 同姿态纯平移,ΔZ≤5mm / 旋转≤1° 守卫)。
    （原定义在 assembly/prior.py，#1333 W3b-B2 prior 退役后随本 v1 过渡模块保留）
    """

    waypoint: str
    calibration_owner: str
    detects: Literal["block", "tray"]


# 区定义常量（单一事实来源）：source → 自属主物块主观察位；target → 复用建档主站位。
# 子点位的 calibration_owner/detects 从所属区主观察位派生。
AREA_MAIN_STATIONS: dict[str, MappingStation] = {
    "source": MappingStation(SOURCE_AREA_OBS, SOURCE_AREA_OBS, "block"),
    "target": MappingStation(TARGET_AREA_OBS, TARGET_AREA_OBS, "tray"),
}

_AREA_LABELS = {"source": "物块区", "target": "托盘区"}
_SUB_NOTES = {"source": "源区补充位{n}", "target": "托盘区补充位{n}"}


class StationProvider(Protocol):
    """站位提供接缝（#1333 W3b-B2 过渡窗口）：补偿/放置校正会话与测试 fake 共同实现。

    返回某区的完整搜索站位序 = 主观察位 + 按配置顺序的子观察点（已按区过滤
    检测类别，调用方无需再按 detects 过滤）。
    """

    def stations(self, area: Area) -> list[MappingStation]: ...


def build_stations(main: MappingStation, subs: Iterable[str]) -> list[MappingStation]:
    """子观察点派生为搜索站位序（主观察位 + 子观察点按配置顺序）。

    子点位只示教坐标，calibration_owner/detects 从所属区主观察位派生——纯函数，
    生产 ``ObservationStationStore.stations`` 与测试 fake（step_testkit 的
    ``_MemoryStationProvider``）共用，不重写第二份派生公式。
    """
    return [main] + [MappingStation(name, main.waypoint, main.detects) for name in subs]


def sub_station_name(area: Area, n: int) -> str:
    """子观察点自动命名公式（单一事实来源，issue #618）：{area}_sub_{n}。"""
    return f"{area}_sub_{n}"


def sub_station_note(area: Area, n: int) -> str:
    """子观察点默认中文名公式：{区中文}补充位{n}（源区/托盘区）。"""
    return _SUB_NOTES[area].format(n=n)


class ObservationStationStore:
    """文件 backed 观测站位仓库（仿 WaypointManager：init 加载，变更即存）。

    配置落 ``observation_stations.json``；文件缺失时自动写默认文档（两区各一个
    主观察位、零子观察点），与 WaypointManager 的默认模板语义一致。
    """

    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._data = self._load()

    @classmethod
    def create(cls, path: str | Path) -> ObservationStationStore:
        """在 path 写默认文档并返回仓库；文件已存在抛 FileExistsError。"""
        target = Path(path)
        if target.exists():
            raise FileExistsError(f"观测站位配置已存在: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(_default_document(), ensure_ascii=False, indent=2), encoding="utf-8")
        return cls(path)

    def _load(self) -> dict:
        if self._path.exists():
            return json.loads(self._path.read_text(encoding="utf-8"))
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(_default_document(), ensure_ascii=False, indent=2), encoding="utf-8")
        return _default_document()

    def save(self) -> None:
        self._path.write_text(json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8")

    def stations(self, area: Area) -> list[MappingStation]:
        """某区搜索站位序：主观察位 + 子观察点（按配置顺序，detects 从主位派生）。"""
        main = AREA_MAIN_STATIONS[area]
        return build_stations(main, self._data["areas"][area]["sub_stations"])

    def sub_station_names(self) -> list[str]:
        """两区全部子观察点点位名（按配置顺序）。"""
        return [name for area in ("source", "target") for name in self._data["areas"][area]["sub_stations"]]

    def area_of_sub(self, name: str) -> str | None:
        """子观察点所属区（source/target）；不在任何区时返 None。"""
        for area in ("source", "target"):
            if name in self._data["areas"][area]["sub_stations"]:
                return area
        return None

    def add_sub_station(self, area: Area, *, occupied_names: Iterable[str] = ()) -> tuple[str, str]:
        """在主观察位上追加一个子观察点：自动命名 ``{area}_sub_{n}``（n 取两区子
        点位与调用方占用名中最小未占用正整数），返回 (点位名, 默认中文名)。

        ``occupied_names`` 供 API 层并入 waypoints.json 存量点位名——避免自动命名
        撞上用户自建点位（撞名会让 waypoints.create 成为 no-op，静默复用其既有
        note/坐标，而非预期的默认中文名）。"""
        if area not in AREA_MAIN_STATIONS:
            raise KeyError(f"未知区: {area}")
        occupied = set(self.sub_station_names()) | set(occupied_names)
        n = 1
        while sub_station_name(area, n) in occupied:
            n += 1
        name = sub_station_name(area, n)
        note = sub_station_note(area, n)
        self._data["areas"][area]["sub_stations"].append(name)
        self.save()
        return name, note

    def remove_sub_station(self, name: str) -> str:
        """移除子观察点，返回所属区；不存在抛 KeyError。"""
        area = self.area_of_sub(name)
        if area is None:
            raise KeyError(name)
        self._data["areas"][area]["sub_stations"].remove(name)
        self.save()
        return area

    def area_label(self, area: Area) -> str:
        """区展示名（供 API 层/前端展示）：source→物块区，target→托盘区。"""
        return _AREA_LABELS[area]


def _default_document() -> dict:
    return {
        "schema_version": OBSERVATION_STATIONS_SCHEMA_VERSION,
        "areas": {area: {"main": main.waypoint, "sub_stations": []} for area, main in AREA_MAIN_STATIONS.items()},
    }


# ─── 现场配置项描述符（规范 §4 注册表 + 组合根，#813） ───
# observation_stations.json 的创建/校验知识归属本模块（owner），runtime_config 只认契约。
# 校验逻辑自 runtime_config 搬回（#813），语义与错误文案逐位保持。


def _create_observation_stations_default(path: Path) -> None:
    ObservationStationStore.create(path)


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


OBSERVATION_STATIONS_CONFIG_ITEM = RuntimeConfigItem(
    key="observation_stations.json",
    kind="file",
    create_default=_create_observation_stations_default,
    validate=_validate_observation_stations,
)


__all__ = [
    "AREA_MAIN_STATIONS",
    "Area",
    "OBSERVATION_STATIONS_CONFIG_ITEM",
    "OBSERVATION_STATIONS_SCHEMA_VERSION",
    "ObservationStationStore",
    "StationProvider",
    "build_stations",
    "sub_station_name",
    "sub_station_note",
]
