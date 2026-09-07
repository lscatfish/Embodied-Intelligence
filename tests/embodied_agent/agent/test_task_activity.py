# SPDX-License-Identifier: Apache-2.0
"""TaskActivity 结构化事件契约测试（issue #393）。

announcement_text 的产出与历史播报文案逐字一致——这是本票的行为锁
（与回放 e2e 的 spoken 精确断言同口径）；payload 形状是 GUI 投影的消费契约。
issue #1809：目标字段迁移 tray_color → target_kind/target_color，叠放目标文案
"叠放到X方块上"（颜色动态）；新增 task_partial/task_failed/recovery_* 词表。
"""

from __future__ import annotations

import pytest

from embodied_agent.agent.tasks.task_activity import TaskActivity, TaskActivityKind


class TestAnnouncementText:
    """渲染文案逐字锁定（任务流程与播报文案不变，只改事实源）。"""

    def test_recap(self):
        activity = TaskActivity(kind=TaskActivityKind.RECAP, total=6)
        assert activity.announcement_text() == "识别完成，我将执行以下装配指令，共 6 步。"

    def test_step_started_tray(self):
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_STARTED, step=3, total=6, block_color="红", target_kind="tray", target_color="黄"
        )
        assert activity.announcement_text() == "第3步，把红方块放到黄托盘上。"

    def test_step_started_block(self):
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_STARTED,
            step=4,
            total=6,
            block_color="蓝",
            target_kind="block",
            target_color="红",
        )
        assert activity.announcement_text() == "第4步，把蓝方块叠放到红方块上。"

    def test_align_failed(self):
        activity = TaskActivity(kind=TaskActivityKind.ALIGN_FAILED)
        assert activity.announcement_text() == "托盘位姿对齐失败，请检查目标区或重新学习补偿"

    @pytest.mark.parametrize(
        ("reason", "fields", "expected"),
        [
            ("tray_occupied", {"target_color": "黄"}, "黄位置已占用，跳过"),
            ("block_not_found", {"block_color": "红"}, "红方块缺失，跳过"),
            ("tray_not_found", {"target_color": "黄"}, "黄托盘识别失败，跳过"),
            (
                "tray_pose_uncertain",
                {"target_color": "黄", "abort_reason": "misidentification"},
                "黄托盘候选疑似误识别，已跳过，请检查目标区",
            ),
            (
                "tray_pose_uncertain",
                {"target_color": "黄", "abort_reason": "unreconstructable"},
                "黄托盘位姿不可重建，已跳过，请检查目标区",
            ),
            (
                "tray_pose_uncertain",
                {"target_color": "黄", "abort_reason": "no_prior"},
                "黄托盘缺少建图先验，已跳过，请检查目标区",
            ),
            (
                "tray_pose_uncertain",
                {"target_color": "黄", "abort_reason": "persist_failed"},
                "黄托盘位姿同步失败，已跳过，请检查目标区",
            ),
        ],
    )
    def test_step_skipped(self, reason, fields, expected):
        activity = TaskActivity(kind=TaskActivityKind.STEP_SKIPPED, reason=reason, **fields)
        assert activity.announcement_text() == expected

    def test_step_failed_placement(self):
        activity = TaskActivity(kind=TaskActivityKind.STEP_FAILED, reason="placement_failed", block_color="红")
        assert activity.announcement_text() == "红方块放置异常，吸盘可能未释放，请检查"

    def test_step_failed_block_target_unsupported(self):
        """block 目标未接线：叠放指令显式不支持文案，不冒充成功。"""
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_FAILED,
            step=2,
            block_color="蓝",
            target_kind="block",
            target_color="红",
            reason="unsupported_until_stack_workpackage",
        )
        assert activity.announcement_text() == "第2步叠放指令暂不支持，跳过"

    def test_step_failed_surface_backend_unavailable(self):
        """等高接线不可用（工包 E）：专属文案点明标定未就绪，不落「吸盘未释放」误导。"""
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_FAILED,
            step=2,
            block_color="蓝",
            target_kind="block",
            target_color="红",
            reason="surface_backend_unavailable",
        )
        assert activity.announcement_text() == "第2步叠放指令暂不支持（等高标定未就绪），跳过"

    def test_unknown_abort_reason_raises_without_fallback(self):
        """映射无兜底（issue #390）：未配文案的 abort 原因词当场 KeyError，宁停不猜。"""
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_SKIPPED,
            reason="tray_pose_uncertain",
            target_color="黄",
            abort_reason="unknown_reason",
        )
        with pytest.raises(KeyError):
            activity.announcement_text()

    @pytest.mark.parametrize(
        "kind",
        [
            TaskActivityKind.STEP_COMPLETED,
            TaskActivityKind.TASK_COMPLETED,
            TaskActivityKind.TASK_PARTIAL,
            TaskActivityKind.TASK_FAILED,
            TaskActivityKind.RECOVERY_STARTED,
            TaskActivityKind.RECOVERY_COMPLETED,
            TaskActivityKind.RECOVERY_HALTED,
        ],
    )
    def test_no_announcement(self, kind):
        """step_completed 无播报；task_completed 走预合成音频；task_partial/task_failed
        文案由任务层按报告统计直发；recovery_* 词表留 F 票消费。"""
        assert TaskActivity(kind=kind, step=1, total=6).announcement_text() is None


class TestPayload:
    def test_payload_shape(self):
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_SKIPPED,
            step=2,
            total=6,
            block_color="蓝",
            target_kind="tray",
            target_color="绿",
            reason="tray_pose_uncertain",
            abort_reason="no_prior",
        )
        assert activity.payload() == {
            "kind": "step_skipped",
            "step": 2,
            "total": 6,
            "block_color": "蓝",
            "target_kind": "tray",
            "target_color": "绿",
            "reason": "tray_pose_uncertain",
            "abort_reason": "no_prior",
        }

    def test_payload_block_target(self):
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_STARTED,
            step=4,
            total=6,
            block_color="蓝",
            target_kind="block",
            target_color="红",
        )
        assert activity.payload() == {
            "kind": "step_started",
            "step": 4,
            "total": 6,
            "block_color": "蓝",
            "target_kind": "block",
            "target_color": "红",
            "reason": None,
            "abort_reason": None,
        }


class TestTaskActivityKind:
    def test_kind_word_set(self):
        """kind 词表覆盖 issue #1809 恢复事件完整词表（F 票消费，本票不消费）。"""
        values = {kind.value for kind in TaskActivityKind}
        assert {
            "recovery_started",
            "recovery_completed",
            "recovery_halted",
            "task_partial",
            "task_failed",
        } <= values
