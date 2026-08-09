"""place-verify 分组统计与报告渲染（issue #258）：纯计算，零 I/O 零硬件依赖。

每次放置产生一条样本（槽内 into_tray / 空区 onto_source 两方向），
偏差 = 复检实测落点 - 指令落点（世界系，mm）。报告按方向分组：
n、均值向量、均值模、标准差、最大模、逐轮明细。

yaw 口径（issue #260 故障二 + #261 规范角）：执行端引入的块旋转 =
复检视觉角 − 抓取视觉角（同一视觉链、同一规范角约定，帧间偏置相消），
mod 90 折叠到 [-45°,45°)；不再与法兰 rz 跨坐标系直比。

同色多候选消歧（issue #260 故障一）：有预期位置的场景一律
select_nearest_object（离预期最近 + 容差显式报错），拒绝沉默取最大面积。

判定树（issue #258 Further Notes）：
- 槽内 ≈ 空区 → 吸盘/释放通用扰动
- 槽内 ≫ 空区 → 框壁交互
- 均值向量显著非零 → 系统偏置（可补偿）；均值 ≈ 0 散布大 → 随机扰动
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import mean, stdev

DIRECTIONS = ("into_tray", "onto_source")
DIRECTION_LABELS = {"into_tray": "槽内放置（into_tray）", "onto_source": "空区放置（onto_source）"}

# 同色消歧位置容差：实测误检距离 106/164mm 远超此值，正常落点偏差 <2mm 远低此值
DISAMBIGUATE_TOLERANCE_M = 0.02


def wrap_angle_deg(angle: float) -> float:
    """角度差归一化到 [-180, 180)。"""
    return (angle + 180.0) % 360.0 - 180.0


def wrap_square_angle_deg(angle: float) -> float:
    """角度差折叠到正方形对称区间 [-45, 45)。"""
    return (angle + 45.0) % 90.0 - 45.0


def select_nearest_object(
    objects: list, expected_x_m: float, expected_y_m: float, tolerance_m: float = DISAMBIGUATE_TOLERANCE_M
):
    """同色多候选位置先验消歧：取离预期位置最近者，超容差显式报错。

    替代 objects[0]（面积最大）口径——面积排序在同帧多同色候选时不稳定
    （issue #260：红块/红框面积第 7 轮反超，误检 164.6mm）。
    """
    if not objects:
        raise LookupError("候选为空，无法按位置先验消歧")
    nearest = min(objects, key=lambda obj: math.hypot(obj.x - expected_x_m, obj.y - expected_y_m))
    distance = math.hypot(nearest.x - expected_x_m, nearest.y - expected_y_m)
    if distance > tolerance_m:
        raise LookupError(
            f"最近候选距预期 {distance * 1000.0:.1f}mm，超容差 {tolerance_m * 1000.0:.0f}mm（疑似同色干扰误检）"
        )
    return nearest


@dataclass(frozen=True)
class PlaceSample:
    """一次放置的测量样本。status=failed 时实测字段为 None（偏差不可算）；
    失败发生在指令生成前时指令字段亦为 None（只记方向与原因）。"""

    round_index: int
    direction: str  # "into_tray" | "onto_source"
    color: str
    commanded_x_mm: float | None
    commanded_y_mm: float | None
    commanded_yaw_deg: float | None
    commanded_z_mm: float | None
    status: str = "ok"  # "ok" | "failed"
    actual_x_mm: float | None = None
    actual_y_mm: float | None = None
    actual_yaw_deg: float | None = None
    rel_frame_dx_mm: float | None = None  # 块-框相对偏差（into_tray 同帧，消框检测噪声）
    rel_frame_dy_mm: float | None = None
    commanded_pose: dict | None = None  # ΔT_mean 生效后的法兰位姿（compute_place_target 结果）
    recheck_pose: dict | None = None  # 复检拍照位姿
    image: str | None = None  # 复检照片（会话目录内文件名）
    pick_angle_deg: float | None = None  # 抓取时视觉角（规范角口径，yaw 差基准）
    fail_reason: str | None = None

    @property
    def dx_mm(self) -> float | None:
        if self.actual_x_mm is None or self.commanded_x_mm is None:
            return None
        return self.actual_x_mm - self.commanded_x_mm

    @property
    def dy_mm(self) -> float | None:
        if self.actual_y_mm is None or self.commanded_y_mm is None:
            return None
        return self.actual_y_mm - self.commanded_y_mm

    @property
    def deviation_mm(self) -> float | None:
        dx, dy = self.dx_mm, self.dy_mm
        if dx is None or dy is None:
            return None
        return math.hypot(dx, dy)

    @property
    def yaw_diff_deg(self) -> float | None:
        """执行端引入的块旋转 = 复检视觉角 − 抓取视觉角，mod 90 折叠（#260/#261 口径）。"""
        if self.actual_yaw_deg is None or self.pick_angle_deg is None:
            return None
        return wrap_square_angle_deg(self.actual_yaw_deg - self.pick_angle_deg)

    def to_dict(self) -> dict:
        return {
            "round_index": self.round_index,
            "direction": self.direction,
            "color": self.color,
            "commanded": None
            if self.commanded_x_mm is None
            else {
                "x_mm": self.commanded_x_mm,
                "y_mm": self.commanded_y_mm,
                "z_mm": self.commanded_z_mm,
                "yaw_deg": self.commanded_yaw_deg,
            },
            "actual": None
            if self.actual_x_mm is None
            else {"x_mm": self.actual_x_mm, "y_mm": self.actual_y_mm, "yaw_deg": self.actual_yaw_deg},
            "deviation": None
            if self.deviation_mm is None
            else {
                "dx_mm": self.dx_mm,
                "dy_mm": self.dy_mm,
                "magnitude_mm": self.deviation_mm,
                "yaw_diff_deg": self.yaw_diff_deg,
            },
            "rel_frame": None
            if self.rel_frame_dx_mm is None
            else {"dx_mm": self.rel_frame_dx_mm, "dy_mm": self.rel_frame_dy_mm},
            "commanded_pose": self.commanded_pose,
            "recheck_pose": self.recheck_pose,
            "image": self.image,
            "pick_angle_deg": self.pick_angle_deg,
            "status": self.status,
            "fail_reason": self.fail_reason,
        }


