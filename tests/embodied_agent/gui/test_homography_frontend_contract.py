# SPDX-License-Identifier: Apache-2.0
"""相机模型标定前端契约（issue #276 取消 / #668 jog / #672 期 3 通用序列步骤端点）。"""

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


def test_homography_step_endpoints_frontend_contract():
    """通用序列步骤端点（issue #672 期 3）：prepare/confirm/skip 与 REST 端点一一对应，
    旧相位端点（anchor/tip_*/sweep/finish）已从前端移除。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")

    # api.js：三个通用步骤端点封装（路径按 stepId 拼接）
    assert "homographyStepPrepare:" in api
    assert "homographyStepConfirm:" in api
    assert "homographyStepSkip:" in api
    assert "`/calibration/homography/step/${stepId}/prepare`" in api
    assert "`/calibration/homography/step/${stepId}/confirm`" in api
    assert "`/calibration/homography/step/${stepId}/skip`" in api

    # 视图：四步全经通用端点驱动（tip/locate/sweep/review——issue #734 anchor 前置 start
    # 记录后不再占步骤，locate 归中定位循环逐子阶段 confirm），序列视图驱动步骤条与卡片
    assert "api.homographyStepConfirm('locate')" in view
    assert "api.homographyStepPrepare('tip', { side })" in view
    assert "api.homographyStepConfirm('tip', { side })" in view
    assert "api.homographyStepSkip('tip')" in view
    assert "api.homographyStepConfirm('sweep')" in view
    assert "api.homographyStepConfirm('review')" in view
    assert "api.homographyStepConfirm('review', { index: i })" in view
    assert "<CalibrationStepBar" in view
    assert "<CalibrationStepCard" in view

    # 旧相位端点调用已删（少兼容：本 PR 内前后端同切）
    for removed in (
        "homographyAnchor",
        "homographyTipPrepare",
        "homographyTipConfirm",
        "homographyTipSkip",
        "homographySweep",
        "homographyFinish",
    ):
        assert removed not in api


def test_homography_session_jog_frontend_contract():
    """会话内 jog（issue #668 → #667 期 4b 统一通道）：内嵌 jog 排退役，
    ArmMovePanel 以会话模块 homography 接管，jog 走统一端点 POST /api/motion/jog。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")
    panel = (_FRONTEND_ROOT / "components" / "ArmMovePanel.vue").read_text(encoding="utf-8")

    # 视图：相机模型半区（会话进行区）嵌 compact 面板 module="homography"
    assert '<ArmMovePanel compact module="homography" />' in view
    # tip/locate 步骤保留（jog 就位语义不变，交互经面板；#734 anchor 前置后不再有 anchor 相位）
    assert "phase === 'locate'" in view
    assert "phase === 'tip'" in view
    # 面板轴限制与后端会话守卫对齐（期 4b 评审 major-1）：仅平移词表含两会话模块，
    # 旋转键组隐藏 + 键盘旋转过滤；步长滑块上限对齐后端闭区间（评审 major-2）
    assert "TRANSLATION_ONLY_MODULES = ['homography', 'plane']" in panel
    assert 'v-if="!translationOnly"' in panel
    assert "if (this.translationOnly && !['x', 'y', 'z'].includes(m[0])) return" in panel
    assert "stepMaxMm() {\n      return this.translationOnly ? 10 : 50" in panel
    # 旧内嵌 jog 排与封装已删（少兼容：本 PR 前后端同切；后端旁路端点保留至 4c 删）
    for removed in ("onHomoJog", "homoJogAxis", "homographyJog:", "homographyJogSteps:"):
        assert removed not in view
        assert removed not in api
    assert "'/calibration/homography/jog'" not in api
    # 统一通道：api.js 保留 motionJog 封装（面板按 module 分发）
    assert "motionJog:" in api


