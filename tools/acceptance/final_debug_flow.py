#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""人工确认入口：固定布局的一次异常注入与 Debug 证据采集（#1341/#1403）。

运行方式（仓库根）：:

    uv run python -m tools.acceptance.final_debug_flow \\
      --layout bj1-1 \\
      --scenario move_tray_during_travel \\
      --output-dir data/acceptance/<run-id> \\
      --confirm-manual-run

职责边界（#1341 定稿，违反即视为缺陷）：
- 场景/事件参数固定、脚本只注入一次；**不随机、不替操作员编排任务、不调用大模型**；
- 正常任务由操作员经现有系统（GUI/语音）启动；脚本只等待公开事件→注入→采集；
- 不把 simulator 真值注入 Agent（真值只作 debug/验收 oracle 落证据）；
- 不进 pytest/CI（本包文件名不以 test_ 开头，README 注明运行方式）。

运行保护（#1341 纪律 5）：
- 缺 ``--confirm-manual-run``：只打印说明，不连接、不注入；
- 检测到非交互环境（stdin 无 tty / CI 环境变量）：直接拒绝；
- 运行前打印 commit、layout、scenario、输出目录，并要求输入固定确认词
  （默认「确认人工验收运行」）；
- 不创建 PR、不改配置、不自动重抽任务卡、不自动重复场景。

约定与入口见 README.md；配置来源（--panel-url/log_dir/image_dir/evidence_dir）
默认值全部指向仓库根 data/ 下仿真器/Agent 的标准目录，可按现场环境覆盖。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from tools.acceptance.evidence_collector import EvidenceSources, SnapshotSampler, collect_debug_evidence, now_iso
from tools.acceptance.fault_injectors import PanelApi, PanelApiError, inject_fault
from tools.acceptance.report import (
    EXIT_INJECTION_OR_EVIDENCE_ISSUE,
    EXIT_OK,
    EXIT_USAGE_ERROR,
    EvidenceEvent,
    build_debug_report,
    write_report,
    write_run_json,
)
from tools.acceptance.scenarios import LayoutError, ScenarioError, load_fixed_layout, scenario_by_name
from tools.acceptance.state_waiter import StateWaiter, WaitTimeoutError

# 发布说明只进 stdout；确认词输入用 stderr 提示（管道下无 tty 已先行拒绝）
_DEFAULT_CONFIRM_WORD = "确认人工验收运行"
# 场景步骤触发点默认等待时长（秒）：人工调度任务可能慢，只影响等待不构成业务门
_DEFAULT_STEP_TIMEOUT_S = 600.0
# CI 环境变量黑名单（任一存在即视为非交互环境）
_CI_ENV_VARS = ("CI", "GITHUB_ACTIONS", "GITLAB_CI", "TF_BUILD", "JENKINS_URL")


def _print_usage_banner() -> None:
    print("─" * 72)
    print("人工异常注入与 Debug 证据采集（#1403）")
    print("")
    print("本工具只负责：等待公开事件 → 注入所选异常一次 → 采集证据 → 生成报告。")
    print("正常任务由操作员经现有系统（GUI/语音）启动；工具不替操作员编排任务、")
    print("不随机、不调用大模型、不回写配置。")
    print("")
    print("运行需要显式确认：")
    print("  uv run python -m tools.acceptance.final_debug_flow \\")
    print("      --layout bj1-1 --scenario <名> --output-dir data/acceptance/<run-id> \\")
    print("      --confirm-manual-run")
    print("")
    print("本次未提供 --confirm-manual-run：不连接服务、不注入任何事件。")
    print("─" * 72)


def _interactive_allowed(stdin: TextIO) -> bool:
    """交互环境判定：stdin 必须 tty 且无 CI 环境变量。"""
    if any(os.environ.get(k) for k in _CI_ENV_VARS):
        return False
    try:
        return stdin.isatty()
    except (AttributeError, ValueError):
        return False


def _git_commit(repo_root: Path) -> str:
    """当前工作树 commit（最短哈希）；失败显示为 unknown（证据不伪造）。"""
    try:
        out = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if out.returncode == 0:
            return out.stdout.strip()
    except OSError:
        pass
    return "unknown"


