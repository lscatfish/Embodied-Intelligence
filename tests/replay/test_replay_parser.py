"""replay_parser：实测数据快照 → 结构化时间线（解析器 v1，issue #171）。

接缝测试：输入合成快照目录（tmp_path 物化），断言时间线外部行为——
事件解析、照片↔拍照事件↔点位关联、空洞报告。不碰真实数据包。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# 让 tools/ 可 import（与 tests/agent 冒烟测试同一惯例）
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from replay_parser import parse_snapshot, write_timeline

# ---------- 合成快照物化 ----------

WAYPOINTS = {
    "home": {"x": -0.643, "y": -0.208, "z": 0.440, "note": "原点"},
    "task_card_obs": {"x": -0.353, "y": -0.208, "z": 0.342, "note": "任务二任务卡拍照位（待示教）"},
    "source_area_obs": {"x": -0.613, "y": 0.132, "z": 0.440, "note": "源区观察位"},
}

LOG_LINES = [
    {
        "time": "2026-08-01T11:35:51.893",
        "module": "agent",
        "action": "start",
        "data": "Agent 主控启动",
        "level": "info",
    },
    {
        "time": "2026-08-01T11:38:56.498",
        "module": "robot",
        "action": "goto_waypoint",
        "data": "调用 'task_card_obs'",
        "level": "debug",
    },
    {
        "time": "2026-08-01T11:39:00.100",
        "module": "vm",
        "action": "send_raw",
        "data": "调用 'CAPTURE'",
        "level": "debug",
    },
    {
        "time": "2026-08-01T11:39:01.267",
        "module": "ai",
        "action": "parse_assembly",
        "data": "调用 'D:\\code\\Embodied-Intelligence\\data\\real\\00_20260801113900500.jpg'",
        "level": "info",
    },
    {
        "time": "2026-08-01T11:39:35.330",
        "module": "robot",
        "action": "goto_waypoint",
        "data": "调用 'source_area_obs'",
        "level": "debug",
    },
    {
        "time": "2026-08-01T11:39:40.000",
        "module": "vm",
        "action": "send_raw",
        "data": "调用 'CAPTURE'",
        "level": "debug",
    },
    {
        "time": "2026-08-01T11:39:45.330",
        "module": "vision",
        "action": "detect_blocks",
        "data": "调用 '红', (-0.6132,0.1322,0.4402), waypoint='source_area_obs'",
        "level": "info",
    },
]


def _make_snapshot(root: Path, *, orphan_photo: bool = False) -> Path:
    """在 root 下物化一个最小 data/ 快照。"""
    data = root / "data"
    (data / "logs").mkdir(parents=True)
    (data / "real").mkdir()
    (data / "calibration" / "colors").mkdir(parents=True)
    (data / "waypoints.json").write_text(json.dumps(WAYPOINTS, ensure_ascii=False), encoding="utf-8")
    log = data / "logs" / "20260801_113548.log"
    log.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in LOG_LINES), encoding="utf-8")
    # 干扰项：同目录的 speech 日志不得被选为主日志
    (data / "logs" / "speech_20260801_113714.log").write_text("speech log\n", encoding="utf-8")
    # 照片：两张分别落在两次 CAPTURE 之后
    (data / "real" / "00_20260801113900500.jpg").write_bytes(b"fake-jpg-1")
    (data / "real" / "00_20260801113941500.jpg").write_bytes(b"fake-jpg-2")
    if orphan_photo:
        # 无任何 CAPTURE 先于它（在日志起点之前）
        (data / "real" / "00_20260731235959999.jpg").write_bytes(b"orphan")
    (data / "calibration" / "colors" / "source_area_obs.json").write_text("{}", encoding="utf-8")
    return data


# ---------- 测试 ----------


def test_main_log_selected_over_speech_log(tmp_path: Path) -> None:
    """主日志选择：忽略 speech 等同目录日志。"""
    data = _make_snapshot(tmp_path)
    snap = parse_snapshot(data)
    assert snap.main_log.name == "20260801_113548.log"


def test_events_parsed_in_time_order(tmp_path: Path) -> None:
    """事件全部解析且保持时间序。"""
    snap = parse_snapshot(_make_snapshot(tmp_path))
    assert len(snap.events) == len(LOG_LINES)
    assert snap.events[0].action == "start"
    times = [e.time for e in snap.events]
    assert times == sorted(times)


def test_waypoint_catalog_loaded(tmp_path: Path) -> None:
    """点位目录来自 waypoints.json。"""
    snap = parse_snapshot(_make_snapshot(tmp_path))
    assert set(snap.waypoints) == {"home", "task_card_obs", "source_area_obs"}
    assert snap.waypoints["task_card_obs"]["note"] == "任务二任务卡拍照位（待示教）"


def test_photos_linked_to_capture_and_waypoint(tmp_path: Path) -> None:
    """照片关联到拍照事件与点位。"""
    snap = parse_snapshot(_make_snapshot(tmp_path))
    assert len(snap.photos) == 2
    p1, p2 = snap.photos
    # 照片 1：task_card_obs 处的 CAPTURE
    assert p1.filename == "00_20260801113900500.jpg"
    assert p1.waypoint == "task_card_obs"
    assert p1.capture_event_idx is not None
    assert snap.events[p1.capture_event_idx].action == "send_raw"
    # 照片 1 还被 ai.parse_assembly 显式引用
    assert any(snap.events[i].action == "parse_assembly" for i in p1.referenced_by)
    # 照片 2：source_area_obs 处的 CAPTURE
    assert p2.filename == "00_20260801113941500.jpg"
    assert p2.waypoint == "source_area_obs"


def test_event_waypoint_extracted_from_data(tmp_path: Path) -> None:
    """事件上的点位标注从 data 提取。"""
    snap = parse_snapshot(_make_snapshot(tmp_path))
    detect = next(e for e in snap.events if e.action == "detect_blocks")
    assert detect.waypoint == "source_area_obs"


def test_orphan_photo_reported_in_gaps(tmp_path: Path) -> None:
    """孤儿照片进入空洞报告。"""
    snap = parse_snapshot(_make_snapshot(tmp_path, orphan_photo=True))
    orphan = next(p for p in snap.photos if p.filename == "00_20260731235959999.jpg")
    assert orphan.capture_event_idx is None
    assert any("00_20260731235959999" in g for g in snap.gaps)


def test_timeline_json_structure(tmp_path: Path) -> None:
    """写出的 timeline.json 结构完整。"""
    snap = parse_snapshot(_make_snapshot(tmp_path))
    out = tmp_path / "out" / "timeline.json"
    write_timeline(snap, out)
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert set(doc) >= {"log_span", "waypoints", "events", "photos", "gaps"}
    assert doc["log_span"]["start"] == "2026-08-01T11:35:51.893"
    assert len(doc["events"]) == len(LOG_LINES)
    assert doc["photos"][0]["waypoint"] == "task_card_obs"


def test_missing_main_log_raises(tmp_path: Path) -> None:
    """缺主日志时报错而非静默。"""
    data = tmp_path / "data"
    (data / "logs").mkdir(parents=True)
    (data / "real").mkdir()
    (data / "waypoints.json").write_text("{}", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        parse_snapshot(data)


def _write_simple_log(data: Path, lines: list[dict]) -> None:
    """评审回归用：物化一个只有指定事件的快照。"""
    (data / "logs").mkdir(parents=True, exist_ok=True)
    (data / "real").mkdir(exist_ok=True)
    (data / "waypoints.json").write_text("{}", encoding="utf-8")
    (data / "logs" / "20260801_110000.log").write_text(
        "\n".join(json.dumps(e, ensure_ascii=False) for e in lines), encoding="utf-8"
    )


def test_photo_pairs_with_latest_capture_in_window(tmp_path: Path) -> None:
    """窗口内多个 CAPTURE 时，照片应配最近一次（不是最早）。"""
    data = tmp_path / "data"
    _write_simple_log(
        data,
        [
            {
                "time": "2026-08-01T11:00:00.000",
                "module": "robot",
                "action": "goto_waypoint",
                "data": "调用 'source_area_obs'",
                "level": "debug",
            },
            {
                "time": "2026-08-01T11:00:01.000",
                "module": "vm",
                "action": "send_raw",
                "data": "调用 'CAPTURE'",
                "level": "debug",
            },
            {
                "time": "2026-08-01T11:00:05.000",
                "module": "vm",
                "action": "send_raw",
                "data": "调用 'CAPTURE'",
                "level": "debug",
            },
        ],
    )
    (data / "real" / "00_20260801110006000.jpg").write_bytes(b"x")
    snap = parse_snapshot(data)
    (photo,) = snap.photos
    assert snap.events[photo.capture_event_idx].time == "2026-08-01T11:00:05.000"
    # 未被使用的 t=01 CAPTURE 进空洞报告
    assert any("11:00:01" in g for g in snap.gaps)


def test_photo_skips_out_of_window_capture_and_pairs_later_one(tmp_path: Path) -> None:
    """首个未用 CAPTURE 出窗时应继续向后找，而非误判孤儿。"""
    data = tmp_path / "data"
    _write_simple_log(
        data,
        [
            {
                "time": "2026-08-01T11:00:00.000",
                "module": "robot",
                "action": "goto_waypoint",
                "data": "调用 'task_card_obs'",
                "level": "debug",
            },
            {
                "time": "2026-08-01T11:00:00.500",
                "module": "vm",
                "action": "send_raw",
                "data": "调用 'CAPTURE'",
                "level": "debug",
            },
            {
                "time": "2026-08-01T11:00:09.000",
                "module": "vm",
                "action": "send_raw",
                "data": "调用 'CAPTURE'",
                "level": "debug",
            },
        ],
    )
    (data / "real" / "00_20260801110011000.jpg").write_bytes(b"x")
    snap = parse_snapshot(data)
    (photo,) = snap.photos
    assert snap.events[photo.capture_event_idx].time == "2026-08-01T11:00:09.000"
    assert photo.waypoint == "task_card_obs"
    assert not any("00_20260801110011000" in g for g in snap.gaps)


def test_calibration_catalog_collected(tmp_path: Path) -> None:
    """标定文件（色彩 + homography）进入时间线关联。"""
    data = _make_snapshot(tmp_path)
    (data / "calibration" / "homography" / "source_area_obs").mkdir(parents=True)
    (data / "calibration" / "homography" / "source_area_obs" / "01.json").write_text("{}", encoding="utf-8")
    snap = parse_snapshot(data)
    assert "colors/source_area_obs.json" in snap.calibration["colors"]
    assert "homography/source_area_obs/01.json" in snap.calibration["homography"]
    out = write_timeline(snap, tmp_path / "t.json")
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert "calibration" in doc


def test_nonconforming_photo_name_reported_in_gaps(tmp_path: Path) -> None:
    """real/ 下不符合命名约定的 jpg 不得静默丢弃，计入空洞报告。"""
    data = _make_snapshot(tmp_path)
    (data / "real" / "weird_name.jpg").write_bytes(b"x")
    snap = parse_snapshot(data)
    assert any("weird_name.jpg" in g for g in snap.gaps)


def test_preview_jpg_skipped_silently(tmp_path: Path) -> None:
    """_preview.jpg 是 GUI 实时预览产物，跳过且不进空洞报告（三包实测均有此文件）。"""
    data = _make_snapshot(tmp_path)
    (data / "real" / "_preview.jpg").write_bytes(b"x")
    snap = parse_snapshot(data)
    assert not any("_preview" in g for g in snap.gaps)


def test_multiple_main_logs_pick_newest(tmp_path: Path) -> None:
    """多个 YYYYMMDD_HHMMSS.log 同形式主日志时取最新（goal.md 规则）。"""
    data = _make_snapshot(tmp_path)
    older = data / "logs" / "20260731_080000.log"
    older.write_text(
        '{"time": "2026-07-31T08:00:00.000", "module": "agent", "action": "start", "data": "旧运行", "level": "info"}',
        encoding="utf-8",
    )
    snap = parse_snapshot(data)
    assert snap.main_log.name == "20260801_113548.log"
