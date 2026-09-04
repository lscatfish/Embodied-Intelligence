# SPDX-License-Identifier: Apache-2.0
"""TrayLineDetector L0/L3 测试（issue #1333 方案 §5 + grilling 3/7 决议 3）。

合成图 oracle（L0，主断言层）：cv2 程序绘制多层同心黑色方框 + 同位色块
ColorCandidate，断言中心像素/方向/层数/间距证据与线证据三词表
（closed/partial_line/line_gap，#1378 语义分层）——独立 oracle，
不复刻生产管线。实体照片冒烟（L3，探索性）：四张 pack4 真机照片输出
统计报告（六色候选/槽线候选/匹配率/平均质量/线证据分布），只断结构合法
与宽松下限——黑框线阈值未经实体数据校准（#1333 黑框线评估纪律，生产闸值
待 #1351 实测），不锁精确数量与数值。

融合层单测：模块级公开纯函数 `fuse_tray_slots`（生产匹配/透传数学唯一
实现，与 select_candidates 同手法——公开接口直接 import，测试不复制
规则也不触私有），验证线证据标签透传与槽候选不丢弃语义。
"""

from __future__ import annotations

import math
from collections import Counter
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

# tests/embodied_agent/vision 同目录测试设施（prepend import 模式）
from color_testkit import EN_BLUE, EN_GREEN, EN_ORANGE, EN_PURPLE, EN_RED, EN_YELLOW  # noqa: E402

from embodied_agent.vision.models import ColorCandidate, TraySlotObservation  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402
from embodied_agent.vision.opencv.tray_lines import (  # noqa: E402
    _OVERRIDABLE_PARAMS,
    OCCLUSION_EVIDENCE_VOCABULARY,
    SlotLineCandidate,
    TrayLineDetector,
)
from embodied_agent.vision.service import fuse_tray_slots  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402

# 线证据词表 = 生产单点常量 OCCLUSION_EVIDENCE_VOCABULARY（#1378 语义分层，
# 语义见 tray_lines.py 模块 docstring；block_occluded 归评估层，检测层禁用）


# 融合层最小鸭子类型模型：只实现像素→世界解算 transform
# （fuse_tray_slots 只消费该方法，本测试不测解算几何）
class _FakeTransformModel:
    def transform(self, x_px: float, y_px: float, *, capture_pose, plane_touch_z: float) -> tuple[float, float]:
        return (x_px, y_px)


_FUSE_POSE = RobotPose(x=0.0, y=0.0, z=0.0, qw=1.0)

# ---- 合成图 oracle 辅助 ------------------------------------------------

_SLOT_CENTER = (320.0, 240.0)
_LAYER_HALFS = (50, 65, 80)  # 三层同心框半宽（外→内间距各 30px，画序无关）
_BLOCK_HALF = 35


def _rot_square(center: tuple[float, float], half: float, angle_deg: float) -> list[tuple[float, float]]:
    """旋转正方形四角（图像系，x 右 y 下）。"""
    t = math.radians(angle_deg)
    c, s = math.cos(t), math.sin(t)
    return [
        (center[0] + x * c - y * s, center[1] + x * s + y * c)
        for x, y in ((-half, -half), (half, -half), (half, half), (-half, half))
    ]


