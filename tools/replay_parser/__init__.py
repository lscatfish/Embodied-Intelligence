"""replay_parser：实测数据快照解析器（issue #171，回放式测试管线的数据加载层）。

输入一个解压后的运行时 `data/` 快照目录（原始实测包已于 2026-08-04 废弃删除；已入库测试集见 `tests/data/pack4_task2/`、`tests/data/pack2_task1/`），输出：

- 结构化时间线：日志事件（JSONL）↔ 照片（real/00_*.jpg）↔ 点位（waypoints.json）互相关联；
- 空洞报告：对不上的照片 / 无落地照片的 CAPTURE。

关联规则：
- 主日志 = logs/ 下 `YYYYMMDD_HHMMSS.log` 形式的文件，多个取最新（文件名即时间）；
- 照片时间戳从文件名解析（`00_YYYYMMDDHHMMSSfff.jpg`）；
- 每张匹配到该时间之前最近一次 `vm/send_raw 'CAPTURE'`（贪心按序配对）；
- 点位 = 该 CAPTURE 之前最近一次 `robot/goto_waypoint` 的点位名；
- `ai.*` 事件 data 里显式出现的照片路径 → 记入该照片的 referenced_by。

本包是独立工具包：不 import src/ 的任何模块（仓级强制约束）。
"""

from replay_parser.parser import PhotoLink, Snapshot, TimelineEvent, parse_snapshot, write_timeline

__all__ = ["PhotoLink", "Snapshot", "TimelineEvent", "parse_snapshot", "write_timeline"]
