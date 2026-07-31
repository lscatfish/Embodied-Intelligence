"""AUBO 运动速度挡位。"""

from __future__ import annotations

from enum import Enum


class SpeedGear(str, Enum):
    """客户端与服务层共用的五挡速度枚举。"""

    VERY_SLOW = "VERY_SLOW"
    SLOW = "SLOW"
    MEDIUM = "MEDIUM"
    FAST = "FAST"
    VERY_FAST = "VERY_FAST"


def normalize_speed_gear(value: SpeedGear | str) -> str:
    """把枚举或字符串规范化为协议使用的大写挡位名称。"""
    if isinstance(value, SpeedGear):
        return value.value
    if isinstance(value, str):
        normalized = value.strip().upper()
        try:
            return SpeedGear(normalized).value
        except ValueError as exc:
            raise ValueError(f"未知速度挡位: {value!r}") from exc
    raise ValueError(f"速度挡位必须是字符串或 SpeedGear: {value!r}")