def _make_synthetic(
    angle_deg: float,
    notch: tuple[float, str, float] | None = None,
    erase: tuple[float, str] | None = None,
) -> tuple[np.ndarray, ColorCandidate]:
    """白底 + 三层同心黑框（线宽 4）+ 中央红色块，返回图与同位 ColorCandidate。

    notch：(层半宽, 边方位, 缺口占边长比例)——该边中段挖白（部分遮挡）；
    erase：(层半宽, 边方位)——整条边挖白（断裂/缺边）。
    """
    img = np.full((480, 640, 3), 255, np.uint8)
    for half in _LAYER_HALFS:
        cv2.polylines(img, [np.int32(_rot_square(_SLOT_CENTER, half, angle_deg))], True, (0, 0, 0), 4)
    block = _rot_square(_SLOT_CENTER, _BLOCK_HALF, angle_deg)
    cv2.fillPoly(img, [np.int32(block)], (40, 40, 200))
    cx, cy = _SLOT_CENTER
    for spec in (notch, erase):
        if spec is None:
            continue
        half, side, frac = spec if len(spec) == 3 else (*spec, 1.0)
        span = half * frac
        if side == "top":
            cv2.rectangle(
                img, (int(cx - span), int(cy - half - 8)), (int(cx + span), int(cy - half + 8)), (255, 255, 255), -1
            )
        elif side == "bottom":
            cv2.rectangle(
                img, (int(cx - span), int(cy + half - 8)), (int(cx + span), int(cy + half + 8)), (255, 255, 255), -1
            )
        elif side == "left":
            cv2.rectangle(
                img, (int(cx - half - 8), int(cy - span)), (int(cx - half + 8), int(cy + span)), (255, 255, 255), -1
            )
        else:
            cv2.rectangle(
                img, (int(cx + half - 8), int(cy - span)), (int(cx + half + 8), int(cy + span)), (255, 255, 255), -1
            )
    cand = ColorCandidate(
        color="RED",
        center_px=_SLOT_CENTER,
        corners_px=tuple(block),
        area_px=float(2 * _BLOCK_HALF) ** 2,
        angle_deg=float(angle_deg),
        quality=1.0,
    )
    return img, cand


def _angle_err_90(actual: float, expected: float) -> float:
    """mod 90 规范角差（方框 90° 对称）。"""
    diff = abs(actual - expected) % 90.0
    return min(diff, 90.0 - diff)


def _detect_synthetic(angle_deg: float, **kwargs) -> list[SlotLineCandidate]:
    img, cand = _make_synthetic(angle_deg, **kwargs)
    return TrayLineDetector().detect_tray_line_candidates(img, [cand])


def _assert_vocab(cand: SlotLineCandidate) -> None:
    """词表合规：线证据只允许三词（block_occluded 归评估层，检测层禁用）。"""
    assert cand.occlusion_evidence in OCCLUSION_EVIDENCE_VOCABULARY, (
        f"occlusion_evidence {cand.occlusion_evidence!r} 不在三词表 {OCCLUSION_EVIDENCE_VOCABULARY}"
    )


# ---- 合成图 oracle（L0 主断言层）---------------------------------------


def test_synthetic_orthogonal_full_frame():
    results = _detect_synthetic(0.0)
    assert len(results) == 1
    cand = results[0]
    _assert_vocab(cand)
    assert math.hypot(cand.center_px[0] - _SLOT_CENTER[0], cand.center_px[1] - _SLOT_CENTER[1]) <= 5.0
    assert _angle_err_90(cand.angle_deg, 0.0) <= 2.0
    assert cand.layer_count == 3
    assert cand.occlusion_evidence == "closed"
    assert 0.5 <= cand.line_quality <= 1.0
    assert len(cand.spacing_px) == 2
    assert all(abs(s - 30.0) <= 4.0 for s in cand.spacing_px)  # 层全宽差 = 2×15px


def test_synthetic_rotated_15deg():
    results = _detect_synthetic(15.0)
    assert len(results) == 1
    cand = results[0]
    _assert_vocab(cand)
    assert math.hypot(cand.center_px[0] - _SLOT_CENTER[0], cand.center_px[1] - _SLOT_CENTER[1]) <= 5.0
    assert _angle_err_90(cand.angle_deg, 15.0) <= 2.0
    assert cand.layer_count == 3
    assert cand.occlusion_evidence == "closed"
    assert 0.5 <= cand.line_quality <= 1.0


def test_synthetic_partial_notch_lowers_quality():
    full = _detect_synthetic(0.0)[0]
    results = _detect_synthetic(0.0, notch=(80.0, "top", 0.5))
    assert len(results) == 1
    cand = results[0]
    _assert_vocab(cand)
    # 缺口不构成否决：边仍在、层数不变，质量下降且记为层间断线缺口（line_gap）
    assert cand.layer_count == 3
    assert cand.line_quality < full.line_quality
    assert cand.occlusion_evidence == "line_gap"
    assert math.hypot(cand.center_px[0] - _SLOT_CENTER[0], cand.center_px[1] - _SLOT_CENTER[1]) <= 5.0


