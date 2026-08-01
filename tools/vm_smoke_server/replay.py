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


def load_replay_pool(
    server: VmSmokeServer,
    dataset_dir: Path | str,
    skip_waypoints: set[str] | None = None,
    repeat_consecutive_same_waypoint: bool = False,
) -> dict:
    """把管线测试集目录装进 VM 冒烟服务，返回池状态快照。

    skip_waypoints：不从池装载这些点位的照片——业务行为演进（如建图位姿去重，
    issue #187）后不再在这些站位拍照，对应的录制照片按新 CAPTURE 序列剔除。
    repeat_consecutive_same_waypoint：连续同点位的照片（抓放段的复测照）重复喂
    两次——confirm_placed 空检出双帧确认（issue #193）后业务复测会拍两帧，
    录制场景在两帧之间静态（臂停在观察位未动），同一张录制照喂两次即忠实回放。
    """
    ds = Path(dataset_dir)
    timeline = json.loads((ds / "timeline.json").read_text(encoding="utf-8"))
    skip = skip_waypoints or set()
    photos = sorted(
        (p for p in timeline["photos"] if p.get("capture_event_idx") is not None and p.get("waypoint") not in skip),
        key=lambda p: p["capture_event_idx"],
    )
    entries = []
    prev_waypoint: str | None = None
    for p in photos:
        path = ds / "photos" / p["filename"]
        if not path.is_file():
            raise FileNotFoundError(f"清单引用但缺失的照片: {path}")
        entry = (p["filename"], p.get("waypoint"), path.read_bytes())
        entries.append(entry)
        if repeat_consecutive_same_waypoint and p.get("waypoint") == prev_waypoint:
            entries.append(entry)
        prev_waypoint = p.get("waypoint")
    return server.commit_replay_pool(entries)
