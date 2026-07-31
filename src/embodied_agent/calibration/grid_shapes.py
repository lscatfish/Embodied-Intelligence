"""标定网格形状对象体系（issue #127 提取 / issue #128 扩展点）。

形状即对象：每种扫点网格形状一个实现类，注册表按名解析。
扩展 N 点标定 = 新增形状类 + 注册表加一行，会话/路由/前端逻辑零改动。
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class GridShape(ABC):
    """扫点网格形状。中心为观察位，offsets 给出逐点 XY 偏移（米），顺序即扫点顺序。"""

    name: str = ""  # 注册名（API 入参 / 会话序列化）
    label: str = ""  # 中文显示名（日志 / 前端下拉）

    @property
    @abstractmethod
    def total_points(self) -> int:
        """该形状的点数。"""

    @abstractmethod
    def offsets(self, step_m: float) -> list[tuple[float, float]]:
        """逐点 XY 偏移（米）。长度必须等于 total_points。"""


class Grid3x3(GridShape):
    """3×3 九宫格（默认形状）。行优先，中心为观察位。"""

    name = "grid3x3"
    label = "九点"

    @property
    def total_points(self) -> int:
        return 9

    def offsets(self, step_m: float) -> list[tuple[float, float]]:
        return [(col * step_m, row * step_m) for row in (-1, 0, 1) for col in (-1, 0, 1)]


class Ring8(GridShape):
    """3×3 去中心（8 点）。中心就是观察位本身，某些现场中心位标不了时用。"""

    name = "ring8"
    label = "八点去心"

    @property
    def total_points(self) -> int:
        return 8

    def offsets(self, step_m: float) -> list[tuple[float, float]]:
        return [(c * step_m, r * step_m) for r in (-1, 0, 1) for c in (-1, 0, 1) if (r, c) != (0, 0)]


class Cross5(GridShape):
    """十字（5 点）：中心 + 四边中点。减点下限场景（finish 最低 4 点，留 1 点余量）。"""

    name = "cross5"
    label = "十字五点"

    @property
    def total_points(self) -> int:
        return 5

    def offsets(self, step_m: float) -> list[tuple[float, float]]:
        return [(c * step_m, r * step_m) for r in (-1, 0, 1) for c in (-1, 0, 1) if r == 0 or c == 0]


class Grid4x4(GridShape):
    """4×4（16 点）。相邻点间距 = step（与 3×3 同语义），视野大/要更高拟合密度时用。"""

    name = "grid4x4"
    label = "十六点"

    @property
    def total_points(self) -> int:
        return 16

    def offsets(self, step_m: float) -> list[tuple[float, float]]:
        return [(c * step_m, r * step_m) for r in (-1.5, -0.5, 0.5, 1.5) for c in (-1.5, -0.5, 0.5, 1.5)]


GRID_SHAPES: dict[str, GridShape] = {shape.name: shape for shape in (Grid3x3(), Ring8(), Cross5(), Grid4x4())}
DEFAULT_SHAPE = Grid3x3.name


def resolve_shape(name: str) -> GridShape:
    """按名解析形状对象。未知名抛 LookupError（路由/服务层转 400）。"""
    try:
        return GRID_SHAPES[name]
    except KeyError:
        raise LookupError(f"未知网格形状: {name}（可选: {', '.join(sorted(GRID_SHAPES))}）") from None


def shapes_info() -> list[dict]:
    """全部已注册形状的展示信息（前端建层表单下拉：名称/中文标签/点数）。"""
    return [{"name": s.name, "label": s.label, "total_points": s.total_points} for s in GRID_SHAPES.values()]