def test_synthetic_erased_edge_reports_occlusion():
    full = _detect_synthetic(0.0)[0]
    results = _detect_synthetic(0.0, erase=(80.0, "top"))
    assert len(results) == 1
    cand = results[0]
    _assert_vocab(cand)
    assert cand.layer_count == 2  # 最外层单边缺失，完整层少一层
    assert cand.line_quality < full.line_quality
    # 整边擦除 = 悬空边 → partial_line（与 line_gap 语义不可颠倒）
    assert cand.occlusion_evidence == "partial_line"


def test_synthetic_no_candidates_returns_empty():
    """无线证据的邻域静默跳过（空 ROI 语义），不产出候选也不报错。"""
    img = np.full((480, 640, 3), 255, np.uint8)
    corners = tuple(_rot_square(_SLOT_CENTER, _BLOCK_HALF, 0.0))
    cand = ColorCandidate(
        color="RED", center_px=_SLOT_CENTER, corners_px=corners, area_px=4900.0, angle_deg=0.0, quality=1.0
    )
    assert TrayLineDetector().detect_tray_line_candidates(img, [cand]) == []


def test_synthetic_dedup_overlapping_rois():
    """同位双候选（如物块叠槽同色双检）各自 ROI 检出同一框线，去重为单候选。"""
    img, cand = _make_synthetic(0.0)
    twin = ColorCandidate(
        color="RED",
        center_px=(cand.center_px[0] + 4.0, cand.center_px[1] + 3.0),
        corners_px=tuple((x + 4.0, y + 3.0) for x, y in cand.corners_px),
        area_px=cand.area_px,
        angle_deg=cand.angle_deg,
        quality=0.9,
    )
    results = TrayLineDetector().detect_tray_line_candidates(img, [cand, twin])
    assert len(results) == 1
    _assert_vocab(results[0])


# ---- 参数注入缝（#1378）-------------------------------------------------


def test_constructor_overrides_pipeline_params():
    """参数注入缝：白名单常量键生效（实例属性优先于类属性），默认构造不变。"""
    default = TrayLineDetector()
    injected = TrayLineDetector(ROI_EXPAND_RATIO=1.5, HOUGH_THRESHOLD=25)
    assert TrayLineDetector.ROI_EXPAND_RATIO == 2.2  # 类属性本身不变
    assert default.ROI_EXPAND_RATIO == 2.2
    assert injected.ROI_EXPAND_RATIO == 1.5
    assert injected.HOUGH_THRESHOLD == 25
    assert injected.HOUGH_MAX_GAP == default.HOUGH_MAX_GAP  # 未注入键回退类属性


def test_constructor_override_changes_detection_behavior():
    """注入 MIN_EDGE_COVERAGE 应改变检测行为：完整框在超阈下记为 line_gap。"""
    img, cand = _make_synthetic(0.0)
    assert TrayLineDetector().detect_tray_line_candidates(img, [cand])[0].occlusion_evidence == "closed"
    injected = TrayLineDetector(MIN_EDGE_COVERAGE=1.01).detect_tray_line_candidates(img, [cand])
    assert len(injected) == 1
    assert injected[0].occlusion_evidence == "line_gap"


def test_constructor_rejects_unknown_override():
    """未知键/非白名单键（如方法名）抛 TypeError，不静默忽略。"""
    with pytest.raises(TypeError, match="不在白名单"):
        TrayLineDetector(UNKNOWN_KEY=1.0)
    with pytest.raises(TypeError, match="不在白名单"):
        TrayLineDetector(detect_tray_line_candidates=None)


def test_override_whitelist_matches_current_pipeline_constants():
    """显式白名单防漂移（#1385-1 评审 S-6）：``_OVERRIDABLE_PARAMS`` 恰等于
    当前类可覆盖大写常量集——新增/删除可调参数未同步登记白名单即红，
    防未来大写类常量静默扩权。"""
    assert _OVERRIDABLE_PARAMS == {name for name in vars(TrayLineDetector) if name.isupper()}


# ---- 融合层（vision/service.py::fuse_tray_slots，#1378）-----------------


