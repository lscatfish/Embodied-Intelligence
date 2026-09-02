# SPDX-License-Identifier: Apache-2.0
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
    # jog 后会话字段靠轮询刷新（jog 响应不再回视图）；轮询统一 SerialPoller、
    # 随 stage 经 syncPolling 启停（issue #1079），行为细节由前端
    # tests/views/PlacementCorrectionView.test.js 锁
    assert "SerialPoller" in view
    assert "syncPolling" in view


def test_verticality_view_jog_row_retired_and_panel_takes_over():
    """垂直度 jogging 步：内嵌 jog 排退役，ArmMovePanel 以会话模块 verticality 接管。"""
    view = _read("views/VerticalityView.vue")
    api = _read("api.js")
    assert '<ArmMovePanel compact module="verticality" />' in view
    for removed in ("jog-grid", "KEYMAP", "verticalityJog"):
        assert removed not in view
    assert "verticalityJog:" not in api
    # jog 后会话字段靠轮询刷新（jog 响应不再回视图）；轮询统一 SerialPoller、
    # 随 stage 经 syncPolling 启停（issue #1079），行为细节由前端
    # tests/views/VerticalityView.test.js 锁
    assert "SerialPoller" in view
    assert "syncPolling" in view


def test_compensation_view_has_no_motion_panel():
    """补偿会话无人工点动语义：不嵌运动面板（全自动抓放编排）。"""
    view = _read("views/PlacementCompensationView.vue")
    assert "ArmMovePanel" not in view


def test_arm_panel_axis_vocab_matches_backend_session_guards():
    """面板轴限制词表与后端会话守卫对齐：verticality 仅旋转、plane/tool 仅平移
    （issue #735：homography 会话 jog 随 tip 步退役出词表，tool 继承仅平移语义）。"""
    panel = _read("components/ArmMovePanel.vue")
    assert "const ROTATION_ONLY_MODULES = ['verticality']" in panel
    assert "const TRANSLATION_ONLY_MODULES = ['plane', 'tool']" in panel
    # 离散步长档位单源（issue #704）：前端不再持有档位字面量（后端 *_STEPS_* 常量
    # 唯一事实来源），面板 mounted 经 /motion/step-options 拉取——单源一致性由
    # test_motion_control_routes::test_step_options_serve_backend_constants 锁
    assert "MODULE_STEP_OPTIONS = {" not in panel
    assert "translation: [0.1" not in panel
    assert "rotation: [0.1" not in panel
    assert "motionStepOptions" in panel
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
