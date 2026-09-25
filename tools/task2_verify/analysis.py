# SPDX-License-Identifier: Apache-2.0
"""任务二验证误差归因与报告（2026-09-25）。

- 逐步落点误差：完成步 |块心 − 槽心|（基系 mm）；未完成步收集诚实原因。
- e×旋转预测：贴块锚定误差 e 经腕部旋转 δ 暴露的落点残差
  ‖(I−Rz(δ))·e‖ = 2·sin(δ/2)·‖e‖（docs/任务二全流程与误差修正体系.md §3.4；
  2026-09-25 仿真五臂实跑在 |e| 0.38→1.71mm 全程吻合，devlog 同日）。
- 场景结果与 JSON 报告（场景失败记录后继续，汇总呈现——暴露问题，不拦跑）。
"""

from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass, field
from pathlib import Path

from robot_protocol.colors import to_zh
from simulator.world.entities import SLOT_COLORS


def placement_rows(world, outcomes) -> list[dict]:
    """逐步结果：完成步记 |块心−槽心| mm；未完成步记原因（诚实暴露）。"""
    rows = []
    for outcome in outcomes:
        zh_src = outcome.source_color
        block = next(b for b in world.blocks if to_zh(b.color.value) == zh_src)
        row = {"seq": outcome.seq, "src": zh_src, "tgt": outcome.target_color, "status": outcome.status}
        if outcome.status == "completed":
            slot_color = next(c for c in SLOT_COLORS if to_zh(c.value) == outcome.target_color)
            sx, sy = world.table_to_base(*world.tray.slot_center(slot_color))
            pose = world.block_pose(block)
            row["err_mm"] = round(math.hypot(pose.x - sx, pose.y - sy) * 1000.0, 3)
        else:
            row["reason"] = outcome.reason
        rows.append(row)
    return rows


def summarize_rows(rows: list[dict]) -> dict:
    completed = [r["err_mm"] for r in rows if "err_mm" in r]
    return {
        "completed": len(completed),
        "total": len(rows),
        "err_mean_mm": round(sum(completed) / len(completed), 3) if completed else None,
        "err_max_mm": max(completed) if completed else None,
    }


def e_rotation_pred_mm(e_mm: tuple[float, float], delta_deg: float) -> float:
    """e×旋转预测落点残差（mm）：2·sin(δ/2)·‖e‖。"""
    return 2.0 * math.sin(math.radians(delta_deg) / 2.0) * math.hypot(*e_mm)


@dataclass
class ScenarioResult:
    name: str
    description: str = ""
    ok: bool = True
    summary: list[str] = field(default_factory=list)  # 控制台逐行结论
    detail: dict = field(default_factory=dict)  # 进 JSON 报告的结构化结果
    error: str | None = None  # 场景失败（AssertionError 等）的诊断全文
    wall_s: float = 0.0


def write_report(results: list[ScenarioResult], out_dir: Path) -> Path:
    """JSON 报告落盘并打印汇总表。"""
    payload = {
        "results": [
            {
                "name": r.name,
                "description": r.description,
                "ok": r.ok,
                "summary": r.summary,
                "detail": r.detail,
                "error": r.error,
                "wall_s": r.wall_s,
            }
            for r in results
        ],
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "report.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n═══ 任务二验证汇总 ═══")
    for r in results:
        mark = "PASS" if r.ok else "FAIL"
        print(f"[{mark}] {r.name}（{r.wall_s:.0f}s）")
        for line in r.summary:
            print(f"       {line}")
        if r.error:
            head = r.error.splitlines()[0] if r.error.splitlines() else r.error[:200]
            print(f"       错误首行: {head}")
    failed = sum(1 for r in results if not r.ok)
    print(f"共 {len(results)} 场景：{len(results) - failed} 过 / {failed} 败；报告 {path}")
    return path
