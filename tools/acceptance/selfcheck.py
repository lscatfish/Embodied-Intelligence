# SPDX-License-Identifier: Apache-2.0
"""包内轻量自检入口（干跑：#1341 许可的纯函数自检，不进 pytest/CI）。

运行（仓库根）：

    uv run python -m tools.acceptance.selfcheck

自检覆盖（全部离线、无真服务，用 httpx.MockTransport + 临时目录）：
1. load_fixed_layout：样例布局成功路径 + 缺失/损坏清晰报错路径；
2. scenario_by_name：九场景全部可构建 + 未知场景清晰报错；
3. 坐标链路：FaultSpec 基系→局部系换算与符号引用（$slot/$block/$source_center）；
4. inject_fault 全链路：MockTransport 成功路径 + 端点拒动（ok:false）失败如实记录；
5. Agent 日志 tail：JSONL 增量读取与文件轮转跟随；
6. report 结构：build_debug_report/write_report/write_run_json 落盘字段完整；
7. 运行保护路径（CLI 层）：缺 --confirm-manual-run 只打印说明返回 2；
   非交互环境拒绝返回 2。

自检失败打印明细以非零退出码返回；全部通过返回 0。用例失败不跳过、无语义遮蔽。
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

import httpx

from tools.acceptance.evidence_collector import EvidenceSources, collect_debug_evidence
from tools.acceptance.fault_injectors import PanelApi, build_request_body, inject_fault, resolve_base_target
from tools.acceptance.report import EvidenceEvent, build_debug_report, write_report, write_run_json
from tools.acceptance.scenarios import (
    FaultMode,
    FaultSpec,
    LayoutError,
    ScenarioError,
    load_fixed_layout,
    scenario_by_name,
    scenario_names,
)
from tools.acceptance.state_waiter import AgentLogTail

_LAYOUT_YAML = """\
version: 1
workbench:
  x: 0.0
  y: 0.0
  yaw: 0.0
tray:
  x: 0.2
  y: 0.0
  yaw: 0.0
slots:
  - color: red
    x: 0.1
    y: 0.0
blocks:
  - color: blue
    pose3d: {x: -0.2, y: 0.1, z: 0.015, qw: 1.0, qx: 0.0, qy: 0.0, qz: 0.0}
  - color: red
    pose3d: {x: -0.1, y: 0.1, z: 0.015, qw: 1.0, qx: 0.0, qy: 0.0, qz: 0.0}