async def run_manual_debug_flow(
    *,
    layout_id: str = "bj1-1",
    scenario: str,
    output_dir: Path | None,
    confirm_manual_run: bool,
    repo_root: Path | None = None,
    panel_url: str = "http://127.0.0.1:8090",
    log_dir: Path | None = None,
    image_dir: Path | None = None,
    evidence_dir: Path | None = None,
    confirm_word: str = _DEFAULT_CONFIRM_WORD,
    input_fn: Callable[[str], str] | None = None,
    stdin: TextIO | None = None,
    step_timeout_s: float = _DEFAULT_STEP_TIMEOUT_S,
) -> int:
    """执行一次人工确认的异常注入 + 证据采集（返回退出码，见 report.EXIT_*）。

    ``confirm_manual_run`` 缺失时只打印说明返回 2（不连接不注入）；非交互环境
    直接拒绝返回 2；确认词不匹配返回 2。output_dir 缺省自动生成
    ``data/acceptance/<run-id>``（UTC 时间戳+场景名）。
    """
    # ── 运行保护 1：必需确认参数 ──
    if not confirm_manual_run:
        _print_usage_banner()
        return EXIT_USAGE_ERROR
    stdin = stdin or sys.stdin
    # ── 运行保护 2：非交互环境拒绝 ──
    if not _interactive_allowed(stdin):
        print(f"拒绝运行：检测到非交互环境（无 tty 或 CI 环境变量 {_CI_ENV_VARS}），本工具仅人工现场使用。")
        return EXIT_USAGE_ERROR

    repo_root = (repo_root or Path(__file__).resolve().parents[2]).resolve()
    # ── 布局（固定 bj1-1；缺失/损坏清晰报错，不静默回退）──
    try:
        layout = load_fixed_layout(layout_id, repo_root)
    except LayoutError as exc:
        print(f"布局错误：{exc}")
        return EXIT_USAGE_ERROR
    # ── 场景（名称不存在清晰报错）──
    try:
        scene = scenario_by_name(scenario, layout)
    except ScenarioError as exc:
        print(f"场景错误：{exc}")
        return EXIT_USAGE_ERROR

    # ── 运行前信息打印 + 固定确认词（#1341 纪律 5）──
    commit = await asyncio.to_thread(_git_commit, repo_root)
    run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}_{scene.name}"
    out_dir = (output_dir or repo_root / "data" / "acceptance" / run_id).resolve()
    print("─" * 72)
    print("运行前核对（人工验收）：")
    print(f"  仓库根         : {repo_root}")
    print(f"  git commit     : {commit}")
    print(f"  布局           : {layout_id}（{len(layout.blocks)} 块，digest={layout.digest}）")
    print(f"  场景           : {scene.name} — {scene.summary}")
    print(f"  适用任务       : {scene.task}（由操作员经现有系统启动，脚本不代启动）")
    print(f"  输出目录       : {out_dir}")
    print(f"  面板地址       : {panel_url}")
    print(f"  注入参数       : {scene.params_note}")
    print(f"  预期观察点     : {len(scene.expected_observations)} 条（详见报告）")
    print("─" * 72)
    ask = input_fn or (lambda prompt: input(prompt))
    answer = ask(f"\n请输入固定确认词 [{confirm_word}] 后回车继续（其它输入中止）：")
    if answer.strip() != confirm_word:
        print(f"确认词不匹配（收到：{answer.strip()!r}），本次运行中止。")
        return EXIT_USAGE_ERROR

    # ── 连接已启动的 simulator（面板公开通道）──
    panel = PanelApi(panel_url)
    try:
        await panel.view()
    except PanelApiError as exc:
        print(f"仿真面板不可达（{panel_url}）：{exc}")
        print("请先启动仿真器（embodied-sim）并确认面板端口；脚本不代启动、不重试。")
        return EXIT_USAGE_ERROR
    try:
        locked = await panel.scene_lock_status()
        if locked:
            print("警告：面板场景锁处于锁定态（裁判拖拽类注入会被 409 拒绝；注入失败将如实记录并退出码 1）。")
    except PanelApiError:
        print("警告：场景锁查询失败（不影响继续，注入结果按实记录）。")

    await asyncio.to_thread(out_dir.mkdir, parents=True, exist_ok=True)
    started_at = now_iso()
    events: list[EvidenceEvent] = []
    log_watch: list[dict] = []
    sampler = SnapshotSampler(panel, out_dir)
    waiter = StateWaiter(log_dir=log_dir or repo_root / "data" / "logs", panel=panel)
    injection_failed = False
    trigger_miss = False

    async with _ResourceGuard(sampler, waiter, panel):
        await sampler.start()
        # ── 逐步骤：等待公开事件 → 注入（按序）──────
        for step in scene.steps:
            try:
                event = await waiter.wait_for_trigger(step.trigger, timeout_s=step_timeout_s)
            except WaitTimeoutError as exc:
                events.append(EvidenceEvent("info", "trigger_miss", now_iso(), {"note": str(exc)}))
                print(f"[触发未达成] {step.trigger.name}：{exc}")
                trigger_miss = True
                break
            events.append(EvidenceEvent("trigger", event.name, event.wall_time, event.payload))
            print(f"[触发] {event.name}（source={event.source}）")
            for fault in step.faults:
                result = await inject_fault(fault, world=panel, layout=layout)
                events.append(
                    EvidenceEvent(
                        "injection",
                        result.name,
                        result.wall_time,
                        {
                            "endpoint": result.endpoint,
                            "success": result.success,
                            "reason": result.reason,
                            "requested": result.requested,
                            "actual": result.actual,
                        },
                    )
                )
                if result.success:
                    print(f"[注入] {result.name} → 成功（{result.endpoint}）")
                else:
                    print(f"[注入] {result.name} → 失败：{result.reason or '未知原因'}")
                    injection_failed = True

        # ── 观察窗口：注入后收集日志直至终止事件/超时 ──
        terminal = await waiter.collect_until(scene.observe_until, log_watch, timeout_s=scene.observe_timeout_s)
        for entry in log_watch:
            events.append(
                EvidenceEvent(
                    "log_watch",
                    str(entry.get("action", "")),
                    str(entry.get("time", "")),
                    {"entry": {"action": entry.get("action", ""), "data": str(entry.get("data", ""))[:200]}},
                )
            )
        if terminal is not None:
            events.append(EvidenceEvent("terminal", terminal.name, terminal.wall_time, terminal.payload))
            print(f"[观察收口] 终止事件：{terminal.payload.get('entry', {}).get('action')}")
        else:
            events.append(
                EvidenceEvent(
                    "info",
                    "observe_timeout",
                    now_iso(),
                    {"note": f"观察窗口超时 {scene.observe_timeout_s}s（不计业务失败）"},
                )
            )
            print(f"[观察超时] 窗口 {scene.observe_timeout_s}s 未见收口日志（如实记录，非业务失败门）")

        # ── 恢复动作（如 hide_block_temporarily 的回移）──
        for fault in scene.restore:
            result = await inject_fault(fault, world=panel, layout=layout)
            events.append(
                EvidenceEvent(
                    "restore",
                    result.name,
                    result.wall_time,
                    {
                        "endpoint": result.endpoint,
                        "success": result.success,
                        "reason": result.reason,
                        "requested": result.requested,
                        "actual": result.actual,
                    },
                )
            )
            print(f"[恢复] {result.name} → {'成功' if result.success else '失败: ' + result.reason}")
            if not result.success:
                injection_failed = True

        await sampler.stop()

        # ── 证据采集 + 最终真值 ──
        try:
            truth = await panel.snapshot()
        except PanelApiError as exc:
            print(f"[证据缺失] 最终快照不可达：{exc}")
            truth = {"unavailable": str(exc)}
            injection_failed = True
        ended_at = now_iso()
        sources = EvidenceSources(
            repo_root=repo_root,
            log_dir=log_dir or repo_root / "data" / "logs",
            image_dir=image_dir or repo_root / "data" / "images",
            agent_evidence_dir=evidence_dir or repo_root / "data" / "evidence",
            panel=panel,
            started_at=started_at,
            ended_at=ended_at,
        )
        manifest = await collect_debug_evidence(run_id=run_id, output_dir=out_dir, sources=sources)
        if "agent_log" not in manifest.items or not manifest.items["agent_log"].get("files"):
            injection_failed = True
            print("[证据缺失] Agent 日志未采集到")

        report = build_debug_report(scenario=scene, events=events, truth=truth)
        report["exit_code"] = EXIT_INJECTION_OR_EVIDENCE_ISSUE if (injection_failed or trigger_miss) else EXIT_OK
        report["evidence_index"] = {
            "manifest": manifest.to_dict(),
            "output_dir": str(out_dir),
            "snapshot_count": sampler.count,
        }
        await asyncio.to_thread(write_report, report, out_dir)
        await asyncio.to_thread(
            write_run_json,
            {
                "run_id": run_id,
                "layout_id": layout.layout_id,
                "layout_digest": layout.digest,
                "scenario": scene.name,
                "started_at": started_at,
                "ended_at": ended_at,
                "git_commit": commit,
                "panel_url": panel_url,
                "config_note": {
                    "layout_yaml": str(layout.yaml_path),
                    "note": "运行配置未改动（#1341：脚本不改配置/不重抽任务卡）；布局指纹见 layout_digest",
                },
            },
            out_dir,
        )
        exit_code = report["exit_code"]
        print("─" * 72)
        print(f"运行结束：{scene.name} @ {out_dir}")
        print(f"  注入结果     : {'存在失败（见 report.json）' if injection_failed else '全部成功'}")
        print(f"  触发达成     : {'否（等待超时）' if trigger_miss else '是'}")
        print(f"  快照采样     : {sampler.count} 条")
        print(f"  退出码       : {exit_code}（0=本次注入与采集完整；1=注入失败/触发未达成/证据缺失；2=用法错误）")
        print("  注意：退出码不等价于 pytest 通过；任务对错由人工对照 GUI/语音复核。")
        return exit_code


