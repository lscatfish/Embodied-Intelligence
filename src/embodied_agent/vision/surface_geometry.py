# SPDX-License-Identifier: Apache-2.0
"""等高任务几何纯层（issue #1813 工包 C）：观察表面词汇、任务几何快照与表面解算数学。

九块等高 H 的任务世界里，方块顶面在哪里只取决于它坐在哪个支撑面上——
源区块顶 = 台面触摸 T + 块高 H；托盘槽面 = 槽底触摸 S；已入槽底层块顶 = S + H；
二层块顶 = S + 2H。本模块把这套「已知支撑面 → 已知接触高度」的几何关系收敛为
冻结构造的 TaskGeometry 快照（任务开始冻结一次，模型/平面指纹变化即失效），
并承载表面层判别（assess_block_surface）、叠放目标组装（stack_target）、
承载足迹包含判定（point_in_convex_polygon）等纯数学。

本层零 I/O、不持任务状态：期望点/已放关系由调用方传入；像素→世界数学经
GlobalCameraModel（camera 模块）单点消费，角度复用 canonical_angle_from_corners
（robot_protocol 底座），顶面规格唯一来源 block_specs.block_edge_m。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from math import hypot, isfinite, sqrt
from typing import Literal

from embodied_agent.camera.model import GlobalCameraModel
from embodied_agent.camera.store import StoredCameraModel
from embodied_agent.robot.placement.math import PickTarget
from embodied_agent.vision.models import BlockObject
from robot_protocol.block_specs import block_edge_m
from robot_protocol.colors import TRAY_COLORS_EN, to_en
from robot_protocol.placement_math import canonical_angle_from_corners, wrap_yaw_deviation_deg
from robot_protocol.pose import RobotPose


class ObservationSurface(StrEnum):
    """任务观察表面（issue #1813）：被检测目标所在面的语义名。

    值即解算平面语义（backend 检测批次的 plane 字段）——接触高度 = 杯尖触到
    该面时的法兰 Z（已含工具长度口径，业务层不得再叠加吸盘长度）。
    """

    SOURCE_BLOCK = "source_block"  # 源区块顶（T + H）
    SLOT = "slot"  # 托盘槽面（S）
    SUPPORT_BLOCK = "support_block"  # 已入槽底层块顶（S + H）
    STACK_TOP = "stack_top"  # 二层块顶（S + 2H）


class GeometryChangedError(RuntimeError):
    """任务几何快照与当前模型/平面存档指纹不符（快照中途换版，issue #1813）。

    模型重标、平面存档重写都会换指纹——冻结的 geometry 即失效，恢复/继续任务
    都必须重新 geometry_snapshot()，禁止跨版本混用解算。
    """


@dataclass(frozen=True)
class TaskGeometry:
    """一次冻结的任务几何：模型快照 + 平面存档 + 指纹（issue #1813）。

    model 口径与 backend 现行检测解算同源（均取自 stored 快照的等效视图，
    含运行时畸变开关语义）——同 geometry 内解算自洽；T/S 来自平面存档
    （PlaneArchives），H = model.anchor_touch_z − T（触摸链差分，锚定台面口径
    2026-09-25：标定块摆在工作台台面上，托盘滑动不入锚定链）。
    """

    model: GlobalCameraModel
    fingerprint: str
    table_touch_z_m: float
    slot_touch_z_m: float
    block_height_m: float

    def contact_z(self, surface: ObservationSurface) -> float:
        """观察表面 → 接触高度（米，杯尖触到该面时的法兰 Z）。

        源区块顶 T+H / 槽面 S / 底层块顶 S+H / 二层块顶 S+2H——等高 H 任务的
        全部已知支撑面高度语义在此单点实现。
        """
        if surface is ObservationSurface.SOURCE_BLOCK:
            return self.table_touch_z_m + self.block_height_m
        if surface is ObservationSurface.SLOT:
            return self.slot_touch_z_m
        if surface is ObservationSurface.SUPPORT_BLOCK:
            return self.slot_touch_z_m + self.block_height_m
        if surface is ObservationSurface.STACK_TOP:
            return self.slot_touch_z_m + 2.0 * self.block_height_m
        raise ValueError(f"未知观察表面: {surface!r}")


def build_task_geometry(stored: StoredCameraModel) -> TaskGeometry:
    """从一次 backend.stored_model() 快照构造任务几何（纯函数，无 I/O）。

    平面存档缺任一项（模块 1 完成、模块 2 未做的窗口期）/ 数值非有限 /
    块高非正（anchor_touch_z 未高于槽底，触摸链数据不自洽）→ ValueError，
    不静默造出错误高度的几何。
    """
    archives = stored.plane_archives
    if archives is None or archives.slot_floor_touch_z is None or archives.table_touch_z is None:
        raise ValueError("平面存档缺失（源区台面或槽底触摸未标定），无法构造任务几何")
    height_m = stored.model.anchor_touch_z - archives.table_touch_z
    values = (archives.table_touch_z, archives.slot_floor_touch_z, height_m)
    if not all(isfinite(value) for value in values):
        raise ValueError("平面存档/块高包含非有限数，无法构造任务几何")
    if height_m <= 0.0:
        raise ValueError(f"块高非正（anchor_touch_z − 台面 = {height_m:.4f}m），触摸链数据不自洽")
    return TaskGeometry(
        model=stored.model,
        fingerprint=stored.fingerprint,
        table_touch_z_m=archives.table_touch_z,
        slot_touch_z_m=archives.slot_floor_touch_z,
        block_height_m=height_m,
    )


@dataclass(frozen=True)
class SurfaceEvidencePolicy:
    """表面层判别工程初值（issue #1813；构造注入，现场经验积累后校准）。

    2026-09-24 实机定标：门限按**实测**重标，不再按几何理想值取。同一块静止
    方块在两个机位下四边边长实测 30.2/29.1/30.1/29.2 与 28.5/29.2/28.6/29.4，
    层判别 RMS 0.52~1.14mm（Δ随块偏离画面中心增大）；而层间区分度只有 9%
    （S 与 S+H 差 29.5mm 高度，同一像素四边形投影边长仅差约 2.6mm）——原
    1mm 闸 + 0.5mm 优势把「放对的块」判成 layer_unresolved（当晚 7 次），
    闸比实测散布还紧即掷硬币。现取值窗口 (1.14, 2.46)：槽面印刷按块顶评估
    RMS 2.46~2.77mm，故 1.8mm 闸两头余量 >50%；优势门 0.44mm 实测最小
    （精拍机位）故取 0.3mm。
    """

    max_edge_error_m: float = 0.0018  # 期望层四边边长 RMS 闸（米）
    min_layer_margin_m: float = 0.0003  # 期望层相对替代层的最小分数优势（米）


@dataclass(frozen=True)
class SurfaceMeasurePolicy:
    """表面测量复检门工程值（issue #1813；构造注入）。

    center_tolerance_m 演变：1mm → 10mm（2026-09-18 现场 5/7 步黄块落点偏差
    2.16mm 触发 halted，放宽吸收放置散布）→ 20mm（2026-09-27 赛前夜用户裁决：
    槽距 85mm 下 20mm 仍不可能把邻槽判对（差 4 倍），10~20mm 带内的落点物理上
    仍基本压在本槽区域内，而实测落点散布 <2mm——10mm 与 20mm 对真实好放置
    都永不触发，差别只在异常检测灵敏度，赛前取「绝不误杀好步」一端）。
    防冒充不靠本门：50mm 先验门（#1889）与已放块 20mm 排除圈各司其职。

    angle_tolerance_deg = 15°（2026-09-24 实机裁决）：原 2° 与位置门不同级，
    当晚 angle_out_of_tolerance 停机多起实测差 2.7~4.2°——同模块角度噪声与
    位置噪声同源（检测角点噪声在短基线上放大），把角门卡在噪声量级上等于
    随机停机。现与位置门同级放宽，歪块只记完成不再当失败。

    footprint_margin_m 演变：1mm → 8mm（2026-09-28 仿真青→紫 3.5mm 误杀）：
    28mm 块叠 30mm 承载完美对中每边仅 1mm 富余，1mm 门 = 中心偏差预算 2mm，
    而承载复测与叠放复检是两次独立测量，2026-09-28 实测相对噪声 3.5mm——
    数学上必然误杀好步。8mm 门 = 偏差预算 9mm：吸收两帧相对噪声 + 实机
    放置散布，仍拦截真半悬空（偏差 ≥10mm，承载覆盖不足 2/3）与落错位
    （≥75mm 邻槽/邻块），与中心门/角度门同取「绝不误杀好步」一端。
    """

    center_tolerance_m: float = 0.02  # 中心误差门（米）
    angle_tolerance_deg: float = 15.0  # 上层块角相对承载块角差门（度，mod 90 语义）
    footprint_margin_m: float = 0.008  # 足迹包含判定的出界容差（米）


@dataclass(frozen=True)
class SurfaceAssessment:
    """单候选的表面层判别结论（issue #1813）。"""

    surface: ObservationSurface  # 期望表面
    status: Literal["confirmed", "layer_unresolved"]  # confirmed = 期望层通过且优于替代层
    edge_error_m: float  # 期望表面投影四边边长 RMS（米）
    alternative_edge_errors_m: dict[str, float]  # 替代表面假设 → 边长 RMS（米）
    angle_deg: float | None  # 期望表面投影下的正方形规范角（canonical_angle_from_corners）
    reason: str = ""


