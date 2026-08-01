"""CLI：解析一个 data/ 快照，输出 timeline.json 与摘要。

用法：uv run python tools/replay_parser/main.py <data目录> [-o 输出路径]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from replay_parser import parse_snapshot, write_timeline


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="实测数据快照 → 结构化时间线")
    ap.add_argument("data_dir", type=Path, help="解压后的 data/ 快照目录")
    ap.add_argument(
        "-o", "--out", type=Path, default=None, help="timeline.json 输出路径（默认 <data_dir>/../timeline.json）"
    )
    args = ap.parse_args(argv)

    snap = parse_snapshot(args.data_dir)
    out = write_timeline(snap, args.out or args.data_dir.parent / "timeline.json")

    matched = sum(1 for p in snap.photos if p.capture_event_idx is not None)
    by_waypoint: dict[str, int] = {}
    for p in snap.photos:
        key = p.waypoint or "?"
        by_waypoint[key] = by_waypoint.get(key, 0) + 1
    print(f"主日志: {snap.main_log.name}  跨度: {snap.log_span.get('start')} ~ {snap.log_span.get('end')}")
    print(f"事件: {len(snap.events)}  照片: {len(snap.photos)}（匹配 CAPTURE {matched} 张）  空洞: {len(snap.gaps)}")
    print(f"照片按点位: {dict(sorted(by_waypoint.items()))}")
    print(f"输出: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
