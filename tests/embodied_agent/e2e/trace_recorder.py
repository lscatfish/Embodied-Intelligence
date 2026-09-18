# SPDX-License-Identifier: Apache-2.0
"""e2e 共享记录型 logger（#1853 自 test_finals_assembly._RecordingLogger 提升）。

语义：注入需要 logger 的生产服务（标定会话/AgentContext），把 log 调用追加进
entries 列表留痕，供测试断言与诊断（orchestrator 捕获异常后经 ctx.log 留痕，
缺省 logger=None 静默丢弃）。entries 元组结构 (module, action, data) 保持
_RecordingLogger 原状（test_finals 既有断言零改动迁移）。

与 #1852 的 E2ETraceWriter（JSONL 文件落盘）职责不同：本类只在内存累积、
测试进程内消费，不算重复实现。

消费方：test_finals_assembly（AgentContext.logger）、calibration_replay
（HomographySweepService/PlaneCalibrationService logger 注入）。
"""

from __future__ import annotations


class TraceRecorder:
    """记录型 logger：log 调用追加 entries，便捷查询按 action 子串过滤。"""

    def __init__(self) -> None:
        self.entries: list[tuple[str, str, str]] = []

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        self.entries.append((module, action, data))

    def entries_with(self, action_substring: str) -> list[tuple[str, str, str]]:
        """按 action 子串过滤的 entries（保持原顺序）。"""
        return [entry for entry in self.entries if action_substring in entry[1]]

    def __repr__(self) -> str:  # pragma: no cover——诊断辅助
        return f"TraceRecorder({len(self.entries)} entries)"