@dataclass(frozen=True)
class GroupStats:
    """单方向（槽内/空区）的偏差统计。n=0 时统计量为 None。"""

    direction: str
    n: int
    mean_dx_mm: float | None
    mean_dy_mm: float | None
    mean_dev_mm: float | None
    std_dx_mm: float | None
    std_dy_mm: float | None
    std_dev_mm: float | None
    max_dev_mm: float | None
    mean_abs_yaw_diff_deg: float | None
    max_abs_yaw_diff_deg: float | None

    def to_dict(self) -> dict:
        return {
            key: getattr(self, key)
            for key in (
                "direction",
                "n",
                "mean_dx_mm",
                "mean_dy_mm",
                "mean_dev_mm",
                "std_dx_mm",
                "std_dy_mm",
                "std_dev_mm",
                "max_dev_mm",
                "mean_abs_yaw_diff_deg",
                "max_abs_yaw_diff_deg",
            )
        }


def _std(values: list[float]) -> float | None:
    if not values:
        return None
    return stdev(values) if len(values) >= 2 else 0.0


def summarize(samples: list[PlaceSample], directions: tuple[str, ...] = DIRECTIONS) -> dict[str, GroupStats]:
    """按方向分组统计有效样本（status=ok）。"""
    groups: dict[str, GroupStats] = {}
    for direction in directions:
        own = [s for s in samples if s.direction == direction and s.status == "ok"]
        dxs = [s.dx_mm for s in own]
        dys = [s.dy_mm for s in own]
        devs = [s.deviation_mm for s in own]
        yaws = [abs(s.yaw_diff_deg) for s in own if s.yaw_diff_deg is not None]
        groups[direction] = GroupStats(
            direction=direction,
            n=len(own),
            mean_dx_mm=mean(dxs) if dxs else None,
            mean_dy_mm=mean(dys) if dys else None,
            mean_dev_mm=mean(devs) if devs else None,
            std_dx_mm=_std(dxs),
            std_dy_mm=_std(dys),
            std_dev_mm=_std(devs),
            max_dev_mm=max(devs) if devs else None,
            mean_abs_yaw_diff_deg=mean(yaws) if yaws else None,
            max_abs_yaw_diff_deg=max(yaws) if yaws else None,
        )
    return groups


