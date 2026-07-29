"""pool 托盘区检测回归：用真实颜色档案跑 pool_01..09，校验每色检出数在预期区间。

用途：每次重做颜色标定后跑一遍，确认没有回归（红色丢失、绿色洪水等历史事故）。
使用真实档案 data/calibration/colors/target_area_obs.json——档案演进后本测试随之验证，
区间随已知现象给出，并在注释中记录原因；档案改善后应收窄区间。

已知现象（2026-07-29 实测）：
- pool_05/07 橙托盘、pool_07 紫托盘被白色物体遮挡（S≈4、V≈250），n=0 为正确行为；
- pool_01 黄、pool_06 蓝各有一个小碎片 FP（远景小样本的面积窗口所致），区间放宽到 2；
- GREEN 在补采 pool_04 光照的绿托盘样本前，部分图 n=0 属档案未覆盖，区间放宽到 [0,1]。

画框结果图导出到 data/test_artifacts/pool/ 供人工过目。
"""

from __future__ import annotations

from pathlib import Path

import pytest

cv2 = pytest.importorskip("cv2")

from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.detector import ColorDetector  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parents[2]
_POOL_DIR = _REPO_ROOT / "tools/vm_smoke_server/data/smoke_images/target_area"
_PROFILE_DIR = _REPO_ROOT / "data/calibration/colors"
_ARTIFACTS = _REPO_ROOT / "data/test_artifacts/pool"

pytestmark = pytest.mark.skipif(
    not (_POOL_DIR / "pool_01.jpeg").exists() or not (_PROFILE_DIR / "target_area_obs.json").exists(),
    reason="pool 测试图或真实颜色档案缺失",
)

_COLORS = ["RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE"]

# 预期区间：{图片: {颜色: (最小, 最大)}}——区间含已知遮挡/碎片，见模块 docstring
EXPECTED = {
    "pool_01": {"RED": (1, 1), "ORANGE": (1, 1), "YELLOW": (1, 2), "GREEN": (0, 1), "BLUE": (1, 1), "PURPLE": (1, 1)},
    "pool_02": {"RED": (1, 1), "ORANGE": (1, 1), "YELLOW": (1, 1), "GREEN": (0, 1), "BLUE": (1, 1), "PURPLE": (1, 1)},
    "pool_03": {"RED": (1, 1), "ORANGE": (1, 1), "YELLOW": (1, 1), "GREEN": (0, 1), "BLUE": (1, 1), "PURPLE": (1, 1)},
    "pool_04": {"RED": (1, 1), "ORANGE": (1, 1), "YELLOW": (1, 1), "GREEN": (0, 1), "BLUE": (1, 1), "PURPLE": (1, 1)},
    "pool_05": {"RED": (1, 1), "ORANGE": (0, 1), "YELLOW": (1, 1), "GREEN": (0, 1), "BLUE": (1, 1), "PURPLE": (1, 1)},
    "pool_06": {"RED": (1, 1), "ORANGE": (1, 1), "YELLOW": (1, 1), "GREEN": (0, 1), "BLUE": (1, 2), "PURPLE": (1, 1)},
    "pool_07": {"RED": (1, 1), "ORANGE": (0, 1), "YELLOW": (1, 1), "GREEN": (0, 1), "BLUE": (1, 1), "PURPLE": (0, 1)},
    "pool_08": {"RED": (1, 1), "ORANGE": (1, 1), "YELLOW": (1, 1), "GREEN": (0, 1), "BLUE": (1, 1), "PURPLE": (1, 1)},
    "pool_09": {"RED": (1, 1), "ORANGE": (1, 1), "YELLOW": (1, 1), "GREEN": (0, 1), "BLUE": (1, 1), "PURPLE": (1, 1)},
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


@pytest.mark.parametrize("name", sorted(EXPECTED.keys()))
def test_pool_detection(store, name):
    img = cv2.imread(str(_POOL_DIR / f"{name}.jpeg"))
    assert img is not None
    det = ColorDetector()
    results = {c: det.detect(img, c, profile=store.profile_for("target_area_obs", c)) for c in _COLORS}
    _export_annotated(f"{name}_annotated.jpeg", img, results)
    for color in _COLORS:
        lo, hi = EXPECTED[name][color]
        n = len(results[color])
        assert lo <= n <= hi, (
            f"{name} {color}: 检出 {n} 个，预期 [{lo}, {hi}]；"
            f"位置={[(round(d['center_u']), round(d['center_v'])) for d in results[color]]}"
        )


def test_pool_summary_table(store):
    """汇总表（-p -s 可看）：每图每色检出数一览，便于标定后人工扫一眼。"""
    det = ColorDetector()
    lines = [f"{'image':<10}" + "".join(f"{c[:3]:>6}" for c in _COLORS)]
    for name in sorted(EXPECTED.keys()):
        img = cv2.imread(str(_POOL_DIR / f"{name}.jpeg"))
        row = [str(len(det.detect(img, c, profile=store.profile_for("target_area_obs", c)))) for c in _COLORS]
        lines.append(f"{name:<10}" + "".join(f"{v:>6}" for v in row))
    print("\n" + "\n".join(lines))