def test_plane_calibration_frontend_contract():
    """平面标定卡（issue #649 模块 2；#672 期 3 序列引擎形态）：通用序列步骤端点驱动
    slot/table 两步（触摸/拍照/网格扫为 confirm 子动作、缺省 confirm 为阶段确认），
    三方式拍摄 + 确认发布按钮与 REST 端点一一对应。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")

    for endpoint, api_call in (
        ("'/calibration/plane/session'", "planeSession:"),
        ("'/calibration/plane/start'", "planeStart:"),
        ("'/calibration/plane/cancel'", "planeCancel:"),
    ):
        assert endpoint in api
        assert api_call in api

    # api.js：三个通用步骤端点封装（路径按 stepId 拼接）
    assert "planeStepPrepare:" in api
    assert "planeStepConfirm:" in api
    assert "planeStepSkip:" in api
    assert "`/calibration/plane/step/${stepId}/prepare`" in api
    assert "`/calibration/plane/step/${stepId}/confirm`" in api
    assert "`/calibration/plane/step/${stepId}/skip`" in api

    # 视图：两步全经通用端点驱动——子动作载荷（touch/capture/grid_sweep）+ 缺省阶段确认，
    # 序列视图驱动步骤条与卡片
    assert "api.planeStepConfirm(this.planeCurrent, { action: 'touch' })" in view
    assert "api.planeStepConfirm(this.planeCurrent, { action: 'capture' })" in view
    assert "api.planeStepConfirm(this.planeCurrent, { action: 'grid_sweep' })" in view
    assert "api.planeStepConfirm(this.planeCurrent)" in view
    assert '<CalibrationStepBar :sequence="planeSequence"' in view
    assert "onPlaneStepFinish" in view

    # 平面半区（会话进行区）嵌 compact 面板 module="plane"（issue #667 期 4b）；
    # 旧内嵌 jog 排与封装已删（后端旁路端点保留至 4c 删）
    assert '<ArmMovePanel compact module="plane" />' in view
    for removed in ("onPlaneJog", "planeJogAxis"):
        assert removed not in view
    assert "planeJog:" not in api
    assert "planeJogSteps:" not in api
    assert "'/calibration/plane/jog'" not in api

    # 平面网格扫取消协作（issue #649 评审 J4）：取消置标志后不再发下一点，对齐 homography 模式
    assert "this.planeCancelRequested = true" in view
    assert "while (this.planeActive && !this.planeGridDone && !this.planeCancelRequested)" in view

    # 旧端点封装已删（少兼容：本 PR 内前后端同切，#672 裁决 2）
    for removed in (
        "planeStatus",
        "planeCapture",
        "planeTouch",
        "planeGridSweep",
        "planeConfirmSlots",
        "planeConfirmTable",
        "homographyTable",
    ):
        assert removed not in api
    assert "'/calibration/homography/table'" not in api


def test_homography_wide_sweep_frontend_contract():
    """大覆盖扫点表单（issue #670 期 2）：自定义行列 + X/Y 双步长输入与
    start 请求（grid_step_y_mm、参数化形状名 grid{cols}x{rows}）一一对应。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")

    # api.js：start 请求体携带 grid_step_y_mm
    assert "grid_step_y_mm: gridStepYm" in api
    # 视图：自定义行列输入（拼参数化形状名）与 Y 步长输入（空 = 与 X 同，不传）
    assert 'value="custom"' in view
    assert 'v-model.number="gridCols"' in view
    assert 'v-model.number="gridRows"' in view
    assert 'v-model.number="gridStepYMm"' in view
    assert "startShapeName()" in view or "startShapeName" in view
    assert "`grid${cols}x${rows}`" in view
    # issue #734：步长可空 null = 自动（locate 反算铺满视野）——autoStep 开关下 X/Y 步长都置 null
    assert "gridStepYm: this.autoStep ? null : (this.gridStepYMm === '' ? null : this.gridStepYMm)" in view
    assert "gridStepMm: this.autoStep ? null : this.gridStepMm" in view
    # 会话恢复：参数化形状名还原为自定义行列模式、Y 步长回填
    assert r"const parametric = /^grid(\d+)x(\d+)$/.exec(this.gridShape)" in view
    assert "this.gridStepYMm = s.grid_step_y_mm != null ? s.grid_step_y_mm : ''" in view
    # hint 引导铺满视野
    assert "wideSweepHint" in view


def test_homography_top_debug_panel_removed():
    """顶部 compact 面板退役（issue #667 期 4b）：一页一面板——两个半区的会话模块
    面板已覆盖 jog 需求，顶部不再挂 module="debug" 调试语义面板（其持有 hub 期间
    会话 start 会 409，且强制接管可抢走进行中会话的运动权）。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    assert 'module="debug"' not in view
    # 半区面板是页面仅有的两个 ArmMovePanel 实例
    assert view.count("<ArmMovePanel") == 2


def test_homography_overlay_cleared_when_no_detection():
    """叠加层清理（issue #669）：drawOverlay 先清空画布再判检测——新图加载/会话
    切换后无检测（平面标定拍照置 currentDetection=null）时不残留上一阶段定位框。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    marker = view.index("drawOverlay()")
    body = view[marker:]
    clear_pos = body.index("ctx.clearRect(0, 0, canvas.width, canvas.height)")
    guard_pos = body.index("if (!this.currentDetection) return")
    assert clear_pos < guard_pos, "清空必须先于检测判空（#669：新图不留旧框）"
