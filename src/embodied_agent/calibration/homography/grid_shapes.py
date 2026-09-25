# SPDX-License-Identifier: Apache-2.0
"""标定网格形状对象体系（issue #127 提取 / issue #128 扩展点；#670 期 2 双步长 + 参数化名）。

形状即对象：每种扫点网格形状一个实现类，注册表按名解析。
扩展 N 点标定 = 新增形状类 + 注册表加一行，会话/路由/前端逻辑零改动。

issue #670 期 2：offsets 接受 X/Y 双步长（可变长宽比铺满视野）；resolve_shape
支持参数化名 ``grid{cols}x{rows}``（2≤cols,rows≤6）——前端「自定义行×列」直接
拼名传入，无需逐个注册。

issue #1820：标定选项只保留每档 ≥8 点的形状（8 = 全局相机模型流程每档训练保
MIN_POINTS_PER_TIER + 分层留出 ≥2，见 camera/model.py 留出性校验）——cross5（5 点）
删出注册表，参数化网格 cols×rows < 8 在 resolve_shape 即拒，避免用户选低点数
网格走完整流程才被 finish 拒收。

对角点契约（issue #1295）：homography 流程要求形状有对角点（`diagonal_corners`/
`has_diagonal_corners`——角点推导唯一声明地，角点实拍验证依赖对角点取各轴最坏
位移，start 闸拦截）；plane 流程不要求。
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod

# 参数化网格名的合法范围（2/6 是命名语法边界；grid6x6 上限防超时）。参数化网格
# 另行要求 cols×rows ≥ MIN_SHAPE_POINTS（issue #1820 标定选项只保留 ≥8 点形状）。
PARAMETRIC_MIN = 2
PARAMETRIC_MAX = 6
# 标定选项点数下限（issue #1820）：8 = 全局相机模型流程每档训练保
# MIN_POINTS_PER_TIER(6) + 分层留出 ≥2（camera/model.py 留出性校验，每档 <8 点
# 整场扫完也无法通过 finish 有效焦距估计闸）。
MIN_SHAPE_POINTS = 8
_PARAMETRIC_RE = re.compile(r"^grid(\d+)x(\d+)$")


class GridShape(ABC):
    """扫点网格形状。中心为观察位，offsets 给出逐点 XY 偏移（米），顺序即扫点顺序。"""

    name: str = ""  # 注册名（API 入参 / 会话序列化）
    label: str = ""  # 中文显示名（日志 / 前端下拉）

    @property
    @abstractmethod
    def total_points(self) -> int:
        """该形状的点数。"""

    @abstractmethod
    def offsets(self, step_x_m: float, step_y_m: float) -> list[tuple[float, float]]:
        """逐点 XY 偏移（米，X/Y 步长可不同——issue #670 期 2 可变长宽比）。

        长度必须等于 total_points。等步长（step_x_m == step_y_m）行为与旧版
        单步长签名完全一致。
        """

    def max_indices(self) -> tuple[float, float]:
        """最大 |列/行序号|（步长反算与角点验证的极端点推导共用单点，issue #771/#773）。"""
        unit_offsets = self.offsets(1.0, 1.0)
        return (max(abs(dx) for dx, _ in unit_offsets), max(abs(dy) for _, dy in unit_offsets))

    def diagonal_corners(self) -> list[tuple[float, float]]:
        """对角点坐标（|dx|、|dy| 同时到各轴极值的点，issue #1295）。

        homography 角点实拍验证逐角点移机使用；角点推导唯一声明地，
        ``has_diagonal_corners`` 与 scanner._fit_steps_to_frame 共用本方法。
        """
        max_index_x, max_index_y = self.max_indices()
        return [(dx, dy) for dx, dy in self.offsets(1.0, 1.0) if abs(dx) == max_index_x and abs(dy) == max_index_y]

    def has_diagonal_corners(self) -> bool:
        """是否存在对角点（issue #1295）。

        homography 流程的角点实拍验证依赖对角点取各轴最坏位移（start 闸消费本谓词，
        scanner 消费 ``diagonal_corners``）；plane 流程不消费。
        """
        return bool(self.diagonal_corners())


class Grid3x3(GridShape):
    """3×3 九宫格（默认形状）。行优先蛇形（奇偶行换向，2026-09-25 现场裁决——
    省去每行结束的全行宽回跳空行程），中心为观察位。"""

    name = "grid3x3"
    label = "九点"

    @property
    def total_points(self) -> int:
        return 9

    def offsets(self, step_x_m: float, step_y_m: float) -> list[tuple[float, float]]:
        points = []
        for row_index, row in enumerate((-1, 0, 1)):
            cols = (-1, 0, 1) if row_index % 2 == 0 else (1, 0, -1)
            points.extend((col * step_x_m, row * step_y_m) for col in cols)
        return points


