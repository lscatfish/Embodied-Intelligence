# SPDX-License-Identifier: Apache-2.0
"""issue 298：移动面板前往点位与点位置顶的前端契约。"""

from __future__ import annotations

from pathlib import Path

_FRONTEND_ROOT = Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "gui" / "frontend" / "src"


def test_move_panel_replaces_keyboard_help_with_pinned_waypoint_goto():
    panel = (_FRONTEND_ROOT / "components" / "ArmMovePanel.vue").read_text(encoding="utf-8")

    assert "kbd-help" not in panel
    assert "this.loadWaypoints()" in panel
    assert 'v-if="!compact"' in panel
    assert "w.pinned ? '★ ' : ''" in panel
    assert "await api.gotoWaypoint(this.wpName)" in panel


def test_calibration_view_exposes_pin_for_zones_and_custom_waypoints():
    view = (_FRONTEND_ROOT / "views" / "CalibrationView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")

    assert "onTogglePin(z.key, z.pinned)" in view
    assert "onTogglePin(wp.name, wp.pinned)" in view
    assert "api.pinWaypoint(name, !pinned)" in view
    assert "pinWaypoint: (name, pinned)" in api
    assert "'/waypoints/pin'" in api
