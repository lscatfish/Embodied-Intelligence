# SPDX-License-Identifier: Apache-2.0
"""结构化 debug 报告与退出码（#1341 纪律 6/7：证据索引/失败阶段/人工复核位）。

``build_debug_report`` 把运行全部证据（时间线事件、注入结果、观察窗口日志、
最终真值）收敛为一份可读 JSON；判定部分只做**关键词初判**（anomaly_recognized /
recovery_attempted / inferred_failure_stage），明确标注为自动推断，真实结论由
操作员现场对照 GUI/语音复核（``operator_verdict`` 字段保留）。

退出码（README 同步，不等价于 pytest 通过）：
- 0：本次注入与证据采集完整完成（不评判任务对错）；
- 1：注入失败/触发未达成/证据缺失（如实反映，供人工处理）；
- 2：用法错误（缺确认参数/非交互环境/确认词不匹配/场景或布局错误）。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from tools.acceptance.scenarios import TERMINAL_ACTION_PATTERN, FaultScenario

# 退出码（README 同步）
EXIT_OK = 0
EXIT_INJECTION_OR_EVIDENCE_ISSUE = 1
EXIT_USAGE_ERROR = 2

# 异常感知日志（Agent JSONL action 关键词正则；判定初判用，人工复核为主）
# 词表对账（终审 Standards P2）：生产单步日志动作 = placement_anomaly（入槽复检，
# step.py::_confirm_placement）与 stack_placement_anomaly（叠放复检）——旧词
# placement_anomalous 只存在于 TaskActivityKind（GUI Socket.IO 事件词表，不落
# JSONL），不得再使用
_ANOMALY_ACTIONS = re.compile(
    r"^(board_recheck_moved|placement_anomaly|stack_placement_anomaly|block_locate_failed|"
    r"support_not_placed|"
    r"height_unresolved|height_ensure_failed|height_manual_missing|bootstrap_failed|"
    r"(task1|task2)_capture_fail|(task1|task2)_ai_fail|(task1|task2)_error|recovery_.*)"
)
# 恢复行动日志
_RECOVERY_ACTIONS = re.compile(r"^recovery_")
# 观察收口正则（唯一实现在 scenarios.TERMINAL_ACTION_PATTERN，本模块引用：
# 与生产侧日志逐条核对——任务完成无 JSONL 收口日志，失败/不完整收口 action 见
# scenarios 处注释；同一功能禁止重复实现，评审 P3-4）
_TERMINAL_ACTIONS = re.compile(TERMINAL_ACTION_PATTERN)
# 失败阶段映射（按首个命中日志 action）
_STAGE_HINTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"^(task1|task2)_capture_fail$"), "采图失败（任务卡/CAPTURE 回执 FAILED）"),
    (re.compile(r"^(task1|task2)_ai_fail$"), "AI 识别/解析失败"),
    (re.compile(r"^bootstrap_failed$"), "托盘区探索失败"),
    (re.compile(r"^height_unresolved|height_ensure_failed|height_manual_missing"), "高度测量/档案缺失"),
    (re.compile(r"^block_locate_failed"), "源区块定位失败（零候选/不唯一）"),
    (re.compile(r"^support_not_placed"), "承载方块未确认，叠放中止"),
    (re.compile(r"^recovery_"), "恢复/回收阶段"),
    (re.compile(r"^board_recheck_moved|placement_anomaly|stack_placement_anomaly"), "放置复检异常"),
    (re.compile(r"^task2_error|task1_error"), "任务异常复位"),
]


@dataclass(frozen=True)
class EvidenceEvent:
    """运行全程一条证据事件（时间线单元；来源=触发/注入/观察/恢复/信息）。"""

    kind: str  # trigger | injection | restore | observe_end | terminal | info
    name: str
    wall_time: str
    payload: dict[str, Any] = field(default_factory=dict)


def _wall_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _timeline_from_events(events: Sequence[EvidenceEvent]) -> list[dict]:
    return [{"kind": e.kind, "name": e.name, "wall_time": e.wall_time, "payload": e.payload} for e in events]


def _observed_log_actions(events: Sequence[EvidenceEvent]) -> list[dict]:
    """观察窗口内的 Agent 日志 action 序列（来自 log_watch/terminal 事件负载）。"""
    out: list[dict] = []
    for e in events:
        if e.kind == "log_watch" and isinstance(e.payload, dict):
            entry = e.payload.get("entry") or {}
            if entry.get("action"):
                out.append({"action": entry["action"], "time": entry.get("time", ""), "data": entry.get("data", "")})
        if e.kind == "terminal":
            entry = e.payload.get("entry") or {}
            if entry.get("action"):
                out.append({"action": entry["action"], "time": entry.get("time", ""), "data": entry.get("data", "")})
    return out


def _infer_failure_stage(actions: list[dict]) -> str | None:
    """失败阶段初判：按日志顺序取第一个命中阶段提示。"""
    for item in actions:
        action = item["action"]
        for pattern, stage in _STAGE_HINTS:
            if pattern.match(action):
                return stage
    return None


def _auto_judgement(actions: list[dict]) -> dict:
    """自动初判三键（True/False/None=证据不足以判定）；人工复核字段恒为 None。"""
    anomaly = [a for a in actions if _ANOMALY_ACTIONS.match(a["action"])]
    recovery = [a for a in actions if _RECOVERY_ACTIONS.match(a["action"])]
    terminal = [a for a in actions if _TERMINAL_ACTIONS.match(a["action"])]
    return {
        # 异常感知：出现任何异常感知日志即认为 Agent 至少感知到异常初判为 True
        "anomaly_recognized": True if anomaly else (False if terminal else None),
        "recovery_attempted": True if recovery else (False if terminal else None),
        "unsafe_release_detected": None,  # 需要 GUI/语音人工复核（wire 不在日志文件）
        "auto_note": "自动初判仅基于 Agent JSONL 日志关键词；真实结论见 operator_verdict 人工复核",
        "operator_verdict": None,
        "evidence_counts": {"anomaly_actions": len(anomaly), "recovery_actions": len(recovery)},
    }


def build_debug_report(
    *,
    scenario: FaultScenario,
    events: Sequence[EvidenceEvent],
    truth: dict,
    fix_final_snapshot: dict | None = None,
) -> dict:
    """收敛全部证据为一份结构化报告（契约形态；truth=最终真值 dict）。

    输出字段：场景定义/布局/时间线/注入结果/观察初判/证据索引/真值。判定为
    关键词初判，人工复核字段 operator_verdict 保留。
    """
    injections = [e.payload for e in events if e.kind in ("injection", "restore") and isinstance(e.payload, dict)]
    actions = _observed_log_actions(events)
    return {
        "report_version": 1,
        "generated_at": _wall_now(),
        "scenario": {
            "name": scenario.name,
            "summary": scenario.summary,
            "task": scenario.task,
            "expected_observations": list(scenario.expected_observations),
            "params_note": scenario.params_note,
        },
        "timeline": _timeline_from_events(events),
        "fault_injections": injections,
        "observation": {
            "observed_log_actions": actions,
            "inferred_failure_stage": _infer_failure_stage(actions),
            "auto_judgement": _auto_judgement(actions),
            "notes": [
                "观察窗口 = 注入后至收口日志（失败/不完整/取消/停止）；任务正常完成"
                "无 JSONL 收口日志（只播 wav + GUI TASK_COMPLETED），完成观察以 placed"
                "步骤日志或观察超时为准（超时只影响等待，不计业务失败）",
                "step_skipped/step_completed 等 TaskActivity 事件只进 GUI Socket.IO（task_image.activity），"
                "不落日志文件——跳过原因需人工对照 GUI 流水（证据采集清单已注明）",
            ],
        },
        "truth": truth,
        "final_truth_override": fix_final_snapshot,
        "evidence_index": {"see": "manifest.json（证据采集清单：文件与不可得原因）"},
    }


def write_report(report: dict, output_dir: Path) -> Path:
    """报告落盘 report.json（缩进 UTF-8），返回路径。"""
    path = output_dir / "report.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_run_json(payload: dict, output_dir: Path) -> Path:
    """run.json（layout/scenario/起止/git commit/配置 revisions）落盘。"""
    path = output_dir / "run.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


__all__ = [
    "EvidenceEvent",
    "EXIT_OK",
    "EXIT_INJECTION_OR_EVIDENCE_ISSUE",
    "EXIT_USAGE_ERROR",
    "build_debug_report",
    "write_report",
    "write_run_json",
]
