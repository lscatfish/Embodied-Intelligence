# SPDX-License-Identifier: Apache-2.0
"""赛场急救 · 一局速览：解析 Agent 日志，一屏看全步骤结果/复检失败/颜色链事件/语音/错误。

用法：
    uv run python tools/field_game_report.py              # 最新一局
    uv run python tools/field_game_report.py <日志路径>    # 指定日志
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001 - 控制台不支持 utf-8 时退默认
    pass

LOG_DIR = Path(__file__).resolve().parents[1] / "data" / "logs"

# 关心的动作 → 归类
_RECHECK_ACTIONS = {"recheck_failed"}
_COLOR_ACTIONS = {
    "color_profile_suspect_stale",
    "default_prior_fallback",
    "search_observation_conflict",
    "obs_primary_fallback",
    "search_start",
    "search_found",
    "skewed_block_accepted",
}


def newest_log() -> Path:
    logs = sorted(LOG_DIR.glob("2026*.log"), key=lambda p: p.stat().st_mtime)
    if not logs:
        sys.exit(f"无日志: {LOG_DIR}")
    return logs[-1]


def load(path: Path) -> list[dict]:
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def main() -> None:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else newest_log()
    events = load(path)
    if not events:
        sys.exit(f"日志为空/无 JSON 行: {path}")
    print("═══ 一局速览 ═══")
    print(f"日志: {path.name}   事件 {len(events)} 条")
    print(f"时间: {events[0]['time'][11:19]} → {events[-1]['time'][11:19]}")

    step_lines: list[str] = []
    cur_step: str | None = None
    cur_has_outcome = False
    rechecks: list[str] = []
    layers: list[str] = []
    color_events: list[str] = []
    speech_texts: list[str] = []
    speech_errors: list[str] = []
    error_counter: Counter[tuple[str, str]] = Counter()
    error_samples: dict[tuple[str, str], str] = {}

    for e in events:
        t = e.get("time", "?")[11:19]
        mod, act, data, level = e.get("module", ""), e.get("action", ""), str(e.get("data", "")), e.get("level", "")
        if act == "pick_place":
            if cur_step is not None and not cur_has_outcome:
                step_lines.append(f"    [{t}] ⚠ 无完成/失败记录（跳过或中止）")
            cur_step, cur_has_outcome = data, False
            step_lines.append(f"[{t}] ▶ {data}")
        elif act == "placed":
            cur_has_outcome = True
            step_lines.append(f"    [{t}] ✅ {data}")
        elif act == "place_failed":
            cur_has_outcome = True
            step_lines.append(f"    [{t}] ❌ {data}")
        elif act in _RECHECK_ACTIONS:
            rechecks.append(f"[{t}] {data}")
        elif act == "layer_diagnostic":
            layers.append(f"[{t}] {data}")
        elif act in _COLOR_ACTIONS:
            color_events.append(f"[{t}] {act}: {data}")
        elif act in ("speak", "speak_file"):
            speech_texts.append(f"[{t}] {data}")
        elif act == "speak_error":
            speech_errors.append(f"[{t}] {data[:80]}")
        elif level == "error":
            key = (mod, act)
            error_counter[key] += 1
            error_samples.setdefault(key, f"[{t}] {data[:80]}")
    if cur_step is not None and not cur_has_outcome:
        step_lines.append("    [末尾] ⚠ 无完成/失败记录（跳过或中止）")

    n_ok = sum(1 for _l in step_lines if "✅" in _l)
    n_bad = sum(1 for _l in step_lines if "❌" in _l)
    print(f"\n── 步骤（完成 {n_ok} / 失败 {n_bad}）──")
    print("\n".join(step_lines) or "（无装配步骤）")

    if rechecks:
        print(f"\n── 复检失败明细（{len(rechecks)}）──")
        print("\n".join(rechecks))
    if layers:
        print(f"\n── 层判别（{len(layers)}，全部为诊断不判失败）──")
        print("\n".join(layers[-6:]))
        if len(layers) > 6:
            print(f"…另 {len(layers) - 6} 条略")
    if color_events:
        print(f"\n── 颜色链事件（{len(color_events)}）──")
        print("\n".join(color_events))
    if speech_errors:
        print(f"\n── 语音失败（{len(speech_errors)}；语音为可选模块不影响业务）──")
        print("\n".join(speech_errors))
    if speech_texts:
        print(f"\n── 播报原文（{len(speech_texts)}）──")
        print("\n".join(speech_texts))
    if error_counter:
        print("\n── error 级事件（按类型计数）──")
        for (mod, act), n in error_counter.most_common(10):
            print(f"  {n:>4}× {mod}.{act}  例: {error_samples[(mod, act)]}")
    print(
        "\n提示: 复检失败看『复检失败明细』的字段——failure= 类型 / expected vs measured / 容差门；"
        "层判别 RMS 大面积 >2mm = 相机模型与画面不符（查 FOV/标定）。"
    )


if __name__ == "__main__":
    main()
