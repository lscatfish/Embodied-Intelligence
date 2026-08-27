# SPDX-License-Identifier: Apache-2.0
"""AUBO 运动速度挡位（中立协议底座 robot_protocol，ADR 0017）。"""

from __future__ import annotations

from dataclasses import dataclass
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


@dataclass(frozen=True)
class PickPlaceSpeeds:
    """抓放流程三段速度挡位：hover 接近 / descend 下降 / ascend 抬升。"""

    hover: SpeedGear | str = SpeedGear.MEDIUM
    descend: SpeedGear | str = SpeedGear.MEDIUM
    ascend: SpeedGear | str = SpeedGear.MEDIUM

    def normalized(self) -> PickPlaceSpeeds:
        """三段挡位全部规范化；任一非法立即抛 ValueError（在发起任何运动之前）。"""
        return PickPlaceSpeeds(
            hover=normalize_speed_gear(self.hover),
            descend=normalize_speed_gear(self.descend),
            ascend=normalize_speed_gear(self.ascend),
        )