class Ring8(GridShape):
    """3×3 去中心（8 点）。中心就是观察位本身，某些现场中心位标不了时用。
    行优先蛇形（同 Grid3x3 换向规则）。"""

    name = "ring8"
    label = "八点去心"

    @property
    def total_points(self) -> int:
        return 8

    def offsets(self, step_x_m: float, step_y_m: float) -> list[tuple[float, float]]:
        points = []
        for row_index, row in enumerate((-1, 0, 1)):
            cols = (-1, 0, 1) if row_index % 2 == 0 else (1, 0, -1)
            points.extend((c * step_x_m, row * step_y_m) for c in cols if (row, c) != (0, 0))
        return points


class Grid4x4(GridShape):
    """4×4（16 点）。相邻点间距 = step（与 3×3 同语义），视野大/要更高拟合密度时用。
    行优先蛇形（同 Grid3x3 换向规则）。"""

    name = "grid4x4"
    label = "十六点"

    @property
    def total_points(self) -> int:
        return 16

    def offsets(self, step_x_m: float, step_y_m: float) -> list[tuple[float, float]]:
        points = []
        for row_index, row in enumerate((-1.5, -0.5, 0.5, 1.5)):
            cols = (-1.5, -0.5, 0.5, 1.5) if row_index % 2 == 0 else (1.5, 0.5, -0.5, -1.5)
            points.extend((c * step_x_m, row * step_y_m) for c in cols)
        return points


class ParametricGrid(GridShape):
    """参数化矩形网格 ``grid{cols}x{rows}``（issue #670 期 2）：行优先、中心为基准位。

    偶数边长时中心落在四格交界（无中心点），与 grid4x4 同布局语义。
    """

    def __init__(self, cols: int, rows: int):
        self._cols = cols
        self._rows = rows
        self.name = f"grid{cols}x{rows}"
        self.label = f"{cols}×{rows} 网格"

    @property
    def cols(self) -> int:
        return self._cols

    @property
    def rows(self) -> int:
        return self._rows

    @property
    def total_points(self) -> int:
        return self._cols * self._rows

    def offsets(self, step_x_m: float, step_y_m: float) -> list[tuple[float, float]]:
        cols = [c - (self._cols - 1) / 2.0 for c in range(self._cols)]
        rows = [r - (self._rows - 1) / 2.0 for r in range(self._rows)]
        points = []
        for row_index, r in enumerate(rows):
            row_cols = cols if row_index % 2 == 0 else list(reversed(cols))
            points.extend((c * step_x_m, r * step_y_m) for c in row_cols)
        return points


GRID_SHAPES: dict[str, GridShape] = {shape.name: shape for shape in (Grid3x3(), Ring8(), Grid4x4())}
DEFAULT_SHAPE = Grid3x3.name


def resolve_shape(name: str) -> GridShape:
    """按名解析形状对象（具名注册表 → 参数化 ``grid{cols}x{rows}`` 动态生成）。

    未知名/参数越界/每档点数低于 MIN_SHAPE_POINTS 抛 LookupError（路由/服务层转 400）。
    """
    shape = GRID_SHAPES.get(name)
    if shape is not None:
        return shape
    match = _PARAMETRIC_RE.match(name)
    if match:
        cols, rows = int(match.group(1)), int(match.group(2))
        if PARAMETRIC_MIN <= cols <= PARAMETRIC_MAX and PARAMETRIC_MIN <= rows <= PARAMETRIC_MAX:
            if cols * rows >= MIN_SHAPE_POINTS:
                return ParametricGrid(cols, rows)
            raise LookupError(
                f"参数化网格每档 {cols * rows} 点，低于标定选项下限 {MIN_SHAPE_POINTS} 点"
                f"（issue #1820 只保留每档 ≥{MIN_SHAPE_POINTS} 点的形状）: {name}"
            )
        raise LookupError(f"参数化网格形状行列须在 {PARAMETRIC_MIN}~{PARAMETRIC_MAX} 内: {name}（issue #670 期 2）")
    raise LookupError(f"未知网格形状: {name}（可选: {', '.join(sorted(GRID_SHAPES))} 或 grid{{列}}x{{行}}）")


def shapes_info() -> list[dict]:
    """全部已注册形状的展示信息（前端建层表单下拉：名称/中文标签/点数）。"""
    return [{"name": s.name, "label": s.label, "total_points": s.total_points} for s in GRID_SHAPES.values()]
