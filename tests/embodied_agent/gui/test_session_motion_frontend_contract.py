"""会话模块点动前端契约（issue #667 期 4c：placement/verticality 迁入统一通道）。

锁三件事：两视图内嵌 jog 排退役、ArmMovePanel 以会话模块接管；api.js 不再
持有旧旁路 jog 封装（HTTP 面已删，前后端同切）；ArmMovePanel 轴限制词表
（verticality 仅旋转 + placement/verticality 离散步长档位）与后端会话守卫
词表对齐。compensation 无人工点动语义（全自动编排），不嵌面板。
"""

from __future__ import annotations

from pathlib import Path

_FRONTEND = Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "gui" / "frontend" / "src"


def _read(rel: str) -> str:
    return (_FRONTEND / rel).read_text(encoding="utf-8")


def test_placement_view_jog_row_retired_and_panel_takes_over():
    """放置校正 manual 步：内嵌 jog 排退役，ArmMovePanel 以会话模块 placement 接管。"""
    view = _read("views/PlacementCorrectionView.vue")
    api = _read("api.js")
    assert '<ArmMovePanel compact module="placement" />' in view
    # 旧内嵌 jog 排与键盘映射已删（键盘 jog 由面板统一持有）
    for removed in ("jog-grid", "KEYMAP", "placementCorrectionJog"):
        assert removed not in view
    assert "placementCorrectionJog:" not in api
    # jog 后会话字段靠轮询刷新（jog 响应不再回视图）
    assert "pollManual" in view


def test_verticality_view_jog_row_retired_and_panel_takes_over():
    """垂直度 jogging 步：内嵌 jog 排退役，ArmMovePanel 以会话模块 verticality 接管。"""
    view = _read("views/VerticalityView.vue")
    api = _read("api.js")
    assert '<ArmMovePanel compact module="verticality" />' in view
    for removed in ("jog-grid", "KEYMAP", "verticalityJog"):
        assert removed not in view
    assert "verticalityJog:" not in api
    assert "pollJogging" in view


def test_compensation_view_has_no_motion_panel():
    """补偿会话无人工点动语义：不嵌运动面板（全自动抓放编排）。"""
    view = _read("views/PlacementCompensationView.vue")
    assert "ArmMovePanel" not in view


def test_arm_panel_axis_vocab_matches_backend_session_guards():
    """面板轴限制词表与后端会话守卫对齐：verticality 仅旋转、homography/plane 仅平移。"""
    panel = _read("components/ArmMovePanel.vue")
    assert "const ROTATION_ONLY_MODULES = ['verticality']" in panel
    assert "const TRANSLATION_ONLY_MODULES = ['homography', 'plane']" in panel
    # 离散步长档位与后端 *_STEPS_* 常量一致（服务端精确匹配，UI 不提供必然失败的值）
    assert "const MODULE_STEP_OPTIONS = {" in panel
    assert "translation: [0.1, 0.5, 1, 2, 5, 10]" in panel  # placement TRANSLATION_STEPS_MM
    assert "rotation: [0.1, 0.5, 1, 2, 5]" in panel  # placement/verticality ROTATION_STEPS_DEG
    # module prop 必填：面板即模块，不存在互斥体系外的运动面板
    assert "module: { type: String, required: true }" in panel


def test_debug_jog_legacy_api_removed():
    """旧 /debug/arm/jog 前端封装已删（4c）：全部面板走统一端点 motionJog。"""
    api = _read("api.js")
    panel = _read("components/ArmMovePanel.vue")
    assert "debugArmJog" not in api
    assert "debugArmJog" not in panel
    assert "'/debug/arm/jog'" not in api
    assert "motionJog:" in api
