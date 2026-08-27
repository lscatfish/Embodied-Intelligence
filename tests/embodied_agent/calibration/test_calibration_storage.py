# SPDX-License-Identifier: Apache-2.0
"""放置校正会话标记的持久化（原存储迁移测试已随兼容 shim 一并废弃）。"""

from __future__ import annotations

from embodied_agent.calibration.placement.correction import PlacementCorrectionStore


def test_unfinished_session_marker_survives_restart_until_explicit_clear(tmp_path):
    store = PlacementCorrectionStore(tmp_path)
    store.save_session_marker({"stage": "manual", "held": True})

    restarted = PlacementCorrectionStore(tmp_path)
    assert restarted.load_session_marker() == {"stage": "manual", "held": True}
    restarted.clear_session_marker()
    assert restarted.load_session_marker() is None
