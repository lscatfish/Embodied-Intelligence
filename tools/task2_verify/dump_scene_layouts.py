# SPDX-License-Identifier: Apache-2.0
"""一次性场景摆场 dump：进程内执行场景函数至 run_card 截获，固化黑盒场景表。

产出 ``scene_layouts.json``：每场景注入前世界终态（块/托盘工作台局部系）、
任务卡、步间裁判动作（judge）——黑盒驱动按表布场/注入/挂步间钩子，摆场逻辑
零复制（执行的是 rig 场景函数本体）。f1 直驱 orchestrator 不经 run_card，
按 finals rig 构建态 + ASSEMBLY_1_1 特判 dump。

用法（GPU，~10min）::

    uv run python tools/task2_verify/dump_scene_layouts.py
"""

from __future__ import annotations

import asyncio
import json
import shutil
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(REPO / "tests" / "embodied_agent" / "agent"))
sys.path.insert(0, str(REPO / "tests" / "embodied_agent" / "speech"))

import scenarios  # noqa: E402
from analysis import ScenarioResult  # noqa: E402
from harness import (  # noqa: E402
    ASSEMBLY_1_1,
    TEMPLATE_RIG,
    build_chain_rig,
    build_finals_rig,
    default_runtime_config_root,
)

DUMP: dict[str, dict] = {}
_OUT = Path(__file__).resolve().parent / "scene_layouts.json"


class StopSceneError(Exception):
    """在 run_card 截获点终止场景函数。"""


def _world_state(world) -> dict:
    return {
        "blocks": [{"color": b.color.name, "x": b.x, "y": b.y, "yaw": b.yaw} for b in world.blocks],
        "tray": {"x": world.tray.x, "y": world.tray.y, "yaw": world.tray.yaw},
    }


def _card(tasks) -> list[dict]:
    return [
        {"seq": t.seq, "block_color": t.block_color, "target_kind": t.target_kind, "target_color": t.target_color}
        for t in tasks
    ]


def _judges(judge) -> list[dict]:
    return [
        {"seq": seq, "kind": a.kind, "color": a.color, "x": a.x_m, "y": a.y_m, "yaw": a.yaw_rad}
        for seq, actions in (judge or {}).items()
        for a in actions
    ]


async def _capture(ns, scene_name: str, tasks, judge) -> None:
    DUMP[scene_name] = {**_world_state(ns.rig.world), "card": _card(tasks), "judges": _judges(judge)}
    d = DUMP[scene_name]
    print(f"[dump] {scene_name}: 块{len(d['blocks'])} 卡{len(d['card'])}步 judge{len(d['judges'])}", flush=True)
    _OUT.write_text(json.dumps(DUMP, ensure_ascii=False, indent=1), encoding="utf-8")
    raise StopSceneError


async def _fake_run_card(ns, scene_name, tasks, *, judge=None):
    await _capture(ns, scene_name, tasks, judge)


async def _fake_run_card_partial(ns, scene_name, tasks, *, judge=None):
    await _capture(ns, scene_name, tasks, judge)
    return (), None


# 直驱 orchestrator 的 finals 场景（split 系）：摆场在 emit_wakeup 前完成、
# 卡挂 ctx.ai（MockAI）——截获点为 speech.emit_wakeup（f1 已按构建态特判）
_DIRECT_DRIVE = frozenset(
    {"split_mirror_7blocks", "split_hazard_red_a", "split_cross_red_green_a", "split_hazard_purple_profiled_b"}
)


def _patch_direct_drive(ns, scene_name: str) -> None:
    async def _wakeup() -> None:
        tasks = list(getattr(ns.ctx.ai, "_assembly_tasks", ()) or ())
        DUMP[scene_name] = {**_world_state(ns.rig.world), "card": _card(tasks), "judges": []}
        d = DUMP[scene_name]
        print(f"[dump] {scene_name}: 直驱截获 块{len(d['blocks'])} 卡{len(d['card'])}步", flush=True)
        _OUT.write_text(json.dumps(DUMP, ensure_ascii=False, indent=1), encoding="utf-8")
        raise StopSceneError

    ns.speech.emit_wakeup = _wakeup


async def main() -> None:
    if _OUT.exists():
        DUMP.update(json.loads(_OUT.read_text(encoding="utf-8")))
    scenarios.run_card = _fake_run_card
    scenarios.run_card_partial = _fake_run_card_partial
    root = default_runtime_config_root(TEMPLATE_RIG)
    base = REPO / "data" / "task2_verify" / f"scene_dump_rig_{time.strftime('%H%M%S')}"
    chain = await build_chain_rig(root, base / "chain")
    snapshot = base / "chain" / "model_snapshot.json"
    shutil.copyfile(chain.rig.store.path, snapshot)
    try:
        for name, spec in scenarios.SCENARIOS.items():
            if name in DUMP and name not in _DIRECT_DRIVE:
                continue
            if name == "f1_finals_single_stack":
                # f1 直驱 orchestrator 不经 run_card：finals rig 构建态 + ASSEMBLY_1_1
                ns = await build_finals_rig(chain, root, base / "finals_f1", model_store_src=snapshot)
                try:
                    DUMP[name] = {**_world_state(ns.rig.world), "card": _card(ASSEMBLY_1_1), "judges": []}
                    print(f"[dump] {name}: 特判（finals 构建态 + 1+1 卡）", flush=True)
                finally:
                    await ns.rig.aclose()
                continue
            try:
                ns = chain
                if spec["rig"] == "finals":
                    ns = await build_finals_rig(chain, root, base / f"finals_{name}", model_store_src=snapshot)
                if name in _DIRECT_DRIVE:
                    _patch_direct_drive(ns, name)
                await spec["fn"](ns, ScenarioResult(name=name, description=spec["desc"]))
                print(f"[warn] {name} 未截获（场景未按预期触达）", flush=True)
            except StopSceneError:
                pass
            finally:
                if spec["rig"] == "finals" and ns is not chain:
                    await ns.rig.aclose()
    finally:
        await chain.rig.aclose()
    _OUT.write_text(json.dumps(DUMP, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"共 dump {len(DUMP)} 场景 → {_OUT.name}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
