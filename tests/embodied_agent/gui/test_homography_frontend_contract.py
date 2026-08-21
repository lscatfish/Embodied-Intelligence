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


def test_homography_session_jog_frontend_contract():
    """会话内 jog（issue #668）：HomographyView anchor/tip 阶段的 jog 排与 REST 端点一一对应。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")

    for endpoint, api_call in (
        ("'/calibration/homography/jog'", "homographyJog:"),
        ("'/calibration/homography/jog_steps'", "homographyJogSteps:"),
    ):
        assert endpoint in api
        assert api_call in api

    assert "onHomoJog" in view
    # anchor 与 tip 两相位都渲染 jog 排（z 向点动下降接触标定块，issue #668/#658）
    assert "phase === 'anchor'" in view
    assert "phase === 'tip'" in view


def test_plane_calibration_frontend_contract():
    """平面标定卡（issue #649 模块 2）：三方式拍摄 + 确认发布按钮与 REST 端点一一对应。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")

    for endpoint, api_call in (
        ("'/calibration/plane/status'", "planeStatus:"),
        ("'/calibration/plane/start'", "planeStart:"),
        ("'/calibration/plane/capture'", "planeCapture:"),
        ("'/calibration/plane/grid_sweep'", "planeGridSweep:"),
        ("'/calibration/plane/jog'", "planeJog:"),
        ("'/calibration/plane/confirm_slots'", "planeConfirmSlots:"),
        ("'/calibration/plane/confirm_table'", "planeConfirmTable:"),
        ("'/calibration/plane/cancel'", "planeCancel:"),
    ):
        assert endpoint in api
        assert api_call in api

    # 三方式拍摄 + 两阶段确认入口
    assert "planeRunGridSweep" in view
    assert "onPlaneCapture" in view
    assert "onPlaneJog" in view
    assert "onPlaneConfirmSlots" in view
    assert "onPlaneConfirmTable" in view
    # 平面网格扫取消协作（issue #649 评审 J4）：取消置标志后不再发下一点，对齐 homography 模式
    assert "this.planeCancelRequested = true" in view
    assert "while (this.planeActive && !this.planeGridDone && !this.planeCancelRequested)" in view
    # 退役的 table 端点已从前端移除
    assert "homographyTable" not in api
    assert "'/calibration/homography/table'" not in api