def edge_lengths_m(world_mm: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    """世界四角（顺序连成四边形）的四条边长（米）——边长原语全仓唯一实现。

    层判别 RMS 评分（本模块 _polygon_edge_error_m）与原位检查平均边长比较
    （opencv/origin_inspection）共用本函数，不各自复制四边循环。
    """
    return tuple(  # type: ignore[return-value]
        hypot(world_mm[(index + 1) % 4][0] - world_mm[index][0], world_mm[(index + 1) % 4][1] - world_mm[index][1])
        / 1000.0
        for index in range(4)
    )


def _polygon_edge_error_m(
    corners_px: list[tuple[float, float]],
    *,
    model: GlobalCameraModel,
    capture_pose: RobotPose,
    plane_touch_z: float,
    expected_edge_m: float,
) -> float:
    """像素四角投到指定平面后，四条边长与期望边长的偏差 RMS（米）。"""
    world_mm = model.transform_points(corners_px, capture_pose=capture_pose, plane_touch_z=plane_touch_z)
    errors = [length - expected_edge_m for length in edge_lengths_m(world_mm)]
    return sqrt(sum(error * error for error in errors) / len(errors))


def _alternative_surfaces(surface: ObservationSurface, color_en: str) -> tuple[ObservationSurface, ...]:
    """期望表面的替代层假设（issue #1813 裁决）：

    - 源区候选无层间歧义（只做本色 30/28 尺寸校验）；
    - 底层候选与 SLOT 假设比较（防把槽面印刷当块顶）；青/粉/棕无槽位，
      SLOT 假设的六色 30mm 实体与其本色不匹配，不参与该色的层判别；
    - 二层候选与 SLOT、SUPPORT_BLOCK 假设比较（防把底层块/槽面当二层）。
    """
    if surface is ObservationSurface.SOURCE_BLOCK:
        return ()
    alternatives: list[ObservationSurface] = []
    if surface in (ObservationSurface.SUPPORT_BLOCK, ObservationSurface.STACK_TOP) and color_en in TRAY_COLORS_EN:
        alternatives.append(ObservationSurface.SLOT)
    if surface is ObservationSurface.STACK_TOP:
        alternatives.append(ObservationSurface.SUPPORT_BLOCK)
    return tuple(alternatives)


def _surface_entity_edge_m(surface: ObservationSurface, color_en: str) -> float:
    """表面假设对应的实体顶面边长：槽面印刷恒 30mm（六色槽），块按本色 30/28mm。"""
    if surface is ObservationSurface.SLOT:
        return 0.030
    return block_edge_m(color_en)


def assess_block_surface(
    corners_px: list[tuple[float, float]],
    *,
    color: str,
    capture_pose: RobotPose,
    geometry: TaskGeometry,
    surface: ObservationSurface,
    policy: SurfaceEvidencePolicy | None = None,
) -> SurfaceAssessment:
    """按任务几何评估像素角点是否落在期望表面层（issue #1813）。

    用 geometry.model 在期望表面投影四角，四条边长与实体顶面规格
    （block_edge_m；SLOT 假设 30mm）比较得 RMS 分数；期望层分数过闸且相对
    替代层有明确优势（min_layer_margin）才 confirmed；证据不足返回
    layer_unresolved——不升级成实测高度、不伪造置信度。正方形角度复用
    canonical_angle_from_corners（不复制实现）。
    """
    policy = policy or SurfaceEvidencePolicy()
    color_en = to_en(color)
    contact_z = geometry.contact_z(surface)
    expected_edge_m = _surface_entity_edge_m(surface, color_en)
    edge_error_m = _polygon_edge_error_m(
        corners_px,
        model=geometry.model,
        capture_pose=capture_pose,
        plane_touch_z=contact_z,
        expected_edge_m=expected_edge_m,
    )
    world_mm = geometry.model.transform_points(corners_px, capture_pose=capture_pose, plane_touch_z=contact_z)
    angle_deg = canonical_angle_from_corners(world_mm)
    alternatives: dict[str, float] = {}
    for alternative in _alternative_surfaces(surface, color_en):
        alternatives[alternative.value] = _polygon_edge_error_m(
            corners_px,
            model=geometry.model,
            capture_pose=capture_pose,
            plane_touch_z=geometry.contact_z(alternative),
            expected_edge_m=_surface_entity_edge_m(alternative, color_en),
        )
    within_gate = edge_error_m <= policy.max_edge_error_m
    best_alternative = min(alternatives.values()) if alternatives else None
    margin_ok = best_alternative is None or (best_alternative - edge_error_m) >= policy.min_layer_margin_m
    if within_gate and margin_ok:
        return SurfaceAssessment(
            surface=surface,
            status="confirmed",
            edge_error_m=edge_error_m,
            alternative_edge_errors_m=alternatives,
            angle_deg=angle_deg,
        )
    reason = "期望层边长超门" if not within_gate else "与替代层区分不足"
    return SurfaceAssessment(
        surface=surface,
        status="layer_unresolved",
        edge_error_m=edge_error_m,
        alternative_edge_errors_m=alternatives,
        angle_deg=angle_deg,
        reason=reason,
    )


def stack_target(support: BlockObject, geometry: TaskGeometry, *, press_m: float | None = None) -> PickTarget:
    """叠放目标组装（issue #1813）：z = 承载块顶接触高度 + 块高 − 放置下压量。

    放下时新块底贴承载顶（S+H），杯尖在新块顶（S+2H）——与 build_place_target
    的「槽底 + 块高」同一接触高度口径；下压量同享 config ``place_press_m``
    （None = 不减但组装照常，与 assemble_place_target 的 None 语义一致，由
    吸盘弹性收缩吸收锚定/持块口径差）。support.z 的 1e-9 校验只验证同一确定性
    快照的字段契约（承载观测必须由同一 geometry 的 SUPPORT_BLOCK 表面解算产出），
    不是物理测量误差门。
    """
    expected_z = geometry.contact_z(ObservationSurface.SUPPORT_BLOCK)
    if abs(support.z - expected_z) > 1e-9:
        raise ValueError(
            f"承载观测 z={support.z:.4f} 不是当前几何的底层块顶面（期望 {expected_z:.4f}），"
            "请用同一 geometry 以 SUPPORT_BLOCK 表面重新观测"
        )
    target = support.to_pick_target()
    press = 0.0 if press_m is None else press_m
    return replace(target, z=expected_z + geometry.block_height_m - press)


def point_in_convex_polygon(
    point_xy_m: tuple[float, float],
    polygon_xy_m: tuple[tuple[float, float], ...],
    *,
    margin_m: float = 0.0,
) -> bool:
    """点是否在凸多边形内（含边界；margin_m>0 允许出界容差，米）。

    全仓唯一实现（issue #1813）：按边向量叉积的有向距离判定，顶点序顺/逆时针
    皆可（以首个非零边定向统一符号）；供二层足迹越界校验等消费。
    """
    vertices = list(polygon_xy_m)
    if len(vertices) < 3:
        raise ValueError("凸多边形至少需要 3 个顶点")
    px, py = point_xy_m
    signed_distances = []
    for index in range(len(vertices)):
        x1, y1 = vertices[index]
        x2, y2 = vertices[(index + 1) % len(vertices)]
        edge_len = hypot(x2 - x1, y2 - y1)
        if edge_len < 1e-12:
            raise ValueError("凸多边形顶点重合，无法判定包含关系")
        cross = (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1)
        signed_distances.append(cross / edge_len)
    orientation = next((1 if d > 0 else -1 for d in signed_distances if abs(d) > 1e-12), 1)
    return min(d * orientation for d in signed_distances) >= -margin_m


def project_footprint(
    corners_px: list[tuple[float, float]],
    *,
    capture_pose: RobotPose,
    geometry: TaskGeometry,
    surface: ObservationSurface,
) -> tuple[tuple[float, float], ...]:
    """像素角点 → 指定表面接触高度下的世界 XY 足迹（米）。

    transform_points 的薄包装（mm→m + 输入归一），供承载足迹还原/原位区域
    投影等消费；capture_pose 缺失即抛 ValueError（投影无从进行）。
    """
    if capture_pose is None:
        raise ValueError("capture_pose 未记录，无法投影足迹")
    pixels = [(float(u), float(v)) for u, v in corners_px]
    world_mm = geometry.model.transform_points(
        pixels, capture_pose=capture_pose, plane_touch_z=geometry.contact_z(surface)
    )
    return tuple((x / 1000.0, y / 1000.0) for x, y in world_mm)


@dataclass(frozen=True)
class SurfaceMeasurement:
    """表面测量结构化结果（issue #1813）：复检与原位基准共用的结构化产物。

    与既有 PlacementMeasurement 分立（落槽容差语义 20mm 是旧路径口径），
    不强塞同义字段；selected 与 pixel 同帧同检测一一对齐。
    """

    surface: ObservationSurface
    selected: BlockObject | None  # 最近点块观测（基坐标米）；未检出为 None
    pixel: dict | None  # 与 selected 同帧同检测的像素 dict（含 corners_px）
    image_path: str | None  # 证据帧（含失败帧）
    distance_m: float | None  # selected 中心距期望点（米）
    assessment: SurfaceAssessment | None  # selected 的表面层判别；空检出为 None
    failure: (
        Literal[
            "not_detected",
            "position_out_of_tolerance",
            "angle_out_of_tolerance",
            "out_of_footprint",
        ]
        | None
    )  # ADR 0030：位置门与角度门分立——歪块（角度超门、位置在门内）记完成，
    # 位置超差/足迹越界记 failed 不停机，not_detected 才进携带检查。
    # 层判别（assessment）2026-09-24 起只作诊断证据、不参与失败判定：层间区分度
    # 9% 与实测散布同量级，判不出层不该把放对的块记失败（现场裁决）
    angle_delta_deg: float | None = None  # 上层块角相对承载块角差（承载信息在场时记录）
    # 检出来源标记（issue #1891/#1890）：None = 档案链正常检出；"default_prior" /
    # "profile_prior" = 档案链空检出后经受控回退捞起（默认阈值段 / 档案放宽 aspect
    # 位置先验段）——消费方凭此可追溯证据强度
    fallback: str | None = None


@dataclass(frozen=True)
class SupportFootprint:
    """叠放前确认的承载块顶面足迹（世界 XY 米，凸四边形序）+ 规范角。"""

    corners_xy_m: tuple[tuple[float, float], ...]
    angle_deg: float  # 承载块规范角（[-45°, 45°)）


def support_footprint(measurement: SurfaceMeasurement, *, geometry: TaskGeometry) -> SupportFootprint:
    """底层测量 → 承载足迹（像素角点按 SUPPORT_BLOCK 表面解算，issue #1813）。

    足迹与角度来自叠放前确认的同一次成功测量；失败/非底层测量即 ValueError
    （不得拿未确认的观测当承载契约）。
    """
    if measurement.surface is not ObservationSurface.SUPPORT_BLOCK:
        raise ValueError("承载足迹只接受底层块测量（SUPPORT_BLOCK 表面）")
    if (
        measurement.failure not in (None, "angle_out_of_tolerance")
        or measurement.selected is None
        or measurement.pixel is None
    ):
        # 歪承载（ADR 0030-1：角度超门、位置在门内）合法——足迹角即实测歪角
        raise ValueError("底层测量未成功，无法构造承载足迹")
    corners_xy_m = project_footprint(
        list(measurement.pixel["corners_px"]),
        capture_pose=measurement.selected.capture_pose,
        geometry=geometry,
        surface=ObservationSurface.SUPPORT_BLOCK,
    )
    return SupportFootprint(corners_xy_m=corners_xy_m, angle_deg=measurement.selected.angle)


def stack_angle_delta_deg(block_angle_deg: float, support_angle_deg: float) -> float:
    """上层块角相对承载块角的差（mod 90 折叠语义，issue #1813 复检门）。"""
    return wrap_yaw_deviation_deg(block_angle_deg - support_angle_deg)


@dataclass(frozen=True)
class OriginReference:
    """源区原位基准（issue #1813 勘误定稿）：抓取前成功测量的同一帧证据。

    image_path 直接引用源区测量帧（已含曝光位姿与精拍轮廓，不再另存第二份图）；
    抓取后的原位检查（origin_inspection）用它还原原位区域并与当前帧比对。
    """

    image_path: str
    capture_pose: RobotPose
    color: str  # 中文色名（与 BlockObject.color 同口径）
    center_xy_m: tuple[float, float]
    angle_deg: float
    corners_px: tuple[tuple[float, float], ...]
    geometry_fingerprint: str

    def __log_summary__(self) -> str:
        """日志摘要：颜色/原位中心/规范角完整 + 基准帧与指纹前缀（证据可追溯，issue #1822）。"""
        cx, cy = self.center_xy_m
        return (
            f"{type(self).__name__}({self.color} center=({cx:.4f},{cy:.4f}) "
            f"@{self.angle_deg:+.2f}° 帧={self.image_path or '-'} 指纹={self.geometry_fingerprint[:8]})"
        )


def build_origin_reference(source: SurfaceMeasurement, *, geometry: TaskGeometry) -> OriginReference:
    """源区成功测量 → 原位基准（issue #1813 勘误定稿）。

    只接受 SOURCE_BLOCK 表面的成功测量（源区块顶轮廓 + 曝光位姿同帧保留）；
    失败测量/其他表面即 ValueError——原位基准是叠放恢复链的契约起点，不降级。
    """
    if source.surface is not ObservationSurface.SOURCE_BLOCK:
        raise ValueError("原位基准只接受源区块测量（SOURCE_BLOCK 表面）")
    if source.failure is not None or source.selected is None or source.pixel is None:
        raise ValueError("源区测量未成功，无法构造原位基准")
    selected = source.selected
    if selected.capture_pose is None:
        raise ValueError("源区测量未记录曝光位姿，无法构造原位基准")
    return OriginReference(
        image_path=source.image_path or "",
        capture_pose=selected.capture_pose,
        color=selected.color,
        center_xy_m=(selected.x, selected.y),
        angle_deg=selected.angle,
        corners_px=tuple((float(px[0]), float(px[1])) for px in source.pixel["corners_px"]),
        geometry_fingerprint=geometry.fingerprint,
    )


@dataclass(frozen=True)
class CarriedObservationFrame:
    """携带检查的一帧观察（issue #1813）：已配置源区观察点拍好的帧，不重新采图。

    两个观察点保持同姿态、有横向基线——随工具的候选像素保持不变、台面候选
    按几何模型随相机平移变化，据此区分携带/放下。
    """

    image_path: str
    capture_pose: RobotPose
    waypoint: str


__all__ = [
    "CarriedObservationFrame",
    "GeometryChangedError",
    "ObservationSurface",
    "OriginReference",
    "SupportFootprint",
    "SurfaceAssessment",
    "SurfaceEvidencePolicy",
    "SurfaceMeasurePolicy",
    "SurfaceMeasurement",
    "TaskGeometry",
    "assess_block_surface",
    "build_origin_reference",
    "build_task_geometry",
    "edge_lengths_m",
    "point_in_convex_polygon",
    "project_footprint",
    "stack_angle_delta_deg",
    "stack_target",
    "support_footprint",
]
