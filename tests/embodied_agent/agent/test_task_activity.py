# SPDX-License-Identifier: Apache-2.0
"""TaskActivity 结构化事件契约测试（issue #393/#1338）。

announcement_text 的产出与历史播报文案逐字一致——这是本票的行为锁
（与回放 e2e 的 spoken 精确断言同口径）；payload 形状是 GUI 投影的消费契约。

目标字段统一为 ``target_kind + target_color``（issue #1338 §八），旧
``tray_color`` 双轨字段已删除；播报按 target_kind 分型（tray 入槽 / block 叠放）。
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
        """target_kind=tray：放入托盘槽（issue #1338 §八.2）。"""
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_STARTED,
            step=3,
            total=6,
            block_color="红",
            target_kind="tray",
            target_color="黄",
        )
        assert activity.announcement_text() == "第3步，把红方块放到黄托盘上。"

    def test_step_started_block(self):
        """target_kind=block：叠放到承载方块（issue #1338 §八.3）。"""
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_STARTED,
            step=6,
            total=6,
            block_color="蓝",
            target_kind="block",
            target_color="红",
        )
        assert activity.announcement_text() == "第6步，把蓝方块叠放到红方块上。"

    def test_step_started_defaults_to_tray_when_target_kind_missing(self):
        """历史缺省 target_kind=None 的事件按入槽托盘语义播报（不崩溃不猜叠放）。"""
        activity = TaskActivity(kind=TaskActivityKind.STEP_STARTED, step=1, block_color="红", target_color="黄")
        assert activity.announcement_text() == "第1步，把红方块放到黄托盘上。"

    def test_align_failed(self):
        activity = TaskActivity(kind=TaskActivityKind.ALIGN_FAILED)
        assert activity.announcement_text() == "托盘位姿对齐失败，请检查目标区或重新学习补偿"

    def test_area_exploration_failed(self):
        activity = TaskActivity(kind=TaskActivityKind.AREA_EXPLORATION_FAILED, reason="锚点不足")
        assert activity.announcement_text() == "托盘区探索失败，本轮装配中止，请检查目标区"

    def test_placement_anomalous_deviation(self):
        activity = TaskActivity(
            kind=TaskActivityKind.PLACEMENT_ANOMALOUS, block_color="红", target_color="黄", reason="deviation"
        )
        assert activity.announcement_text() == "红方块放置位置偏离黄托盘，已标记异常"

    def test_placement_anomalous_slideout(self):
        activity = TaskActivity(
            kind=TaskActivityKind.PLACEMENT_ANOMALOUS, block_color="红", target_color="黄", reason="slideout"
        )
        assert activity.announcement_text() == "红方块疑似滑出黄托盘，已标记异常"

    def test_placement_anomalous_block_deviation(self):
        """block 叠放复检偏离：预测位置 = 承载方块顶面，不再固定「托盘」措辞（W4 评审 P3）。"""
        activity = TaskActivity(
            kind=TaskActivityKind.PLACEMENT_ANOMALOUS,
            block_color="蓝",
            target_kind="block",
            target_color="红",
            reason="deviation",
        )
        assert activity.announcement_text() == "蓝方块放置位置偏离红方块承载顶面，已标记异常"

    def test_placement_anomalous_block_slideout(self):
        """block 叠放复检滑出：预测位置 = 承载方块顶面（口径与 step 日志「距承载<色>顶面」一致）。"""
        activity = TaskActivity(
            kind=TaskActivityKind.PLACEMENT_ANOMALOUS,
            block_color="蓝",
            target_kind="block",
            target_color="红",
            reason="slideout",
        )
        assert activity.announcement_text() == "蓝方块疑似滑出红方块承载顶面，已标记异常"

    @pytest.mark.parametrize(
        ("reason", "fields", "expected"),
        [
            ("tray_occupied", {"target_color": "黄"}, "黄位置已占用，跳过"),
            ("block_not_found", {"block_color": "红"}, "红方块缺失，跳过"),
            ("tray_not_found", {"target_color": "黄"}, "黄托盘识别失败，跳过"),
            ("height_unresolved", {"block_color": "红"}, "红高度测量未确定，跳过"),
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
            # 动态任务模型运行时资源解析跳过原因（issue #1338 §七.5）
            ("source_unavailable", {"block_color": "红"}, "红方块源不可用，跳过"),
            ("target_unresolved", {"target_color": "黄"}, "黄目标无法唯一解析，跳过"),
            ("prerequisite_unavailable", {"step": 2}, "第2步前置条件未满足，跳过"),
            # 叠放携带状态未确认（#1338 §6）：保持抬升不释放
            ("carried_unconfirmed", {"block_color": "红"}, "红方块携带状态未确认，保持抬升，跳过"),
            # 抓取/放置机械动作序列未完成（#1335 终审 Spec P3-1 补满跳过原因映射集）
            ("pick_action_failed", {"block_color": "红"}, "红方块抓取动作未完成，跳过"),
            ("place_action_failed", {"block_color": "红"}, "红方块放置动作未完成，跳过"),
            # 解析层未决步骤（#1338 §5.4）：保留原序号
            ("unresolved_step", {"step": 4}, "第4步任务指令解析未决，跳过"),
        ],
    )
    def test_step_skipped(self, reason, fields, expected):
        activity = TaskActivity(kind=TaskActivityKind.STEP_SKIPPED, reason=reason, **fields)
        assert activity.announcement_text() == expected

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

    @pytest.mark.parametrize("kind", [TaskActivityKind.STEP_COMPLETED, TaskActivityKind.TASK_COMPLETED])
    def test_no_announcement(self, kind):
        """step_completed 无播报；task_completed 走预合成音频，不由文本渲染。"""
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

    def test_payload_has_no_tray_color_key(self):
        """旧 tray_color 双轨字段已删除（issue #1338 §八.4）：payload 不留可分叉键。"""
        activity = TaskActivity(
            kind=TaskActivityKind.STEP_STARTED,
            step=1,
            block_color="红",
            target_kind="block",
            target_color="黄",
        )
        payload = activity.payload()
        assert "tray_color" not in payload
        assert payload["target_kind"] == "block"
        assert payload["target_color"] == "黄"
