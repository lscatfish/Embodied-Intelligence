# SPDX-License-Identifier: Apache-2.0
"""任务二对外可见活动的结构化事件（issue #393/#371）。

任务层是单一事实源：事件既驱动 Announcer 播报（`announcement_text()` 渲染，
产出与历史文案逐字相同的字符串——回放 e2e 的 spoken 精确断言是行为锁），
又经 `GuiProtocol.push_activity` 推送 GUI 展示层投影，取代旧
「播报文案 → speech wire 日志回流 → 正则/子串匹配解析回事件」回路。

本模块刻意零 src 依赖（叶模块）：`agent/protocols.py` 以 TYPE_CHECKING 引用
`TaskActivity`，运行时不得从此处反向 import agent 其他模块，避免导入环。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class TaskActivityKind(StrEnum):
    """对外可见任务活动类别。

    恢复事件完整词表（recovery_started/completed/halted）供停止/恢复链路（F 票）
    使用，本票不消费。
    """

    STEP_STARTED = "step_started"
    STEP_SKIPPED = "step_skipped"
    STEP_FAILED = "step_failed"
    STEP_COMPLETED = "step_completed"
    RECAP = "recap"
    ALIGN_FAILED = "align_failed"
    TASK_COMPLETED = "task_completed"
    TASK_PARTIAL = "task_partial"
    TASK_FAILED = "task_failed"
    RECOVERY_STARTED = "recovery_started"
    RECOVERY_COMPLETED = "recovery_completed"
    RECOVERY_HALTED = "recovery_halted"


# 板位姿跟随中止原因词 → 播报文案（issue #273/#311；键为 BoardAbortReason 枚举值，issue #390）
_ABORT_REASON_TEXT = {
    "misidentification": "托盘候选疑似误识别",
    "unreconstructable": "托盘位姿不可重建",
    "no_prior": "托盘缺少建图先验",
    "persist_failed": "托盘位姿同步失败",
}


@dataclass(frozen=True)
class TaskActivity:
    """一次对外可见的任务活动事件。

    颜色为中文（播报/展示直接可用）；`reason` 为 AssemblyStepFailure 枚举值
    （与 GUI 现有 last_result code 同名同义），`abort_reason` 为 BoardAbortReason
    枚举值（tray_pose_uncertain 细分原因）。目标经 ``target_kind``（tray/block）
    与 ``target_color`` 表达（issue #1809 迁移自 tray_color）。
    """

    kind: TaskActivityKind
    step: int | None = None
    total: int | None = None
    block_color: str | None = None
    target_kind: str | None = None
    target_color: str | None = None
    reason: str | None = None
    abort_reason: str | None = None

    def announcement_text(self) -> str | None:
        """渲染本事件对应的播报文案（逐字锁定）；无播报的事件返回 None。

        step_completed / task_completed / task_partial / task_failed 无文本播报：
        task_completed 走预合成音频（task_done.wav），task_partial/task_failed 的
        文案由任务层按报告统计直发音频（TTS 入口），不由事件渲染。
        """
        if self.kind is TaskActivityKind.RECAP:
            return f"识别完成，我将执行以下装配指令，共 {self.total} 步。"
        if self.kind is TaskActivityKind.STEP_STARTED:
            if self.target_kind == "block":
                return f"第{self.step}步，把{self.block_color}方块叠放到{self.target_color}方块上。"
            return f"第{self.step}步，把{self.block_color}方块放到{self.target_color}托盘上。"
        if self.kind is TaskActivityKind.ALIGN_FAILED:
            return "托盘位置重新确认，继续执行。"
        if self.kind is TaskActivityKind.STEP_SKIPPED:
            return self._skipped_text()
        if self.kind is TaskActivityKind.STEP_FAILED:
            # 决赛裁决（2026-09-28 用户）：播报不暴露失败措辞——裁判在场，失败
            # 细节走 GUI 状态码与日志。步首已播「第n步，把X放到Y」，中性收尾听感
            # 与正常步一致；吸盘排查指引类文案退役（比赛规则禁止人工干预，
            # 播报指引无消费方）
            if self.step is None:
                return "本步执行完毕。"
            return f"第{self.step}步执行完毕。"
        return None

    def payload(self) -> dict:
        """GUI 展示层消费的字典投影（GuiProtocol.push_activity 的线上形态）。"""
        return {
            "kind": self.kind.value,
            "step": self.step,
            "total": self.total,
            "block_color": self.block_color,
            "target_kind": self.target_kind,
            "target_color": self.target_color,
            "reason": self.reason,
            "abort_reason": self.abort_reason,
        }

    def _skipped_text(self) -> str:
        if self.reason == "tray_occupied":
            return f"{self.target_color}位置已占用，跳过"
        if self.reason == "block_not_found":
            return f"{self.block_color}方块缺失，跳过"
        if self.reason == "tray_not_found":
            return f"{self.target_color}托盘识别失败，跳过"
        if self.reason == "tray_pose_uncertain":
            # 板位姿跟随裁决中止（issue #273）：不放置不毒化；语音带明确原因，提示人工检查
            # 映射无兜底（issue #390）：未配文案的原因词当场 KeyError，宁停不猜
            return f"{self.target_color}{_ABORT_REASON_TEXT[self.abort_reason]}，已跳过，请检查目标区"
        raise ValueError(f"未知跳过原因: {self.reason}")


__all__ = ["TaskActivity", "TaskActivityKind"]