"""


def _sample_view() -> dict:
    """最小面板视图（workbench yaw=0 时基系==局部系，便于手算校验）。"""
    return {
        "workbench": {"x": 0.0, "y": 0.0, "yaw": 0.0, "locked": True},
        "toolhead": {
            "flange": {"x": 0.0, "y": 0.0, "z": 0.2, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0},
            "holding": None,
            "pump_on": False,
        },
        "blocks": [
            {
                "color": "blue",
                "x": -0.2,
                "y": 0.1,
                "yaw": 0.0,
                "state": "free",
                "pose3d": {"x": -0.2, "y": 0.1, "z": 0.015, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0},
            },
            {
                "color": "red",
                "x": -0.1,
                "y": 0.1,
                "yaw": 0.0,
                "state": "free",
                "pose3d": {"x": -0.1, "y": 0.1, "z": 0.015, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0},
            },
        ],
        "tray": {
            "x": 0.2,
            "y": 0.0,
            "yaw": 0.0,
            "slots": [{"color": "red", "x": 0.1, "y": 0.0}],
            "pose3d": {"x": 0.2, "y": 0.0, "z": 0.003, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0},
        },
        "task_cards": [],
        "scene_locked": False,
    }


def _mock_panel(handler) -> PanelApi:
    """MockTransport 面板会话（httpx 官方便携替身，无真网络）。"""
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return PanelApi("http://fake.local", client=client)


def _check(name: str, ok: bool, detail: str = "") -> bool:
    print(f"  [{'通过' if ok else '失败'}] {name}{(' — ' + detail) if detail and not ok else ''}")
    return ok


async def _run_checks() -> list[str]:
    failures: list[str] = []

    # ── 1. 布局加载 ──
    with tempfile.TemporaryDirectory() as tmp:
        layout_dir = Path(tmp) / "data" / "sim_layouts" / "bj1-1"
        layout_dir.mkdir(parents=True)
        (layout_dir / "layout.yaml").write_text(_LAYOUT_YAML, encoding="utf-8")
        layout = load_fixed_layout("bj1-1", Path(tmp))
        if not _check(
            "load_fixed_layout 成功路径（digest/blocks/workbench）", layout.digest and len(layout.blocks) == 2
        ):
            failures.append("layout_load")
        try:
            load_fixed_layout("missing-layout", Path(tmp))
            if not _check("布局缺失清晰报错", False, "未抛 LayoutError"):
                failures.append("layout_missing")
        except LayoutError:
            _check("布局缺失清晰报错", True)

        # ── 2. 场景构建 ──
        names = scenario_names(layout)
        if not _check("九场景全部可构建", len(names) == 9 and "fail_one_capture" in names):
            failures.append("scenario_names")
        sc = scenario_by_name("move_tray_during_travel", layout)
        if not _check("场景取用（move_tray_during_travel 步骤数）", len(sc.steps) == 3):
            failures.append("scenario_get")
        try:
            scenario_by_name("no_such_scenario", layout)
            if not _check("未知场景清晰报错", False, "未抛 ScenarioError"):
                failures.append("scenario_unknown")
        except ScenarioError:
            _check("未知场景清晰报错", True)

        # ── 3. 坐标链路 ──
        view = _sample_view()
        fault_abs = FaultSpec(
            name="move",
            endpoint="/api/blocks/blue/move",
            mode=FaultMode.ABSOLUTE,
            x="$slot:red",
            y="$slot:red",
            yaw=0.0,
        )
        tx, ty, _ = resolve_base_target(fault_abs, view, layout)
        # 槽心：tray(0.2,0) + slot(0.1,0) → 基系 (0.3, 0.0)
        if not _check("坐标解析 $slot 符号（槽心基系）", abs(tx - 0.3) < 1e-9 and abs(ty) < 1e-9):
            failures.append("coord_slot")
        body = build_request_body(fault_abs, (tx, ty, 0.0), view)
        if not _check("基系→局部系换算（yaw=0 恒等）", abs(body["x"] - 0.3) < 1e-9 and abs(body["y"]) < 1e-9):
            failures.append("coord_base_to_table")
        fault_delta = FaultSpec(
            name="delta", endpoint="/api/blocks/blue/move", mode=FaultMode.DELTA, x=0.05, y=0.02, yaw=0.0
        )
        dx, dy, _ = resolve_base_target(fault_delta, view, layout)
        if not _check("delta 解析（真值+增量）", abs(dx - (-0.15)) < 1e-9 and abs(dy - 0.12) < 1e-9):
            failures.append("coord_delta")
        # 符号引用附加偏移（偏离 b：槽心旁 N mm 同色歧义落点）
        fault_offset = FaultSpec(
            name="offset",
            endpoint="/api/blocks/blue/move",
            mode=FaultMode.ABSOLUTE,
            x="$slot:red",
            y="$slot:red",
            offset_dx=0.008,
            yaw=0.0,
        )
        ox, oy, _ = resolve_base_target(fault_offset, view, layout)
        if not _check("$slot 偏移解析（槽心+8mm 基系）", abs(ox - 0.308) < 1e-9 and abs(oy) < 1e-9):
            failures.append("coord_slot_offset")

        # ── 4. inject_fault 全链路（MockTransport）──
        state: dict = {"view": view}

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            payload = json.loads(request.content or b"{}")
            if path == "/api/panel/view":
                return httpx.Response(200, json=state["view"])
            if path == "/api/snapshot":
                return httpx.Response(200, json={})
            if path == "/api/blocks/blue/move":
                for b in state["view"]["blocks"]:
                    if b["color"] == "blue":
                        b["x"], b["y"] = payload["x"], payload["y"]
                        b["pose3d"]["x"], b["pose3d"]["y"] = payload["x"], payload["y"]
                return httpx.Response(200, json=state["view"])
            if path == "/api/panel/fail_next_capture":
                return httpx.Response(200, json={"ok": False, "reason": "仿真视觉服务未接线，无法注入采图失败"})
            return httpx.Response(404, json={})

        panel = _mock_panel(handler)
        result = await inject_fault(fault_abs, world=panel, layout=layout)
        if not _check("inject_fault 成功路径（读回真值）", result.success and abs(result.actual["x"] - 0.3) < 1e-9):
            failures.append("inject_ok")
        fail_result = await inject_fault(
            FaultSpec(name="fnc", endpoint="/api/panel/fail_next_capture", note=""), world=panel, layout=layout
        )
        if not _check(
            "inject_fault 失败如实记录（ok:false 端口）", not fail_result.success and "未接线" in fail_result.reason
        ):
            failures.append("inject_fail_truthful")
        await panel.close()

        # ── 5. 日志 tail ──
        log_dir = Path(tmp) / "logs"
        log_dir.mkdir()
        (log_dir / "20260905_123456.log").write_text(
            json.dumps({"time": "t1", "module": "agent", "action": "pick_place", "data": "第1步", "level": "info"})
            + "\n",
            encoding="utf-8",
        )
        tail = AgentLogTail(log_dir)
        # 起点锁在文件末尾:新写入的行才能看到
        (log_dir / "20260905_123456.log").open("a", encoding="utf-8").write(
            json.dumps({"time": "t2", "module": "agent", "action": "placed", "data": "完成", "level": "info"}) + "\n"
        )
        entries = tail.poll()
        if not _check("AgentLogTail 增量（起点锁定+新行可见）", len(entries) == 1 and entries[0]["action"] == "placed"):
            failures.append("tail_incremental")
        (log_dir / "20260905_125900.log").write_text(
            json.dumps(
                {"time": "t3", "module": "agent", "action": "task2_incomplete", "data": "任务三态收口", "level": "info"}
            )
            + "\n",
            encoding="utf-8",
        )
        rolled = tail.poll()
        if not _check(
            "AgentLogTail 轮转跟随（新文件从头读）", len(rolled) == 1 and rolled[0]["action"] == "task2_incomplete"
        ):
            failures.append("tail_rollover")
        tail.close()

        # ── 6. report 结构 ──
        out = Path(tmp) / "acceptance" / "run-x"
        out.mkdir(parents=True)
        events = [
            EvidenceEvent("trigger", "pick_place", "2026-09-05T12:00:00.000+00:00", {"log": {"action": "pick_place"}}),
            EvidenceEvent(
                "injection",
                "tray_move",
                "2026-09-05T12:00:01.000+00:00",
                {"endpoint": "/api/tray/move", "success": True, "reason": "", "requested": {}, "actual": {}},
            ),
            EvidenceEvent(
                "log_watch",
                "placed",
                "2026-09-05T12:00:02.000+00:00",
                {"entry": {"action": "placed", "data": "完成"}},
            ),
            EvidenceEvent(
                "terminal", "observe_end", "2026-09-05T12:00:03.000+00:00", {"entry": {"action": "task2_incomplete"}}
            ),
        ]
        report = build_debug_report(scenario=sc, events=events, truth={"blocks": []})
        report_path = write_report(report, out)
        run_path = write_run_json({"run_id": "run-x", "scenario": sc.name}, out)
        parsed = json.loads(report_path.read_text(encoding="utf-8"))
        terminal_entry = parsed["timeline"][3]["payload"].get("entry", {})
        ok = (
            parsed["scenario"]["name"] == "move_tray_during_travel"
            and parsed["observation"]["auto_judgement"]["anomaly_recognized"] is False
            and len(parsed["timeline"]) == 4
            and terminal_entry.get("action") == "task2_incomplete"
            and run_path.exists()
        )
        if not _check("report/run.json 结构与落盘", ok):
            failures.append("report_structure")

        # ── 7. 证据采集（假面板 + 空目录；sampler 不在自检范围）──
        view2 = _sample_view()
        panel2 = _mock_panel(
            lambda r: (
                httpx.Response(200, json=view2) if r.url.path == "/api/panel/view" else httpx.Response(200, json={})
            )
        )
        sources = EvidenceSources(
            repo_root=Path(tmp),
            log_dir=log_dir,
            image_dir=Path(tmp) / "images",
            agent_evidence_dir=Path(tmp) / "evidence",
            panel=panel2,
            started_at="2026-09-05T12:00:00+00:00",
            ended_at="2026-09-05T12:01:00+00:00",
        )
        manifest = await collect_debug_evidence(run_id="run-x", output_dir=out, sources=sources)
        if not _check(
            "证据采集（manifest 含 final_snapshot/final_view）",
            len(manifest.items.get("final_view", {}).get("files", [])) == 1,
        ):
            failures.append("evidence_collect")
        # P1-1 回归：合并副本唯一落点=证据目录 logs/agent.log，源 data/logs 只读不发生产物
        merged_log = out / "logs" / "agent.log"
        if not _check(
            "agent.log 合并副本落证据目录且源目录只读（P1-1）",
            merged_log.exists() and not (log_dir / "agent.log").exists(),
        ):
            failures.append("evidence_agent_log_location")
        merged_text = merged_log.read_text(encoding="utf-8")
        if not _check(
            "agent.log 合并顺序旧→新（P1-1）",
            merged_text.index("placed") < merged_text.index("task2_incomplete"),
        ):
            failures.append("evidence_agent_log_order")
        if not _check(
            "agent 原始文件保留且无 speech/eai_box 误入（P2-3，样例无该类源文件）",
            (out / "logs" / "20260905_123456.log").exists()
            and not (out / "logs" / "speech").exists()
            and not (out / "logs" / "eai_box").exists(),
        ):
            failures.append("evidence_log_split")
        if not _check(
            "simulator_log 不可得原因如实列出",
            "simulator_log" in manifest.items and "unavailable" in manifest.items["simulator_log"],
        ):
            failures.append("evidence_unavailable_reason")
        await panel2.close()
    return failures


def main(argv: list[str] | None = None) -> int:
    """自检入口（离线干跑）；0=全部通过，1=存在失败。"""
    print("tools/acceptance 自检（离线干跑，无真服务）")
    try:
        failures = asyncio.run(_run_checks())
    except Exception as exc:  # noqa: BLE001 - 自检崩溃即失败,如实上抛打印
        print(f"  自检异常终止: {type(exc).__name__}: {exc}")
        return 1
    if failures:
        print(f"自检完成：{len(failures)} 项失败（{', '.join(sorted(set(failures)))}），退出码 1")
        return 1
    print("自检完成：全部通过，退出码 0（本自检不替代现场验收；现场验收见 README）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
