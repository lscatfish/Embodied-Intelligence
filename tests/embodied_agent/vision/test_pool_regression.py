"""托盘区检测回归：用 pack4 真机照片 + 配套颜色档案，校验每色检出数在预期区间。

数据源：tests/embodied_agent/data/pack4_task2/（PR #185 建立的权威基准集）。
照片为 target_area_obs 观察位的 18 张真机照片，档案为同批次标定产物。

已知现象（pack4 实测）：
- 第 8~9 张（物块被吸起后）：GREEN 托盘被遮挡 n=0，ORANGE 出现双检（物块+托盘）；
- 第 12~13 张：RED 双检（物块在托盘上方），YELLOW/PURPLE 被遮挡 n=0；
- 第 16~17 张：BLUE 被遮挡 n=0。

画框结果图导出到 data/test_artifacts/pool/ 供人工过目。
"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

# tests/embodied_agent/vision 同目录测试设施（prepend import 模式）
from pool_cache import PoolResultCache  # noqa: E402

from embodied_agent.robot.waypoint import TARGET_AREA_OBS  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PACK4 = _REPO_ROOT / "tests/embodied_agent/data/pack4_task2"
_PHOTOS_DIR = _PACK4 / "photos"
_PROFILE_DIR = _PACK4 / "calibration/colors"
_ARTIFACTS = _REPO_ROOT / "data/test_artifacts/pool"

pytestmark = pytest.mark.skipif(
    not (_PHOTOS_DIR / "00_20260801114021094.jpg").exists() or not (_PROFILE_DIR / f"{TARGET_AREA_OBS}.json").exists(),
    reason="pack4 测试数据缺失",
)

_COLORS = ["RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE"]

# 预期区间：{照片文件名: {颜色: (最小, 最大)}}
EXPECTED = {
    "00_20260801114021094.jpg": {
        "RED": (1, 1),
        "ORANGE": (1, 1),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114026855.jpg": {
        "RED": (1, 1),
        "ORANGE": (1, 1),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114032168.jpg": {
        "RED": (1, 1),
        "ORANGE": (1, 1),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114037528.jpg": {
        "RED": (1, 1),
        "ORANGE": (1, 1),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114042613.jpg": {
        "RED": (1, 1),
        "ORANGE": (1, 1),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114047648.jpg": {
        "RED": (1, 1),
        "ORANGE": (1, 1),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114058597.jpg": {
        "RED": (1, 1),
        "ORANGE": (1, 1),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114116143.jpg": {
        "RED": (1, 1),
        "ORANGE": (2, 2),
        "YELLOW": (1, 1),
        "GREEN": (0, 0),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114123516.jpg": {
        "RED": (1, 1),
        "ORANGE": (2, 2),
        "YELLOW": (1, 1),
        "GREEN": (0, 0),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114142379.jpg": {
        "RED": (1, 1),
        "ORANGE": (2, 2),
        "YELLOW": (0, 0),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114149540.jpg": {
        "RED": (1, 1),
        "ORANGE": (2, 2),
        "YELLOW": (0, 0),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114208105.jpg": {
        "RED": (2, 2),
        "ORANGE": (2, 2),
        "YELLOW": (0, 0),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (0, 0),
    },
    "00_20260801114215719.jpg": {
        "RED": (2, 2),
        "ORANGE": (2, 2),
        "YELLOW": (0, 0),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (0, 0),
    },
    "00_20260801114232658.jpg": {
        "RED": (1, 1),
        "ORANGE": (2, 2),
        "YELLOW": (0, 0),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114240304.jpg": {
        "RED": (1, 1),
        "ORANGE": (2, 2),
        "YELLOW": (0, 0),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
    "00_20260801114259818.jpg": {
        "RED": (1, 1),
        "ORANGE": (2, 2),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (0, 0),
        "PURPLE": (1, 1),
    },
    "00_20260801114307385.jpg": {
        "RED": (1, 1),
        "ORANGE": (2, 2),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (0, 0),
        "PURPLE": (1, 1),
    },
    "00_20260801114326122.jpg": {
        "RED": (1, 1),
        "ORANGE": (1, 1),
        "YELLOW": (1, 1),
        "GREEN": (1, 1),
        "BLUE": (1, 1),
        "PURPLE": (1, 1),
    },
}


def _export_annotated(name: str, img, results: dict[str, list[dict]]) -> None:
    out = img.copy()
    for color, dets in results.items():
        for d in dets:
            pts = [[int(x), int(y)] for x, y in d["corners_px"]]
            for i in range(4):
                cv2.line(out, pts[i], pts[(i + 1) % 4], (255, 255, 255), 3)
            cv2.putText(
                out,
                color,
                (int(d["center_u"]) - 40, int(d["center_v"])),
                cv2.FONT_HERSHEY_SIMPLEX,
                1.2,
                (255, 255, 255),
                3,
            )
    _ARTIFACTS.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(_ARTIFACTS / name), out)


@pytest.fixture(scope="module")
def store():
    return ColorProfileStore(base_dir=_PROFILE_DIR)


_CACHE = PoolResultCache()


def _detect_photo(store, name: str) -> dict[str, list[dict]]:
    """单张照片 6 色检测：先查文件缓存，缺失才 detect_all 真实计算并回填。

    缓存 key 含照片字节 + 档案 JSON + 检测源码 + cv2/numpy 版本（issue #357），
    任一输入变化自动失效重算；EXPECTED 不进 key，断言每次照跑。
    """
    photo_path = _PHOTOS_DIR / name
    profiles = {c: store.profile_for(TARGET_AREA_OBS, c) for c in _COLORS}
    key = _CACHE.key_for(photo_path, _PROFILE_DIR / f"{TARGET_AREA_OBS}.json")
    return _CACHE.load_or_compute(
        key,
        lambda: ColorDetector().detect_all(cv2.imread(str(photo_path)), _COLORS, profiles),
    )


@pytest.mark.parametrize("name", sorted(EXPECTED.keys()))
def test_pool_detection(store, name):
    img = cv2.imread(str(_PHOTOS_DIR / name))
    assert img is not None
    results = _detect_photo(store, name)
    _export_annotated(f"{Path(name).stem}_annotated.jpg", img, results)
    for color in _COLORS:
        lo, hi = EXPECTED[name][color]
        n = len(results[color])
        assert lo <= n <= hi, (
            f"{name} {color}: 检出 {n} 个，预期 [{lo}, {hi}]；"
            f"位置={[(round(d['center_u']), round(d['center_v'])) for d in results[color]]}"
        )


def test_pool_summary_table(store):
    """汇总表（-p -s 可看）：每图每色检出数一览，便于标定后人工扫一眼。"""
    lines = [f"{'image':<30}" + "".join(f"{c[:3]:>6}" for c in _COLORS)]
    for name in sorted(EXPECTED.keys()):
        results = _detect_photo(store, name)
        row = [str(len(results[c])) for c in _COLORS]
        lines.append(f"{name:<30}" + "".join(f"{v:>6}" for v in row))
    print("\n" + "\n".join(lines))
