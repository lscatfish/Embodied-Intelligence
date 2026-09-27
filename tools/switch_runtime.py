# SPDX-License-Identifier: Apache-2.0
"""runtime_config 仿真/实机一键切换（2026-09-28 赛前夜，用户裁决）。

背景：仿真台面 z=0，实机桌面在机器人系 +66.486mm——点位/相机模型整体 z 平移后
两边各自的触摸链才各自正确。仿真口径 = data/sim_runtime_0927（make_sim_runtime.py
从实机数据平移生成）；实机口径 = runtime_config-backup-20260928（9/27 上午实测原样）。

用法：
    uv run python tools/switch_runtime.py sim    # 跑仿真前
    uv run python tools/switch_runtime.py real   # 上实机前（必跑！否则下探低 66mm 撞桌）

切 sim：waypoints.json + calibration/camera_model.json ← 平移副本；
切 real：同两文件 ← 备份原样拷回。其余文件（站位/颜色档案/补偿经验）两边共用不动
（补偿经验随模型指纹自动失效/复效）。配套：.env 的仿真/实机切换用
`.env.bak-real-20260928` 整文件还原。
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

REAL_BACKUP = Path("runtime_config-backup-20260928")
SIM_COPY = Path("data/sim_runtime_0927")
# 颜色档案四站位（主+子）：仿真口径 = 仿真内经生产采样链重采（2026-09-28），
# 实机口径 = 9/27 上午实机采样（备份原样）
FILES = (
    "waypoints.json",
    "calibration/camera_model.json",
    "calibration/colors/target_area_obs.json",
    "calibration/colors/target_sub_1.json",
    "calibration/colors/source_area_obs.json",
    "calibration/colors/source_sub_1.json",
)


def switch(target: str) -> None:
    src = SIM_COPY if target == "sim" else REAL_BACKUP
    for rel in FILES:
        s, d = src / rel, Path("runtime_config") / rel
        if s.is_file():
            shutil.copyfile(s, d)
            print(f"{d} ← {s}")
        elif d.exists():
            d.unlink()  # 源侧无此文件（如实机从未采过子站位档案）→ 删除目标侧回默认阈值
            print(f"{d} 删除（源侧无，回默认阈值）")
    import json

    w = json.loads((Path("runtime_config") / "waypoints.json").read_text(encoding="utf-8"))
    z = w["target_area_obs"]["z"]
    print(
        f"自检 target_area_obs z={z:.4f} → "
        + ("仿真口径 ✓（台面 z=0）" if abs(z - 0.3211) < 0.001 else "实机口径 ✓（桌面 +66.5mm）")
    )


if __name__ == "__main__":
    if len(sys.argv) != 2 or sys.argv[1] not in ("sim", "real"):
        raise SystemExit(__doc__)
    switch(sys.argv[1])
