"""N 点标定前端取消行为契约（issue #276）。"""

from __future__ import annotations

from pathlib import Path

_FRONTEND_ROOT = Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "gui" / "frontend" / "src"


def test_homography_cancel_calls_backend_and_stops_sweep_loop():
    """取消键必须终止会话，不能只收起前端面板后继续扫点。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")

    assert "await api.homographyCancel()" in view
    assert "this.cancelRequested = true" in view
    assert "while (this.phase === 'sweep' && !this.cancelRequested)" in view
    assert "homographyCancel:" in api
    assert "'/calibration/homography/cancel'" in api