def _fmt(value: float | None, digits: int = 3) -> str:
    return "-" if value is None else f"{value:.{digits}f}"


def render_report(samples: list[PlaceSample], *, meta: dict | None = None) -> str:
    """渲染中文分组统计报告（落盘 report.txt / 终端展示共用）。"""
    meta = meta or {}
    groups = summarize(samples)
    lines = ["放置后复检测量报告（place-verify）", "=" * 40]
    if meta:
        lines.append(
            f"块色 {meta.get('block_color')} → 托盘色 {meta.get('tray_color')} | "
            f"计划轮数 {meta.get('rounds')} | 完成样本 {sum(1 for s in samples if s.status == 'ok')}"
        )
        lines.append("")
    for direction in DIRECTIONS:
        stats = groups[direction]
        lines.append(f"{DIRECTION_LABELS[direction]}: n={stats.n}")
        if stats.n:
            lines.append(f"  均值向量: ({_fmt(stats.mean_dx_mm)}, {_fmt(stats.mean_dy_mm)}) mm")
            lines.append(
                f"  偏差模: 均值 {_fmt(stats.mean_dev_mm)}mm / 最大 {_fmt(stats.max_dev_mm)}mm / "
                f"标准差 {_fmt(stats.std_dev_mm)}mm"
            )
            lines.append(f"  分轴标准差: dx {_fmt(stats.std_dx_mm)}mm / dy {_fmt(stats.std_dy_mm)}mm")
            lines.append(
                f"  yaw 差（复检−抓取 mod 90°）绝对值: 均值 {_fmt(stats.mean_abs_yaw_diff_deg, 2)}° / "
                f"最大 {_fmt(stats.max_abs_yaw_diff_deg, 2)}°"
            )
        own = [s for s in samples if s.direction == direction]
        if own:
            lines.append("  逐轮明细:")
            for sample in own:
                if sample.status != "ok":
                    lines.append(f"    轮{sample.round_index}: failed（{sample.fail_reason}）")
                    continue
                rel = ""
                if sample.rel_frame_dx_mm is not None:
                    rel = f" 块-框=({sample.rel_frame_dx_mm:+.3f},{sample.rel_frame_dy_mm:+.3f})mm"
                yaw_text = f"yaw差={sample.yaw_diff_deg:+.2f}°" if sample.yaw_diff_deg is not None else "yaw差=-"
                lines.append(
                    f"    轮{sample.round_index}: 指令=({sample.commanded_x_mm:.2f},{sample.commanded_y_mm:.2f})mm "
                    f"实测=({sample.actual_x_mm:.2f},{sample.actual_y_mm:.2f})mm "
                    f"偏差=({sample.dx_mm:+.3f},{sample.dy_mm:+.3f})mm 模={sample.deviation_mm:.3f}mm "
                    f"{yaw_text}{rel}"
                )
        lines.append("")
    failed = [s for s in samples if s.status != "ok"]
    if failed:
        lines.append(f"失败样本 {len(failed)} 条：")
        for sample in failed:
            lines.append(f"  轮{sample.round_index} {sample.direction}: {sample.fail_reason}")
        lines.append("")
    lines.append("判定树：槽内≈空区 → 吸盘/释放通用扰动；槽内≫空区 → 框壁交互；均值向量显著非零 → 系统偏置可补偿。")
    return "\n".join(lines)


__all__ = [
    "DIRECTIONS",
    "DIRECTION_LABELS",
    "DISAMBIGUATE_TOLERANCE_M",
    "GroupStats",
    "PlaceSample",
    "render_report",
    "select_nearest_object",
    "summarize",
    "wrap_angle_deg",
    "wrap_square_angle_deg",
]
