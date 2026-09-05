# SPDX-License-Identifier: Apache-2.0
"""任务二对外可见活动的结构化事件（issue #393/#371）。

任务层是单一事实源：事件既驱动 Announcer 播报（`announcement_text()` 渲染，
产出与历史文案逐字相同的字符串——回放 e2e 的 spoken 精确断言是行为锁），
又经 `GuiProtocol.push_activity` 推送 GUI 展示层投影，取代旧
「播报文案 → speech wire 日志回流 → 正则/子串匹配解析回事件」回路。

本模块刻意零 src 依赖（叶模块）：`agent/protocols.py` 以 TYPE_CHECKING 引用
`TaskActivity`，运行时不得从此处反向 import agent 其他模块，避免导入环。

目标字段统一（issue #1338 §八）：`tray_color` 双轨字段已删除，改由
`target_kind + target_color` 表达——``target_kind="tray"`` 为放入托盘槽
（``target_color`` 为槽色），``target_kind="block"`` 为叠放到承载方块
（``target_color`` 为承载方块颜色）。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal


class TaskActivityKind(StrEnum):
    """对外可见任务活动类别。"""

    STEP_STARTED = "step_started"
    STEP_SKIPPED = "step_skipped"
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

    颜色为中文（播报/展示直接可用）；``target_kind`` 为目标类型（tray 入槽 /
    block 叠放），``target_color`` 为目标颜色（tray = 槽色、block = 承载方块色）；
    ``reason`` 为 AssemblyStepFailure 枚举值（与 GUI 现有 last_result code
    同名同义），``abort_reason`` 为 BoardAbortReason 枚举值
    （tray_pose_uncertain 细分原因）。
    """

    kind: TaskActivityKind
    step: int | None = None
    total: int | None = None
    block_color: str | None = None
    target_kind: Literal["tray", "block"] | None = None
    target_color: str | None = None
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
            # 叠放/入槽分型（issue #1338 §八.2/3）：block 叠放到承载方块，
            # 其余（含历史缺省 target_kind=None）按入槽托盘语义播报
            if self.target_kind == "block":
                return f"第{self.step}步，把{self.block_color}方块叠放到{self.target_color}方块上。"
            return f"第{self.step}步，把{self.block_color}方块放到{self.target_color}托盘上。"
        if self.kind is TaskActivityKind.ALIGN_FAILED:
            return "托盘位姿对齐失败，请检查目标区或重新学习补偿"
        if self.kind is TaskActivityKind.AREA_EXPLORATION_FAILED:
            return "托盘区探索失败，本轮装配中止，请检查目标区"
        if self.kind is TaskActivityKind.PLACEMENT_ANOMALOUS:
            # 复检异常按 target_kind 分型（W4 评审 P3 遗留修复）：block 叠放场景
            # 不再固定「托盘」措辞——预测位置是承载方块顶面（口径与 step 日志
            # 「距承载 <色> 顶面」一致），tray（含历史缺省 target_kind=None）
            # 维持入槽预测槽位语义
            if self.target_kind == "block":
                if self.reason == "slideout":
                    return f"{self.block_color}方块疑似滑出{self.target_color}方块承载顶面，已标记异常"
                return f"{self.block_color}方块放置位置偏离{self.target_color}方块承载顶面，已标记异常"
            if self.reason == "slideout":
                return f"{self.block_color}方块疑似滑出{self.target_color}托盘，已标记异常"
            return f"{self.block_color}方块放置位置偏离{self.target_color}托盘，已标记异常"
        if self.kind is TaskActivityKind.STEP_SKIPPED:
            return self._skipped_text()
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
        if self.reason == "height_unresolved":
            # 多目高度测量未确定（issue #1332）：不退回单目/历史高度，动作不执行
            return f"{self.block_color}高度测量未确定，跳过"
        if self.reason == "tray_not_found":
            return f"{self.target_color}托盘识别失败，跳过"
        if self.reason == "tray_pose_uncertain":
            # 板位姿跟随裁决中止（issue #273）：不放置不毒化；语音带明确原因，提示人工检查
            # 映射无兜底（issue #390）：未配文案的原因词当场 KeyError，宁停不猜
            return f"{self.target_color}{_ABORT_REASON_TEXT[self.abort_reason]}，已跳过，请检查目标区"
        # 动态任务模型运行时资源解析跳过原因（issue #1338 §七.5/§八.6）：
        # 源实例不可用 / 目标同色候选无法唯一解析 / 依赖前置未满足
        if self.reason == "source_unavailable":
            return f"{self.block_color}方块源不可用，跳过"
        if self.reason == "target_unresolved":
            return f"{self.target_color}目标无法唯一解析，跳过"
        if self.reason == "prerequisite_unavailable":
            # 前置步骤 unresolved/失败/关系异常时只阻断依赖它的步骤（§七.3）
            return f"第{self.step}步前置条件未满足，跳过"
        if self.reason == "carried_unconfirmed":
            # 叠放路径携带状态未确认（#1338 §6）：保持抬升不释放，按失败次数恢复
            return f"{self.block_color}方块携带状态未确认，保持抬升，跳过"
        if self.reason == "pick_action_failed":
            # 抓取机械动作序列未完成（#1398 三态 PICK_ACTION_FAILED）：无原位可恢复
            return f"{self.block_color}方块抓取动作未完成，跳过"
        if self.reason == "place_action_failed":
            # 放置机械动作序列未完成（#1335 终审 Spec P3-1）：不提交关系，收口进
            # 携带失败恢复链（块可能仍持在吸盘上，恢复链观察自证）
            return f"{self.block_color}方块放置动作未完成，跳过"
        if self.reason == "unresolved_step":
            # 解析层未决步骤（#1338 §5.4/§八.6）：保留原序号播报具体原因在报告
            return f"第{self.step}步任务指令解析未决，跳过"
        raise ValueError(f"未知跳过原因: {self.reason}")


__all__ = ["TaskActivity", "TaskActivityKind"]