def _color_cand(color: str, center_px: tuple[float, float]) -> ColorCandidate:
    cx, cy = center_px
    return ColorCandidate(
        color=color,
        center_px=center_px,
        corners_px=((cx - 30.0, cy - 30.0), (cx + 30.0, cy - 30.0), (cx + 30.0, cy + 30.0), (cx - 30.0, cy + 30.0)),
        area_px=3600.0,
        angle_deg=0.0,
        quality=1.0,
    )


def _line_cand(center_px: tuple[float, float], *, quality: float, occlusion: str) -> SlotLineCandidate:
    return SlotLineCandidate(
        center_px=center_px,
        angle_deg=1.0,
        line_quality=quality,
        layer_count=2,
        spacing_px=(30.0,),
        occlusion_evidence=occlusion,
        evidence=(),
    )


def test_fuse_tray_slots_propagates_line_evidence():
    """部分线候选融合：source=direct_line、线证据/质量透传、槽候选不丢弃。

    融合语义（#1378）：黑框线是辅助证据——partial_line 槽线只降质量并记录
    证据，不否决槽候选；输出槽观测数量与颜色候选数一致（保序不丢弃）。
    """
    matched_cand = _color_cand("RED", (320.0, 240.0))
    unmatched_cand = _color_cand("ORANGE", (900.0, 700.0))  # 远离任何槽线 → direct_color
    line = _line_cand((322.0, 242.0), quality=0.78, occlusion="partial_line")
    slots: tuple[TraySlotObservation, ...] = fuse_tray_slots(
        [matched_cand, unmatched_cand], [line], _FUSE_POSE, _FakeTransformModel(), 0.0
    )
    assert len(slots) == 2  # 槽候选不丢弃：数量与颜色候选一致
    matched, unmatched = slots
    assert matched.source == "direct_line"
    assert matched.line_quality == 0.78  # 线质量透传（较低质量仍保留候选）
    assert matched.occlusion_evidence == "partial_line"
    assert matched.evidence_ids == ("tray_line:0.78:partial_line",)
    assert unmatched.source == "direct_color"
    assert unmatched.line_quality is None
    assert unmatched.occlusion_evidence is None
    assert unmatched.evidence_ids == ()


def test_fuse_tray_slots_tag_vocab_propagates():
    """线证据标签由槽线三词表透传：line_gap/closed 各自进 evidence_ids 标签。"""
    cands = [_color_cand("GREEN", (100.0, 100.0)), _color_cand("BLUE", (400.0, 100.0))]
    lines = [
        _line_cand((101.0, 101.0), quality=0.55, occlusion="line_gap"),
        _line_cand((402.0, 102.0), quality=0.90, occlusion="closed"),
    ]
    slots = fuse_tray_slots(cands, lines, _FUSE_POSE, _FakeTransformModel(), 0.0)
    assert [s.evidence_ids for s in slots] == [
        ("tray_line:0.55:line_gap",),
        ("tray_line:0.90:closed",),
    ]
    assert [s.occlusion_evidence for s in slots] == ["line_gap", "closed"]


# ---- 实体照片统计报告（L3，#1378：结构合法 + 宽松下限 + 统计数值）--------

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PACK4 = _REPO_ROOT / "tests/embodied_agent/data/pack4_task2"
_PHOTOS_DIR = _PACK4 / "photos"
_PROFILE_DIR = _PACK4 / "calibration/colors"
_ALL_EMPTY_PHOTO = "00_20260801114024511.jpg"  # 六槽全空（#1333 实体照片基线）
_PHOTOS = (
    _ALL_EMPTY_PHOTO,
    "00_20260801114149540.jpg",
    "00_20260801114307385.jpg",
    "00_20260801114326122.jpg",
)

# skipif 登记（#686 数据集类，同 test_pool_regression 口径）：守卫条件 = pack4
# 照片 + 颜色档案存在；依赖资源 = tests/embodied_agent/data/pack4_task2
# （photos + calibration/colors，git 跟踪）。数据集退役时本节同批删除。
requires_pack4 = pytest.mark.skipif(
    not (_PHOTOS_DIR / _ALL_EMPTY_PHOTO).exists() or not (_PROFILE_DIR / f"{TARGET_AREA_OBS}.json").exists(),
    reason="pack4 测试数据缺失",
)

