# SPDX-License-Identifier: Apache-2.0
"""机器人点位管理。持久化到 runtime_config/waypoints.json（路径由 AppConfig.waypoint_file 决定）。"""

from __future__ import annotations

import json
from pathlib import Path

from embodied_agent.runtime_config import RuntimeConfigError, RuntimeConfigItem
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import (  # 内部消费：DEFAULT_WAYPOINTS 键引用；对外不再转发（issue #679，全仓消费方直连 robot_protocol.waypoint_names）
    HOME,
    SCENE_OBS,
    SOURCE_AREA_OBS,
    SPARE_1,
    SPARE_2,
    SPARE_3,
    SPARE_4,
    TARGET_AREA_OBS,
    TASK_CARD_OBS,
)


def _wp(
    x: float = 0.0,
    y: float = 0.0,
    z: float = 0.0,
    qw: float = 0.0,
    qx: float = 0.0,
    qy: float = 0.0,
    qz: float = 0.0,
    note: str = "",
    pinned: bool = False,
) -> dict:
    """构造点位字典，避免每行重复写字段名。"""
    return {
        "x": x,
        "y": y,
        "z": z,
        "qw": qw,
        "qx": qx,
        "qy": qy,
        "qz": qz,
        "note": note,
        "pinned": pinned,
    }


DEFAULT_WAYPOINTS: dict[str, dict] = {
    HOME: _wp(y=-0.2, z=0.15, qw=1.0, note="原点"),
    SCENE_OBS: _wp(note="任务一拍照区"),
    TASK_CARD_OBS: _wp(note="任务二卡拍照区"),
    SOURCE_AREA_OBS: _wp(note="物块源拍照区"),
    TARGET_AREA_OBS: _wp(note="托盘拍照区"),
    "safe_position": _wp(note="安全避让位（待示教）"),
    SPARE_1: _wp(note="扩展位1"),
    SPARE_2: _wp(note="扩展位2"),
    SPARE_3: _wp(note="扩展位3"),
    SPARE_4: _wp(note="扩展位4"),
}

# 未示教占位判定阈值：示教坐标清零占位时四元数为 (0,0,0,0)（范数 0），有效示教位姿为
# 单位四元数（范数 1）。0.5 是既有口径的统一操作符下限（>= 视为已示教），全仓库单一事实来源。
TAUGHT_QUAT_NORM_MIN = 0.5


def pose_is_taught(pose: RobotPose | None) -> bool:
    """点位是否已示教（未示教占位判定，全仓库单一实现）。

    ``None``（点位缺失）或四元数范数 < TAUGHT_QUAT_NORM_MIN 视为未示教占位。
    调用方：assembly_position_prior.eligible_stations、robot.service.waypoint_readiness、
    观测站位 REST（gui.api.observation_stations）——同源调用，避免阈值漂移。
    """
    if pose is None:
        return False
    return (pose.qw**2 + pose.qx**2 + pose.qy**2 + pose.qz**2) ** 0.5 >= TAUGHT_QUAT_NORM_MIN


class WaypointManager:
    """机器人点位管理。持久化到 JSON 文件。"""

    def __init__(self, file_path: str = "data/waypoints.json"):
        self._path = Path(file_path)
        if self._path.is_dir():
            self._path = self._path / "waypoints.json"
        self._waypoints = self._load()

    def _load(self) -> dict:
        if self._path.exists():
            data = json.loads(self._path.read_text(encoding="utf-8"))
            for waypoint in data.values():
                waypoint.setdefault("pinned", False)
            return data
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(DEFAULT_WAYPOINTS, ensure_ascii=False, indent=2), encoding="utf-8")
        # 深拷贝：dict() 浅拷贝会让内层点位 dict 与 DEFAULT_WAYPOINTS 共享引用，
        # update_note/set 直接改内层会污染模块级模板（测试间/多实例串数据）
        return {k: dict(v) for k, v in DEFAULT_WAYPOINTS.items()}

    def save(self) -> None:
        self._path.write_text(json.dumps(self._waypoints, ensure_ascii=False, indent=2), encoding="utf-8")

    def get(self, name: str) -> RobotPose | None:
        wp = self._waypoints.get(name)
        if wp is None:
            return None
        return RobotPose(x=wp["x"], y=wp["y"], z=wp["z"], qw=wp["qw"], qx=wp["qx"], qy=wp["qy"], qz=wp["qz"])

    def set(self, name: str, pose: RobotPose, note: str = "") -> None:
        previous = self._waypoints.get(name, {})
        self._waypoints[name] = {
            "x": pose.x,
            "y": pose.y,
            "z": pose.z,
            "qw": pose.qw,
            "qx": pose.qx,
            "qy": pose.qy,
            "qz": pose.qz,
            "note": note or previous.get("note", ""),
            "pinned": bool(previous.get("pinned", False)),
        }
        self.save()

    def create(self, name: str, note: str = "") -> None:
        if name not in self._waypoints:
            self._waypoints[name] = {
                "x": 0,
                "y": 0,
                "z": 0,
                "qw": 0,
                "qx": 0,
                "qy": 0,
                "qz": 0,
                "note": note,
                "pinned": False,
            }
            self.save()

    def delete(self, name: str) -> None:
        if name in DEFAULT_WAYPOINTS:
            raise KeyError(f"固定点位 {name} 不可删除")
        self._waypoints.pop(name, None)
        self.save()

    def is_builtin(self, name: str) -> bool:
        """内设点位判定（模板定义的行永远在、不可删）。"""
        return name in DEFAULT_WAYPOINTS

    def clear(self, name: str) -> None:
        """清除内设点位示教坐标（回到未示教占位），note/pinned 保留。

        内设点位「不能删 ≠ 不能清除」：坐标清零后可重新示教；用户自建点位请直接
        删除。不存在抛 KeyError。
        """
        if name not in self._waypoints:
            raise KeyError(name)
        if not self.is_builtin(name):
            raise KeyError(f"{name} 不是内设点位,用户自建点位请直接删除")
        self._waypoints[name].update(x=0.0, y=0.0, z=0.0, qw=0.0, qx=0.0, qy=0.0, qz=0.0)
        self.save()

    def update_note(self, name: str, note: str) -> None:
        """更新点位中文名（note），不动坐标。点位不存在时抛 KeyError。"""
        if name not in self._waypoints:
            raise KeyError(name)
        self._waypoints[name]["note"] = note
        self.save()

    def set_pinned(self, name: str, pinned: bool) -> None:
        """设置点位是否在快捷前往列表中置顶。"""
        if name not in self._waypoints:
            raise KeyError(name)
        self._waypoints[name]["pinned"] = bool(pinned)
        self.save()

    def list_all(self) -> dict:
        return dict(self._waypoints)


# ─── 现场配置项描述符（规范 §4 注册表 + 组合根，#813） ───
# waypoints.json 的创建/校验知识归属本模块（owner），runtime_config 只认契约不认领域。
# 校验错误文案逐位保持历史口径：JSON 无效报配置根（= 文件父目录），格式无效报文件。


def _write_default_waypoints(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(DEFAULT_WAYPOINTS, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _validate_waypoints(path: Path) -> None:
    try:
        waypoints = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeConfigError(f"现场配置 JSON 无效: {path.parent}") from exc
    if not isinstance(waypoints, dict):
        raise RuntimeConfigError(f"点位配置格式无效: {path}")


WAYPOINTS_CONFIG_ITEM = RuntimeConfigItem(
    key="waypoints.json",
    kind="file",
    create_default=_write_default_waypoints,
    validate=_validate_waypoints,
)
