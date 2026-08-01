"""快照解析核心：parse_snapshot / write_timeline。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

# 主日志名：20260801_113548.log（同形式多个时取最新，文件名即时间序）
_MAIN_LOG_RE = re.compile(r"^\d{8}_\d{6}\.log$")
# 照片名：00_20260801113605574.jpg（17 位时间戳，毫秒精度）
_PHOTO_RE = re.compile(r"^00_(\d{17})\.jpe?g$")
# data 载荷里的点位名：goto_waypoint 调用 'task_card_obs' / waypoint='source_area_obs'
_WAYPOINT_ARG_RE = re.compile(r"waypoint='([0-9A-Za-z_]+)'")
_QUOTED_NAME_RE = re.compile(r"^调用 '([0-9A-Za-z_]+)'")
# data 载荷里显式引用的照片路径（Windows/Posix 均可，取 basename）
_PHOTO_PATH_RE = re.compile(r"(00_\d{17}\.jpe?g)")

_PHOTO_TS_FORMAT = "%Y%m%d%H%M%S%f"
# CAPTURE → 照片落地的最大间隔（真机/冒烟 VM 写图都在秒级）
_CAPTURE_PHOTO_WINDOW_S = 10.0
# real/ 下已知的非拍照产物（GUI 实时预览），不是时间线照片，直接跳过
_KNOWN_NON_PHOTOS = {"_preview.jpg"}


@dataclass
class TimelineEvent:
    """一条日志事件。"""

    time: str
    module: str
    action: str
    data: Any
    level: str
    waypoint: str | None = None  # 从 data 提取的点位名（若有）


@dataclass
class PhotoLink:
    """一张照片与其上下文关联。"""

    filename: str
    ts: str  # ISO 时间戳
    waypoint: str | None = None
    capture_event_idx: int | None = None  # 触发它的 CAPTURE 事件下标
    referenced_by: list[int] = field(default_factory=list)  # 显式引用它的事件下标（如 ai.parse_assembly）


@dataclass
class Snapshot:
    """解析结果：一个 data/ 快照的结构化时间线。"""

    root: Path
    main_log: Path
    waypoints: dict[str, Any]
    events: list[TimelineEvent]
    photos: list[PhotoLink]
    gaps: list[str]
    calibration: dict[str, list[str]]  # {"colors": [相对路径...], "homography": [...]}

    @property
    def log_span(self) -> dict[str, str]:
        return {"start": self.events[0].time, "end": self.events[-1].time} if self.events else {}


def _parse_log_ts(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _extract_waypoint(module: str, action: str, data: Any) -> str | None:
    text = str(data)
    m = _WAYPOINT_ARG_RE.search(text)
    if m:
        return m.group(1)
    if module == "robot" and action == "goto_waypoint":
        m = _QUOTED_NAME_RE.match(text)
        if m:
            return m.group(1)
    return None


def _select_main_log(logs_dir: Path) -> Path:
    candidates = sorted(p for p in logs_dir.iterdir() if _MAIN_LOG_RE.match(p.name))
    if not candidates:
        raise FileNotFoundError(f"{logs_dir} 下没有 YYYYMMDD_HHMMSS.log 形式的主日志")
    return candidates[-1]


def _load_events(log_path: Path) -> list[TimelineEvent]:
    events: list[TimelineEvent] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        e = json.loads(line)
        events.append(
            TimelineEvent(
                time=e["time"],
                module=e.get("module", "?"),
                action=e.get("action", "?"),
                data=e.get("data"),
                level=e.get("level", "info"),
                waypoint=_extract_waypoint(e.get("module", "?"), e.get("action", "?"), e.get("data")),
            )
        )
    return events


def _photo_ts(name: str) -> datetime:
    return datetime.strptime(_PHOTO_RE.match(name).group(1), _PHOTO_TS_FORMAT)  # type: ignore[union-attr]


def _is_capture(event: TimelineEvent) -> bool:
    return event.module == "vm" and event.action == "send_raw" and "CAPTURE" in str(event.data)


def _link_photos(photo_names: list[str], events: list[TimelineEvent]) -> tuple[list[PhotoLink], list[str]]:
    """照片 ↔ CAPTURE 事件配对：每张照片配"它之前最近一次未占用 CAPTURE"（窗口内）。"""
    gaps: list[str] = []
    captures = [i for i, e in enumerate(events) if _is_capture(e)]
    cap_ts = {i: _parse_log_ts(events[i].time) for i in captures}
    # 每个事件下标 → 当时所处点位（沿时间序传播最近的 goto_waypoint）
    waypoint_at: dict[int, str] = {}
    current: str | None = None
    for i, e in enumerate(events):
        if e.module == "robot" and e.action == "goto_waypoint" and e.waypoint:
            current = e.waypoint
        if current:
            waypoint_at[i] = current

    links: list[PhotoLink] = []
    used_captures: set[int] = set()
    for name in sorted(photo_names, key=_photo_ts):
        ts = _photo_ts(name)
        link = PhotoLink(filename=name, ts=ts.isoformat())
        # 候选：未占用、不晚于照片、且在窗口内的 CAPTURE，取时间最近者
        best: int | None = None
        for idx in captures:
            if idx in used_captures:
                continue
            dt = (ts - cap_ts[idx]).total_seconds()
            if 0 <= dt <= _CAPTURE_PHOTO_WINDOW_S and (best is None or cap_ts[idx] > cap_ts[best]):
                best = idx
        if best is not None:
            link.capture_event_idx = best
            link.waypoint = waypoint_at.get(best)
            used_captures.add(best)
        else:
            gaps.append(f"照片 {name} 没有匹配的 CAPTURE 事件（{link.ts}）")
        links.append(link)

    for idx in captures:
        if idx not in used_captures:
            gaps.append(f"CAPTURE 事件无落地照片（{events[idx].time}，点位 {waypoint_at.get(idx, '?')}）")
    return links, gaps


def _link_references(links: list[PhotoLink], events: list[TimelineEvent]) -> None:
    by_name = {p.filename: p for p in links}
    for i, e in enumerate(events):
        if e.module != "ai":
            continue
        for m in _PHOTO_PATH_RE.finditer(str(e.data)):
            photo = by_name.get(m.group(1))
            if photo is not None:
                photo.referenced_by.append(i)


def _collect_calibration(root: Path) -> dict[str, list[str]]:
    """盘点 calibration/ 下的标定文件（色彩 + homography），相对 calibration/ 的 posix 路径。"""
    cal_dir = root / "calibration"
    catalog: dict[str, list[str]] = {"colors": [], "homography": []}
    if not cal_dir.is_dir():
        return catalog
    for layer in catalog:
        layer_dir = cal_dir / layer
        if layer_dir.is_dir():
            catalog[layer] = sorted(p.relative_to(cal_dir).as_posix() for p in layer_dir.rglob("*.json"))
    return catalog


def parse_snapshot(data_dir: Path | str) -> Snapshot:
    """解析一个 data/ 快照目录，产出结构化时间线。"""
    root = Path(data_dir)
    main_log = _select_main_log(root / "logs")
    events = _load_events(main_log)
    waypoints = json.loads((root / "waypoints.json").read_text(encoding="utf-8"))
    photo_names: list[str] = []
    gaps: list[str] = []
    for p in sorted((root / "real").iterdir()):
        if _PHOTO_RE.match(p.name):
            photo_names.append(p.name)
        elif p.name in _KNOWN_NON_PHOTOS:
            continue
        elif p.suffix.lower() in (".jpg", ".jpeg"):
            gaps.append(f"照片 {p.name} 命名不符合 00_YYYYMMDDHHMMSSfff 约定，未纳入时间线")
    photos, link_gaps = _link_photos(photo_names, events)
    gaps.extend(link_gaps)
    _link_references(photos, events)
    return Snapshot(
        root=root,
        main_log=main_log,
        waypoints=waypoints,
        events=events,
        photos=photos,
        gaps=gaps,
        calibration=_collect_calibration(root),
    )


def write_timeline(snapshot: Snapshot, out_path: Path | str) -> Path:
    """把时间线写成 JSON（索引只记文件名，不复制照片——精剪是后续票据的事）。"""
    doc = {
        "main_log": snapshot.main_log.name,
        "log_span": snapshot.log_span,
        "waypoints": snapshot.waypoints,
        "calibration": snapshot.calibration,
        "events": [
            {
                "idx": i,
                "time": e.time,
                "module": e.module,
                "action": e.action,
                "data": e.data,
                "level": e.level,
                "waypoint": e.waypoint,
            }
            for i, e in enumerate(snapshot.events)
        ],
        "photos": [
            {
                "filename": p.filename,
                "ts": p.ts,
                "waypoint": p.waypoint,
                "capture_event_idx": p.capture_event_idx,
                "referenced_by": p.referenced_by,
            }
            for p in snapshot.photos
        ],
        "gaps": snapshot.gaps,
    }
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return out
