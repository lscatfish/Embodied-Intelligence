# SPDX-License-Identifier: Apache-2.0
"""赛场急救 · 环境自检：一屏确认当前是实机/仿真哪套配置、标定关键位、代码版本。

用法：
    uv run python tools/field_env_check.py
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass


def env_val(key: str) -> str | None:
    path = ROOT / ".env"
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip()
    return None


def main() -> None:
    print("═══ 环境自检 ═══")
    host = env_val("ROBOT_HOST") or "?"
    backend = env_val("VISION_CAPTURE_BACKEND") or "?"
    image_dir = env_val("IMAGE_DIR") or "?"
    mode = "仿真" if host.startswith("127.0.0.1") else "实机"
    print(f"ROBOT_HOST={host} → 判定【{mode}】")
    print(f"VISION_HOST={env_val('VISION_HOST') or '?'}  SPEECH_URL={env_val('SPEECH_URL') or '?'}")
    print(f"CAPTURE_BACKEND={backend}   IMAGE_DIR={image_dir}")

    wp = ROOT / "runtime_config" / "waypoints.json"
    if wp.exists():
        data = json.loads(wp.read_text(encoding="utf-8"))
        entry = data.get("target_area_obs") if isinstance(data, dict) else None
        if isinstance(entry, dict) and "z" in entry:
            z = entry["z"]
            verdict = "实机 ✓（桌面 +66.5mm）" if z > 0.35 else "仿真 ⚠（z 压在桌面）"
            print(f"waypoints target_area_obs z={z} → {verdict}")
        else:
            print("⚠ waypoints 里没找到 target_area_obs（结构变化，人工看一眼）")
    else:
        print("⚠ runtime_config/waypoints.json 缺失")

    colors = ROOT / "runtime_config" / "calibration" / "colors"
    present = sorted(p.name for p in colors.glob("*.json")) if colors.exists() else []
    print(f"颜色档案: {present or '⚠ 无'}")

    profile = ROOT / "data" / "sim_profiles" / "default.yaml"
    if profile.exists():
        for line in profile.read_text(encoding="utf-8", errors="replace").splitlines():
            if "horizontal_fov_deg" in line:
                print(f"仿真 FOV: {line.strip()}（标定值 47.896）")

    try:
        branch = subprocess.run(
            ["git", "branch", "--show-current"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
        head = subprocess.run(
            ["git", "log", "--oneline", "-1"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.splitlines()
        print(f"git: {branch} @ {head}   未提交变更 {len(dirty)} 个文件")
        if dirty:
            for d in dirty[:5]:
                print(f"    {d}")
    except Exception:  # noqa: BLE001 - git 不可用时跳过
        pass


if __name__ == "__main__":
    main()
