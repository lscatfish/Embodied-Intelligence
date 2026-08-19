"""管线测试集（tests/embodied_agent/data/pack2_task1/）完整性守护（issue #191）。

防呆：索引引用的照片必须全部存在；标定/点位文件齐全；任务 1 关键事件在事件流中。
若数据集重新生成而忘了同步，这里会第一时间红。
"""

from __future__ import annotations

import json
from pathlib import Path

DATASET = Path(__file__).resolve().parents[1] / "data" / "pack2_task1"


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


def test_capture_event_idx_points_at_capture() -> None:
    """裁剪重映射后，照片的 capture_event_idx 仍指向事件流里的 CAPTURE 调用。"""
    tl = _timeline()
    for p in tl["photos"]:
        event = tl["events"][p["capture_event_idx"]]
        assert event["module"] == "vm" and "CAPTURE" in str(event["data"]), (
            f"{p['filename']} 的 capture_event_idx={p['capture_event_idx']} 未指向 CAPTURE 事件"
        )


def test_task1_key_events_present() -> None:
    """回放脚本 sanity：任务 1 关键事件在事件流中，且不混入任务 2。"""
    actions = [e["action"] for e in _timeline()["events"]]
    assert "task1_start" in actions
    assert "analyze_scene" in actions
    assert "scene" in actions
    assert "task2_start" not in actions


def test_task1_waypoints_available() -> None:
    """任务 1 回放依赖的点位在点位文件中（scene_obs 拍照位 + home 原点）。"""
    wp = json.loads((DATASET / "waypoints.json").read_text(encoding="utf-8"))
    assert "scene_obs" in wp
    assert "home" in wp
