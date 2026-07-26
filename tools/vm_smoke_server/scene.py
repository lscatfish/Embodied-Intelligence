"""场景数据：Pose、Scene、坐标 fixtures、移行解析。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Mapping

COLORS = ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE")

SCENES = ("scene_obs", "task_card_obs", "source_area", "target_area", "full_area")
SCENE_LABELS = {
    "scene_obs": "任务一卡片",
    "task_card_obs": "任务二卡片",
    "source_area": "物块区",
    "target_area": "托盘区",
    "full_area": "物块+托盘",
}


@dataclass(frozen=True)
class Pose:
    x: float
    y: float
    angle: float

    def as_fragment(self) -> str:
        return f"({self.x:.3f};{self.y:.3f};{self.angle:.3f})"


TRAY_POSES: Mapping[str, Pose] = {
    "RED": Pose(-15.530, -51.353, -0.348),
    "ORANGE": Pose(80.000, -50.000, 1.200),
    "YELLOW": Pose(175.000, -49.000, 2.000),
    "GREEN": Pose(270.000, -48.000, -1.000),
    "BLUE": Pose(365.000, -47.000, 3.000),
    "PURPLE": Pose(460.000, -46.000, -4.000),
}

BLOCK_POSES: Mapping[str, Pose] = {
    "RED": Pose(-47.437, -232.965, -9.174),
    "ORANGE": Pose(48.000, -231.000, 5.000),
    "YELLOW": Pose(144.000, -230.000, 12.000),
    "GREEN": Pose(240.000, -229.000, -7.000),
    "BLUE": Pose(336.000, -228.000, 18.000),
    "PURPLE": Pose(432.000, -227.000, -15.000),
}


class MoveSpecError(ValueError):
    """Raised when a BLOCK:TRAY startup move is invalid."""


def normalize_color(value: str) -> str:
    return value.strip().upper()


def parse_moves(specs: Iterable[str]) -> dict[str, str]:
    """Parse BLOCK_COLOR:TRAY_COLOR specifications."""
    moves: dict[str, str] = {}
    occupied_trays: set[str] = set()

    for raw_spec in specs:
        parts = raw_spec.split(":")
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            raise MoveSpecError(f"移行参数格式错误：{raw_spec!r}；应写成 BLOCK_COLOR:TRAY_COLOR")

        block_color = normalize_color(parts[0])
        tray_color = normalize_color(parts[1])

        if block_color not in COLORS:
            raise MoveSpecError(f"未知物块颜色：{block_color}")
        if tray_color not in COLORS:
            raise MoveSpecError(f"未知托盘颜色：{tray_color}")
        if block_color in moves:
            raise MoveSpecError(f"重复指定物块：{block_color}")
        if tray_color in occupied_trays:
            raise MoveSpecError(f"托盘被重复占用：{tray_color}")

        moves[block_color] = tray_color
        occupied_trays.add(tray_color)

    return moves


class Scene:
    """Immutable synthetic tray/block placement used by all connections."""

    def __init__(self, moves: Mapping[str, str]):
        self.moves = dict(moves)
        self._occupant_by_tray = {tray_color: block_color for block_color, tray_color in self.moves.items()}

    @staticmethod
    def _sorted(poses: Iterable[Pose]) -> tuple[Pose, ...]:
        return tuple(sorted(poses, key=lambda pose: (pose.x, pose.y)))

    def _moved_pose(self, block_color: str, tray_color: str) -> Pose:
        tray_pose = TRAY_POSES[tray_color]
        return Pose(x=tray_pose.x, y=tray_pose.y, angle=BLOCK_POSES[block_color].angle)

    def tray_results(self, color: str) -> tuple[Pose, ...]:
        color = normalize_color(color)
        poses: list[Pose] = []
        occupant = self._occupant_by_tray.get(color)
        if occupant is None:
            poses.append(TRAY_POSES[color])
        elif occupant == color:
            poses.append(self._moved_pose(color, color))
        destination = self.moves.get(color)
        if destination is not None and destination != color:
            poses.append(self._moved_pose(color, destination))
        return self._sorted(poses)

    def block_results(self, color: str) -> tuple[Pose, ...]:
        color = normalize_color(color)
        if color in self.moves:
            return ()
        return (BLOCK_POSES[color],)
