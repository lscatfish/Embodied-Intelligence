# SPDX-License-Identifier: Apache-2.0
"""赛场急救 · 复检链追踪：按颜色或步号过滤日志，打印该目标全部测量/复检/回退/播报轨迹。

用法：
    uv run python tools/field_recheck_trace.py 青            # 最新一局里青色相关
    uv run python tools/field_recheck_trace.py 7             # 第 7 步相关
    uv run python tools/field_recheck_trace.py 青 <日志路径>
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass

LOG_DIR = Path(__file__).resolve().parents[1] / "data" / "logs"
ZH = {
    "红": "RED",
    "橙": "ORANGE",
    "黄": "YELLOW",
    "绿": "GREEN",
    "蓝": "BLUE",
    "紫": "PURPLE",
    "青": "CYAN",
    "粉": "PINK",
    "棕": "BROWN",
}

# 关键动作全集（轨迹线）；其余动作仅在与关键词相关时保留
_TRACE_ACTIONS = {
    "measure_block_on_surface",
    "find_block_on_surface",
    "find_tray_detailed",
    "detect_blocks_with_evidence",
    "recheck_failed",
    "layer_diagnostic",
    "default_prior_fallback",
    "color_profile_suspect_stale",
    "search_observation_conflict",
    "obs_primary_fallback",
    "task_optical_centering",
    "pick_place",
    "placed",
    "place_failed",
    "skewed_block_accepted",
    "speak",
    "search_start",
    "search_found",
}


def newest_log() -> Path:
    logs = sorted(LOG_DIR.glob("2026*.log"), key=lambda p: p.stat().st_mtime)
    if not logs:
        sys.exit(f"无日志: {LOG_DIR}")
    return logs[-1]


def main() -> None:
    args = sys.argv[1:]
    if not args:
        sys.exit(__doc__)
    key = args[0]
    path = Path(args[1]) if len(args) > 1 else newest_log()
    keys = {key}
    if key in ZH:
        keys.update({ZH[key], key})
    elif key.isdigit():
        keys.update({f"第{key}步"})
    print(f"═══ 复检链追踪 key={key} ═══\n日志: {path.name}")
    n = 0
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        act, data = e.get("action", ""), str(e.get("data", ""))
        if act not in _TRACE_ACTIONS:
            continue
        related = any(k in data or k in act for k in keys)
        is_context = act in {"recheck_failed", "layer_diagnostic"} and not related
        if not (related or is_context):
            continue
        t = e.get("time", "?")[11:19]
        mod = e.get("module", "")
        text = data if len(data) <= 150 else data[:147] + "..."
        print(f"[{t}] {'●' if related else '○'} {mod}.{act}: {text}")
        n += 1
    print(
        f"共 {n} 条。判读：recheck_failed 看 failure=/expected/measured/容差门；"
        f"layer_diagnostic RMS>2mm 大面积出现=相机模型不符（FOV/标定）；"
        f"suspect_stale=档案与画面脱靶（现场重采该色）。"
    )


if __name__ == "__main__":
    main()
