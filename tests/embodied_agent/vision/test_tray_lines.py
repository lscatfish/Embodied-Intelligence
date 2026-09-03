# SPDX-License-Identifier: Apache-2.0
"""TrayLineDetector L0/L3 测试（issue #1333 方案 §5 + grilling 3/7 决议 3）。

合成图 oracle（L0，主断言层）：cv2 程序绘制多层同心黑色方框 + 同位色块
ColorCandidate，断言中心像素/方向/层数/间距证据与遮挡语义——独立 oracle，
不复刻生产管线。实体照片冒烟（L3，探索性）：四张 pack4 真机照片只断结构
合法与宽松检出下限——黑框线阈值未经实体数据校准（#1333 黑框线评估纪律，
生产闸值待 #1351 实测），不锁精确数量与数值。
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

cv2 = pytest.importorskip("cv2")

# tests/embodied_agent/vision 同目录测试设施（prepend import 模式）
from color_testkit import EN_BLUE, EN_GREEN, EN_ORANGE, EN_PURPLE, EN_RED, EN_YELLOW  # noqa: E402

from embodied_agent.vision.models import ColorCandidate  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402
from embodied_agent.vision.opencv.tray_lines import SlotLineCandidate, TrayLineDetector  # noqa: E402
from robot_protocol.waypoint_names import TARGET_AREA_OBS  # noqa: E402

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


# ---- 合成图 oracle（L0 主断言层）---------------------------------------


def test_synthetic_orthogonal_full_frame():
    results = _detect_synthetic(0.0)
    assert len(results) == 1
    cand = results[0]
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
    # 缺口不构成否决：边仍在、层数不变，质量下降且携带断裂证据
    assert cand.layer_count == 3
    assert cand.line_quality < full.line_quality
    assert "segment_gap" in cand.occlusion_evidence
    assert math.hypot(cand.center_px[0] - _SLOT_CENTER[0], cand.center_px[1] - _SLOT_CENTER[1]) <= 5.0


def test_synthetic_erased_edge_reports_occlusion():
    full = _detect_synthetic(0.0)[0]
    results = _detect_synthetic(0.0, erase=(80.0, "top"))
    assert len(results) == 1
    cand = results[0]
    assert cand.layer_count == 2  # 最外层单边缺失，完整层少一层
    assert cand.line_quality < full.line_quality
    assert "partial" in cand.occlusion_evidence
    assert cand.occlusion_evidence != "closed"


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


# ---- 实体照片探索性冒烟（L3，结构合法 + 宽松下限）-----------------------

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


def _as_color_candidate(color: str, det) -> ColorCandidate:
    """颜色检测候选 → ColorCandidate。

    W1a（#1333 detector 强类型迁移）合流前 detect_all 仍返回 dict；合流后
    直接产出 ColorCandidate——届时删除 dict 分支直连（过渡缝，删除时限 =
    #1333 强类型批次合入 building）。
    """
    if isinstance(det, ColorCandidate):
        return det
    return ColorCandidate(
        color=color,
        center_px=(float(det["center_u"]), float(det["center_v"])),
        corners_px=tuple((float(x), float(y)) for x, y in det["corners_px"]),
        area_px=float(det["area"]),
        angle_deg=float(det["angle_deg"]) if det.get("angle_deg") is not None else None,
        quality=None,
    )


@pytest.fixture(scope="module")
def photo_results() -> dict[str, list[SlotLineCandidate]]:
    """四张照片的颜色候选 + 槽线检测（module 级只算一遍）。"""
    store = ColorProfileStore(base_dir=_PROFILE_DIR)
    profiles = {c: store.profile_for(TARGET_AREA_OBS, c) for c in _SIX_COLORS}
    detector = ColorDetector()
    out: dict[str, list[SlotLineCandidate]] = {}
    for name in _PHOTOS:
        img = cv2.imread(str(_PHOTOS_DIR / name))
        assert img is not None, name
        raw = detector.detect_all(img, sorted(profiles), profiles)
        candidates = [_as_color_candidate(color, det) for color, dets in raw.items() for det in dets]
        out[name] = TrayLineDetector().detect_tray_line_candidates(img, candidates)
    return out


@requires_pack4
@pytest.mark.parametrize("name", _PHOTOS)
def test_pack4_photo_structure(photo_results, name):
    """探索性冒烟：不抛异常、输出结构合法（中心在图内、质量有界、层数非负）。"""
    results = photo_results[name]
    img = cv2.imread(str(_PHOTOS_DIR / name))
    height, width = img.shape[:2]
    assert len(results) >= 1, f"{name} 未检出任何槽线候选"
    for cand in results:
        assert 0.0 <= cand.center_px[0] <= width
        assert 0.0 <= cand.center_px[1] <= height
        assert 0.0 <= cand.line_quality <= 1.0
        assert cand.layer_count >= 1
        assert all(s > 0.0 for s in cand.spacing_px)
        assert cand.occlusion_evidence  # 证据字段非空


@requires_pack4
def test_pack4_all_empty_photo_finds_slots(photo_results):
    """全空槽照片（六槽全空基线）检出 ≥3 个槽线候选——宽松下限，不锁精确
    数量（阈值未校准，#1333 黑框线评估纪律）。"""
    results = photo_results[_ALL_EMPTY_PHOTO]
    assert len(results) >= 3
