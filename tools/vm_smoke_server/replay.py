"""回放池装载：从管线测试集目录（timeline.json + photos/）构建一次性图片队列。

这是"一个目录 = 一条回放时间线"的装载入口（issue #174）：
- 照片顺序取 timeline.json 的 capture_event_idx 升序（不是文件名序）；
- 每张照片携带点位归属（waypoint），随 /pool 状态暴露，
  供编排/测试层比对"喂图点位 vs 机械臂当前点位"（防静默喂错图）。
"""

from __future__ import annotations

import json
from pathlib import Path

try:
    from .server import VmSmokeServer
except ImportError:
    from server import VmSmokeServer


def load_replay_pool(server: VmSmokeServer, dataset_dir: Path | str, skip_waypoints: set[str] | None = None) -> dict:
    """把管线测试集目录装进 VM 冒烟服务，返回池状态快照。

    skip_waypoints：不从池装载这些点位的照片——业务行为演进（如建图位姿去重，
    issue #187）后不再在这些站位拍照，对应的录制照片按新 CAPTURE 序列剔除。
    """
    ds = Path(dataset_dir)
    timeline = json.loads((ds / "timeline.json").read_text(encoding="utf-8"))
    skip = skip_waypoints or set()
    photos = sorted(
        (p for p in timeline["photos"] if p.get("capture_event_idx") is not None and p.get("waypoint") not in skip),
        key=lambda p: p["capture_event_idx"],
    )
    entries = []
    for p in photos:
        path = ds / "photos" / p["filename"]
        if not path.is_file():
            raise FileNotFoundError(f"清单引用但缺失的照片: {path}")
        entries.append((p["filename"], p.get("waypoint"), path.read_bytes()))
    return server.commit_replay_pool(entries)