class _ResourceGuard:
    """清理上下文：保证 sampler/waiter/panel 资源释放（失败路径同样干净）。"""

    def __init__(self, sampler: SnapshotSampler, waiter: StateWaiter, panel: PanelApi) -> None:
        self._sampler = sampler
        self._waiter = waiter
        self._panel = panel

    async def __aenter__(self) -> None:
        return self

    async def __aexit__(self, *_exc) -> None:
        await self._sampler.stop()
        self._waiter.close()
        await self._panel.close()


def main(argv: list[str] | None = None) -> int:
    """CLI 入口（python -m tools.acceptance.final_debug_flow）。"""
    parser = argparse.ArgumentParser(
        prog="final_debug_flow",
        description="人工异常注入与 Debug 证据采集（#1403）：等待公开事件 → 注入一次 → 采集证据 → 生成报告",
    )
    parser.add_argument("--layout", default="bj1-1", help="固定布局 id（当前仅 bj1-1）")
    parser.add_argument("--scenario", required=True, help="场景名（见 README 场景表）")
    parser.add_argument("--output-dir", default=None, help="输出目录（缺省 data/acceptance/<run-id>）")
    parser.add_argument("--confirm-manual-run", action="store_true", help="人工确认开关：缺失则不连接不注入")
    parser.add_argument("--panel-url", default="http://127.0.0.1:8090", help="仿真面板地址（缺省 8090）")
    parser.add_argument("--confirmed-word", default=_DEFAULT_CONFIRM_WORD, help="固定确认词（默认：确认人工验收运行）")
    parser.add_argument(
        "--step-timeout", type=float, default=_DEFAULT_STEP_TIMEOUT_S, help="单个触发点等待上限（秒，默认 600）"
    )
    parser.add_argument("--log-dir", default=None, help="Agent 日志目录（缺省仓库根 data/logs）")
    parser.add_argument("--image-dir", default=None, help="simulator 采图目录（缺省仓库根 data/images）")
    parser.add_argument("--evidence-dir", default=None, help="Agent 证据目录（缺省仓库根 data/evidence）")
    args = parser.parse_args(argv)
    return asyncio.run(
        run_manual_debug_flow(
            layout_id=args.layout,
            scenario=args.scenario,
            output_dir=Path(args.output_dir) if args.output_dir else None,
            confirm_manual_run=args.confirm_manual_run,
            panel_url=args.panel_url,
            log_dir=Path(args.log_dir) if args.log_dir else None,
            image_dir=Path(args.image_dir) if args.image_dir else None,
            evidence_dir=Path(args.evidence_dir) if args.evidence_dir else None,
            confirm_word=args.confirmed_word,
            step_timeout_s=args.step_timeout,
        )
    )


if __name__ == "__main__":
    sys.exit(main())
