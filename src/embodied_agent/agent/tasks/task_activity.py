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
    """对外可见任务活动类别。"""

    STEP_STARTED = "step_started"
    STEP_SKIPPED = "step_skipped"
    STEP_FAILED = "step_failed"
    STEP_COMPLETED = "step_completed"
    RECAP = "recap"
    ALIGN_FAILED = "align_failed"
    TASK_COMPLETED = "task_completed"
    # 托盘区探索失败（#1333 W3b v2 bootstrap）：安全失败，本轮装配中止
    AREA_EXPLORATION_FAILED = "area_exploration_failed"
    # 复检异常（#1333 复检四档 3/4）：步仍成功，关系已标异常
    PLACEMENT_ANOMALOUS = "placement_anomalous"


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
    枚举值（tray_pose_uncertain 细分原因）。
    """

    kind: TaskActivityKind
    step: int | None = None
    total: int | None = None
    block_color: str | None = None
    tray_color: str | None = None
    reason: str | None = None
    abort_reason: str | None = None

    def announcement_text(self) -> str | None:
        """渲染本事件对应的播报文案（逐字锁定）；无播报的事件返回 None。

        step_completed 无播报；task_completed 走预合成音频（task_done.wav），
        不由文本渲染。
        """
        if self.kind is TaskActivityKind.RECAP:
            return f"识别完成，我将执行以下装配指令，共 {self.total} 步。"
        if self.kind is TaskActivityKind.STEP_STARTED:
            return f"第{self.step}步，把{self.block_color}方块放到{self.tray_color}托盘上。"
        if self.kind is TaskActivityKind.ALIGN_FAILED:
            return "托盘位姿对齐失败，请检查目标区或重新学习补偿"
        if self.kind is TaskActivityKind.AREA_EXPLORATION_FAILED:
            return "托盘区探索失败，本轮装配中止，请检查目标区"
        if self.kind is TaskActivityKind.PLACEMENT_ANOMALOUS:
            if self.reason == "slideout":
                return f"{self.block_color}方块疑似滑出{self.tray_color}托盘，已标记异常"
            return f"{self.block_color}方块放置位置偏离{self.tray_color}托盘，已标记异常"
        if self.kind is TaskActivityKind.STEP_SKIPPED:
            return self._skipped_text()
        if self.kind is TaskActivityKind.STEP_FAILED:
            # 文案点明吸盘（issue #207）：复测异常的最常见物理原因是吸盘未释放
            # （方块被带走、拍到空托盘），不区分原因现场无从排查
            return f"{self.block_color}方块放置异常，吸盘可能未释放，请检查"
        return None

    def payload(self) -> dict:
        """GUI 展示层消费的字典投影（GuiProtocol.push_activity 的线上形态）。"""
        return {
            "kind": self.kind.value,
            "step": self.step,
            "total": self.total,
            "block_color": self.block_color,
            "tray_color": self.tray_color,
            "reason": self.reason,
            "abort_reason": self.abort_reason,
        }

    def _skipped_text(self) -> str:
        if self.reason == "tray_occupied":
            return f"{self.tray_color}位置已占用，跳过"
        if self.reason == "block_not_found":
            return f"{self.block_color}方块缺失，跳过"
        if self.reason == "height_unresolved":
            # 多目高度测量未确定（issue #1332）：不退回单目/历史高度，动作不执行
            return f"{self.block_color}高度测量未确定，跳过"
        if self.reason == "tray_not_found":
            return f"{self.tray_color}托盘识别失败，跳过"
        if self.reason == "tray_pose_uncertain":
            # 板位姿跟随裁决中止（issue #273）：不放置不毒化；语音带明确原因，提示人工检查
            # 映射无兜底（issue #390）：未配文案的原因词当场 KeyError，宁停不猜
            return f"{self.tray_color}{_ABORT_REASON_TEXT[self.abort_reason]}，已跳过，请检查目标区"
        raise ValueError(f"未知跳过原因: {self.reason}")


__all__ = ["TaskActivity", "TaskActivityKind"]
