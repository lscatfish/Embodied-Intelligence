"""Demo replay launcher — good visual pacing, IO skipped.

Self-contained entry for run_demo.bat. Resolves the repo root from its own
location (so it works regardless of CWD), reuses build_plan from main.py,
and always replays with --skip-io + a fixed --delay for a smooth "working"
look. Pure stdlib.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MAIN_PY = REPO_ROOT / "tools" / "robot_replay" / "main.py"
DEFAULT_TIMELINE = REPO_ROOT / "tests" / "data" / "pack4_task2" / "timeline.json"

# Import build_plan/run from the sibling main.py so we don't duplicate logic.
if str(REPO_ROOT / "tools" / "robot_replay") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools" / "robot_replay"))
from main import build_plan, run  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Demo replay: smooth pacing, IO skipped. For run_demo.bat."
    )
    parser.add_argument("--timeline", type=Path, default=DEFAULT_TIMELINE, help="timeline.json 路径")
    parser.add_argument("--host", default="192.168.165.100", help="虚拟机 IP")
    parser.add_argument("--port", type=int, default=8888, help="Lua 服务端端口")
    parser.add_argument("--delay", type=float, default=0.8, help="命令间隔秒")
    args = parser.parse_args(argv)

    timeline = args.timeline
    if not timeline.is_absolute():
        timeline = REPO_ROOT / timeline

    if not timeline.exists():
        print(f"错误: timeline 不存在: {timeline}", file=sys.stderr)
        return 2
    if not MAIN_PY.exists():
        print(f"错误: 未找到 {MAIN_PY}", file=sys.stderr)
        return 2

    try:
        plan = build_plan(timeline, skip_io=True)
    except (KeyError, ValueError) as exc:
        print(f"错误: 解析 timeline 失败: {exc}", file=sys.stderr)
        return 2

    run(plan, host=args.host, port=args.port, send=True, delay=args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
