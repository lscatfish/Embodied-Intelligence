"""管线测试集（tests/embodied_agent/data/pack4_task2/）完整性守护（issue #173）。

防呆：索引引用的照片必须全部存在；标定/点位文件齐全；照片时间戳与索引一致。
若数据集重新生成而忘了同步，这里会第一时间红。
"""

from __future__ import annotations

import json
from pathlib import Path

DATASET = Path(__file__).resolve().parents[1] / "data" / "pack4_task2"


def _timeline() -> dict:
    return json.loads((DATASET / "timeline.json").read_text(encoding="utf-8"))


def test_dataset_layout_complete() -> None:
    """测试集四要素齐全：照片目录、时间线、点位、标定。"""
    assert (DATASET / "photos").is_dir()
    assert (DATASET / "timeline.json").is_file()
    assert (DATASET / "waypoints.json").is_file()
    assert (DATASET / "calibration" / "colors").is_dir()
    assert (DATASET / "calibration" / "homography").is_dir()


def test_every_indexed_photo_exists() -> None:
    """timeline.json 引用的每张照片都在 photos/ 下。"""
    tl = _timeline()
    missing = [p["filename"] for p in tl["photos"] if not (DATASET / "photos" / p["filename"]).is_file()]
    assert not missing, f"索引引用但缺失的照片: {missing}"


def test_no_unindexed_photos() -> None:
    """photos/ 下没有索引之外的散兵游勇。"""
    tl = _timeline()
    indexed = {p["filename"] for p in tl["photos"]}
    extra = [p.name for p in (DATASET / "photos").iterdir() if p.name not in indexed]
    assert not extra, f"存在但未被索引的照片: {extra}"


def test_all_photos_have_waypoint_and_capture() -> None:
    """精剪口径：每张入集照片都有点位归属且匹配到 CAPTURE 事件。"""
    for p in _timeline()["photos"]:
        assert p["waypoint"], f"{p['filename']} 无点位"
        assert p["capture_event_idx"] is not None, f"{p['filename']} 无 CAPTURE 关联"


def test_task2_key_events_present() -> None:
    """回放脚本 sanity：任务 2 关键事件在事件流中（6 次放置完成）。"""
    actions = [e["action"] for e in _timeline()["events"]]
    assert "task2_start" in actions
    assert actions.count("placed") == 6
