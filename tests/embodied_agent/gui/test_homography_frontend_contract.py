# SPDX-License-Identifier: Apache-2.0
"""相机模型标定前端契约（issue #276 取消 / #668 jog / #672 期 3 通用序列步骤端点）。"""

from __future__ import annotations

import sys
from pathlib import Path

from embodied_agent.calibration.jog import JOG_TRANSLATION_STEPS_MM

# frontend_text_testkit.py 同目录导入（同 payloads 纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from frontend_text_testkit import contains_normalized, normalized  # noqa: E402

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

    # 视图：三步全经通用端点驱动（locate/sweep/review——issue #735 起 tip 杯尖双触
    # 拆出为独立工具标定页，不再占相机标定序列步），序列视图驱动步骤条与卡片
    assert "api.homographyStepConfirm('locate')" in view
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
    """会话内 jog（issue #668 → #667 期 4b 统一通道 → #735 归属修正）：homography
    会话 jog 随 tip 步退役（相机标定序列不再有触摸就位相位），杯尖双触的点动修正
    由独立工具标定页以 ArmMovePanel module="tool" 继承，jog 走统一端点 POST /api/motion/jog。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    tool_view = (_FRONTEND_ROOT / "views" / "ToolCalibView.vue").read_text(encoding="utf-8")
    api = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")
    panel = (_FRONTEND_ROOT / "components" / "ArmMovePanel.vue").read_text(encoding="utf-8")

    # 相机标定页不再嵌 homography 会话面板（jog 语义退役）；工具标定页以 tool 接管
    assert '<ArmMovePanel compact module="homography"' not in view
    assert '<ArmMovePanel compact module="tool" />' in tool_view
    # 面板轴限制与后端会话守卫对齐：仅平移词表 = plane/tool（homography 出、tool 进，
    # #735），旋转键组隐藏 + 键盘旋转过滤；步长滑块上限对齐后端闭区间
    assert "TRANSLATION_ONLY_MODULES = ['plane', 'tool']" in panel
    assert 'v-if="!translationOnly"' in panel
    assert "if (this.translationOnly && !['x', 'y', 'z'].includes(m[0])) return" in panel
    # 步长滑块上限对齐后端闭区间（#667 期 4b 评审 major-2）：仅平移模块上限取后端
    # JOG_TRANSLATION_STEPS_MM 最大档（后端超限硬拒绝，UI 不提供必然失败的值，后端
    # 改表即红）；debug 档保持既有 50（纯前端既有值，无后端对应物）。归一化空白后
    # 匹配：对换行/缩进/折行零敏感（#1841），token 序列仍逐字
    assert contains_normalized(
        panel,
        f"stepMaxMm() {{ return this.translationOnly ? {JOG_TRANSLATION_STEPS_MM[-1]:g} : 50",
    )
    # 旧内嵌 jog 排与封装已删（少兼容：前后端同切）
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
    # （三元表达式锁归一化空白匹配，#1841：prettier 折行/重排不误红）
    assert contains_normalized(
        view, "gridStepYm: this.autoStep ? null : (this.gridStepYMm === '' ? null : this.gridStepYMm)"
    )
    assert contains_normalized(view, "gridStepMm: this.autoStep ? null : this.gridStepMm")
    # 会话恢复：参数化形状名还原为自定义行列模式、Y 步长回填
    assert contains_normalized(view, r"const parametric = /^grid(\d+)x(\d+)$/.exec(this.gridShape)")
    assert contains_normalized(view, "this.gridStepYMm = s.grid_step_y_mm != null ? s.grid_step_y_mm : ''")
    # hint 引导铺满视野
    assert "wideSweepHint" in view


def test_homography_top_debug_panel_removed():
    """顶部 compact 面板退役（issue #667 期 4b）：一页一面板——两个半区的会话模块
    面板已覆盖 jog 需求，顶部不再挂 module="debug" 调试语义面板（其持有 hub 期间
    会话 start 会 409，且强制接管可抢走进行中会话的运动权）。"""
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    assert 'module="debug"' not in view
    # 半区面板是页面仅有的 ArmMovePanel 实例（issue #735 起 homography 会话 jog 退役，
    # 仅剩 plane 半区面板；杯尖双触点动由工具标定页 module="tool" 面板承担）
    assert view.count("<ArmMovePanel") == 1


def test_homography_overlay_cleared_when_no_detection():
    """叠加层清理（issue #669）：drawOverlay 先清空画布再判检测——新图加载/会话
    切换后无检测（平面标定拍照置 currentDetection=null）时不残留上一阶段定位框。"""
    # 先后序锁在归一化空白源上做（#1841）：锚点语句对折行/缩进零敏感，
    # 「清空先于判空」的顺序约束本身不变
    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    source = normalized(view)
    marker = source.index("drawOverlay() {")
    body = source[marker:]
    clear_pos = body.index("ctx.clearRect(0, 0, canvas.width, canvas.height)")
    guard_pos = body.index("if (!this.currentDetection) return")
    assert clear_pos < guard_pos, "清空必须先于检测判空（#669：新图不留旧框）"


def test_homography_selfcheck_frontend_contract():
    """斜角自检（issue #1863）：步骤端点/字段名/文案前后端一致——

    - 视图经通用步骤端点驱动 selfcheck（confirm 无载荷触发完整舞步）；
    - 结果字段（alpha_deg/lever/residual_mm/solved_e_mm/corrected/passed/state/
      world_offset_mm/pre_rotated）与后端 confirm 返回及 session.selfcheck 存档一致；
    - 状态端点 world_offset_mm 与模型卡消费一致；
    - anchor 门禁文案不再要求对心（自检自动消偏）。
    """
    import json

    view = (_FRONTEND_ROOT / "views" / "HomographyView.vue").read_text(encoding="utf-8")
    api_js = (_FRONTEND_ROOT / "api.js").read_text(encoding="utf-8")
    adapter = (
        Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "gui" / "api" / "homography.py"
    ).read_text(encoding="utf-8")

    # 视图：selfcheck 步经通用端点驱动（一键按钮 → onSelfCheck）
    assert "api.homographyStepConfirm('selfcheck')" in view
    assert "onSelfCheck()" in view
    # 通用端点封装无需新增（stepId 拼接），锁存在性
    assert "homographyStepConfirm:" in api_js

    # 结果字段前后端一致：前端消费的键在后端 SelfCheckStep 产物（sweep.py）中逐一存在
    sweep = (
        Path(__file__).resolve().parents[3] / "src" / "embodied_agent" / "calibration" / "homography" / "sweep.py"
    ).read_text(encoding="utf-8")
    for field in (
        "alpha_deg",
        "lever",
        "residual_mm",
        "solved_e_mm",
        "corrected",
        "passed",
        "state",
        "world_offset_mm",
        "pre_rotated",
    ):
        assert f'"{field}"' in sweep, field
        assert field in view, field  # 前端消费同名字段

    # 状态端点 world_offset_mm（issue #1863）与前端模型卡消费一致
    assert '"world_offset_mm"' in adapter
    assert "model.world_offset_mm" in view

    # anchor 门禁文案：不再要求顶面中心（zh/en 词典与 anchor.py 同步免对心）
    zh = json.loads((_FRONTEND_ROOT / "locales" / "zh.json").read_text(encoding="utf-8"))["homography"]
    en = json.loads((_FRONTEND_ROOT / "locales" / "en.json").read_text(encoding="utf-8"))["homography"]
    assert "无需对心" in zh["anchorPreconfirm"]
    assert "顶面中心" not in zh["anchorPreconfirm"]
    assert "no centering needed" in en["anchorPreconfirm"].lower()
    for key in ("phase_selfcheck", "selfcheckRun", "selfcheckHint", "selfcheckBlockedHint", "worldOffset"):
        assert key in zh, key
        assert key in en, key  # 双语键齐备（前后端契约：文案键不缺漏）