_SIX_COLORS = (EN_BLUE, EN_GREEN, EN_ORANGE, EN_PURPLE, EN_RED, EN_YELLOW)


@pytest.fixture(scope="module")
def photo_results() -> dict[str, dict]:
    """四张照片的统计报告（module 级只算一遍）。

    每张照片统计：六色候选检出数、槽线候选数、direct_line 匹配数/匹配率
    （经 `fuse_tray_slots` 生产融合数学，测试不复制规则）、
    平均 line_quality、occlusion_evidence 分布，同时保留槽线候选列表供
    结构断言。匹配率的 model 用最小鸭子类型（transform 恒等，不影响匹配）。
    """
    store = ColorProfileStore(base_dir=_PROFILE_DIR)
    profiles = {c: store.profile_for(TARGET_AREA_OBS, c) for c in _SIX_COLORS}
    detector = ColorDetector()
    out: dict[str, dict] = {}
    for name in _PHOTOS:
        img = cv2.imread(str(_PHOTOS_DIR / name))
        assert img is not None, name
        raw = detector.detect_all(img, sorted(profiles), profiles)
        color_cands = [d for dets in raw.values() for d in dets]
        lines = TrayLineDetector().detect_tray_line_candidates(img, color_cands)
        slots = fuse_tray_slots(color_cands, list(lines), _FUSE_POSE, _FakeTransformModel(), 0.0)
        direct_line = sum(1 for slot in slots if slot.source == "direct_line")
        out[name] = {
            "color_count": len(color_cands),
            "line_candidates": lines,
            "line_count": len(lines),
            "slots": slots,
            "direct_line": direct_line,
            "match_rate": direct_line / len(slots) if slots else 0.0,
            "avg_line_quality": sum(c.line_quality for c in lines) / len(lines) if lines else 0.0,
            "occlusion_dist": dict(Counter(c.occlusion_evidence for c in lines)),
        }
    return out


def _format_stats(stats: dict) -> str:
    return (
        f"颜色候选={stats['color_count']} 槽线候选={stats['line_count']} "
        f"direct_line={stats['direct_line']}/{len(stats['slots'])} "
        f"匹配率={stats['match_rate']:.2f} 平均line_quality={stats['avg_line_quality']:.3f} "
        f"occlusion分布={stats['occlusion_dist']}"
    )


@requires_pack4
@pytest.mark.parametrize("name", _PHOTOS)
def test_pack4_photo_structure(photo_results, name):
    """探索性冒烟：不抛异常、输出结构合法（中心在图内、质量有界、层数非负、
    线证据词表合规）。"""
    results: list[SlotLineCandidate] = photo_results[name]["line_candidates"]
    img = cv2.imread(str(_PHOTOS_DIR / name))
    height, width = img.shape[:2]
    assert len(results) >= 1, f"{name} 未检出任何槽线候选"
    for cand in results:
        assert 0.0 <= cand.center_px[0] <= width
        assert 0.0 <= cand.center_px[1] <= height
        assert 0.0 <= cand.line_quality <= 1.0
        assert cand.layer_count >= 1
        assert all(s > 0.0 for s in cand.spacing_px)
        _assert_vocab(cand)  # 词表合规（检测层禁用 block_occluded）


@requires_pack4
def test_pack4_all_empty_photo_stat_report(photo_results):
    """全空槽照片统计报告：六色候选 ≥5、槽线候选 ≥3 ——宽松下限，不锁精确
    数量（阈值数据来源=#1351 实测，本测试只锁结构+宽松下限）。

    统计数值打印进测试输出（pytest -s 或失败时可见），供 #1351 实测定闸比对。
    """
    stats = photo_results[_ALL_EMPTY_PHOTO]
    lines: list[SlotLineCandidate] = stats["line_candidates"]
    assert stats["color_count"] >= 5, f"全空基线六色候选检出数 {stats['color_count']} < 5"
    assert stats["line_count"] >= 3, f"全空基线槽线候选数 {stats['line_count']} < 3"
    for cand in lines:
        _assert_vocab(cand)
    for name in _PHOTOS:
        print(f"[pack4统计] {name}: {_format_stats(photo_results[name])}")
