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
    repeat_filenames: set[str] | None = None,
    order: list[str] | None = None,
    drop_filenames: set[str] | None = None,
) -> dict:
    """把管线测试集目录装进 VM 冒烟服务，返回池状态快照。

    skip_waypoints：不从池装载这些点位的照片——业务行为演进（如建图位姿去重，
    issue #187）后不再在这些站位拍照，对应的录制照片按新 CAPTURE 序列剔除。
    drop_filenames：按文件名剔除单张照片——业务行为演进（如站位外循环一图多色建图，
    issue #208）后同站位只拍一张，录制时"每色每站位一张"的冗余照片逐张剔除
    （skip_waypoints 是点位级剔除，表达不了"同点位保留首张、剔除其余"）。
    repeat_filenames：这些文件名的照片各喂两次——confirm_placed 空检出双帧确认
    （issue #193）后业务复测会拍两帧，录制场景在两帧之间静态（臂停在观察位未动），
    同一张录制照喂两次即忠实回放。显式按文件名指定（不用位置启发式）：与 order
    组合时先按 order 重排、再重复，重排后复测照与本步托盘照不再相邻，位置推断会
    喂错内容。

    order：过滤后照片的文件名重排（完整置换）——业务 CAPTURE 事件序变化（如拍摄路径
    换序"先托盘后物块"，issue #188）时，录制顺序（先物块后托盘）按新业务序列重剪。
    给定时必须与过滤后的照片集合一一对应，否则抛 ValueError。
    """
    ds = Path(dataset_dir)
    timeline = json.loads((ds / "timeline.json").read_text(encoding="utf-8"))
    skip = skip_waypoints or set()
    photos = sorted(
        (p for p in timeline["photos"] if p.get("capture_event_idx") is not None and p.get("waypoint") not in skip),
        key=lambda p: p["capture_event_idx"],
    )
    drop = drop_filenames or set()
    unknown_drop = drop - {p["filename"] for p in photos}
    if unknown_drop:
        raise ValueError(f"drop_filenames 含过滤后照片中不存在的文件名: {sorted(unknown_drop)}")
    photos = [p for p in photos if p["filename"] not in drop]
    if order is not None:
        by_name = {p["filename"]: p for p in photos}
        if len(order) != len(photos) or set(order) != set(by_name):
            raise ValueError(
                f"order 与过滤后照片集合不一致：order {len(order)} 张，过滤后 {len(photos)} 张"
                "（order 必须是过滤后照片文件名的完整置换）"
            )
        photos = [by_name[name] for name in order]
    repeat = repeat_filenames or set()
    unknown = repeat - {p["filename"] for p in photos}
    if unknown:
        raise ValueError(f"repeat_filenames 含过滤后照片中不存在的文件名: {sorted(unknown)}")
    entries = []
    for p in photos:
        path = ds / "photos" / p["filename"]
        if not path.is_file():
            raise FileNotFoundError(f"清单引用但缺失的照片: {path}")
        entry = (p["filename"], p.get("waypoint"), path.read_bytes())
        entries.append(entry)
        if p["filename"] in repeat:
            entries.append(entry)
    return server.commit_replay_pool(entries)
