# SPDX-License-Identifier: Apache-2.0
"""首页任务图片预览的前端布局契约测试。"""

from __future__ import annotations

import sys
from pathlib import Path

# frontend_text_testkit.py 同目录导入（同 payloads 纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from frontend_text_testkit import contains_normalized  # noqa: E402

_IMAGE_PREVIEW = (
    Path(__file__).parents[3]
    / "src"
    / "embodied_agent"
    / "gui"
    / "frontend"
    / "src"
    / "components"
    / "ImagePreview.vue"
)


def test_desktop_history_scrolls_inside_bounded_workspace() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")

    # 布局常数（430px/62vh/584px）为前端布局唯一事实源（无后端对应物），锁值存在；
    # CSS 经格式化重排（缩进/折行）属零行为变化——归一化空白后匹配（#1841）
    assert contains_normalized(source, "--workspace-height: clamp(430px, 62vh, 584px)")
    assert contains_normalized(source, "height: var(--workspace-height)")
    # 滚动边界二件套（min-height: 0 + overflow-y: auto）必须同在 .history 规则内
    assert contains_normalized(source, ".history { min-height: 0; overflow-y: auto;")


def test_activity_bar_spans_image_and_history_without_a_second_progress_card() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")
    home = (_IMAGE_PREVIEW.parent.parent / "views" / "HomeView.vue").read_text(encoding="utf-8")

    assert "['activity-bar', activityTone]" in source
    assert "grid-column: 1 / -1" in source
    assert "'task_image.activity'" in home
    assert "activity: payload.activity || this.imageSession.activity" in home
    assert "TaskProgress" not in home


def test_mobile_history_keeps_independent_height_limit() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")

    # 移动端规则整条锁（声明顺序即布局语义，430px 为前端布局唯一事实源）；
    # 归一化空白后匹配（#1841：CSS 格式化重排不误红）
    assert contains_normalized(
        source,
        ".image-workspace { grid-template-columns: 1fr; grid-template-rows: auto auto auto;"
        " height: auto; min-height: 430px; }",
    )
    assert contains_normalized(source, "max-height: 280px")


def test_successful_image_load_clears_stale_error_state() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")

    assert '@load="onImageLoad"' in source
    assert "onImageLoad()" in source
    assert "this.imageError = false" in source
    # imageUrl 侧副作用清错误态（单行 computed 写法不锁死——#1841 归一化空白 +
    # 去收尾花括号：等价改写为多行方法体不误红，清错误态语义仍在）
    assert contains_normalized(source, "imageUrl() { this.imageError = false")


def test_detection_marks_reuse_shared_high_contrast_canvas_helpers() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")

    assert "drawDetectionPolygon" in source
    assert "drawOutlinedLabel" in source


def test_task_detection_boxes_do_not_tint_the_source_image() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")

    assert "fillStyle: color +" not in source


def test_detection_color_and_scene_result_have_display_fallbacks() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")
    locales_dir = _IMAGE_PREVIEW.parent.parent / "locales"
    zh = (locales_dir / "zh.json").read_text(encoding="utf-8")
    en = (locales_dir / "en.json").read_text(encoding="utf-8")

    assert "detectionColor(item)" in source
    assert "...params" in source
    assert '"scene_recognized"' in zh
    assert '"scene_recognized"' in en


def test_assembly_instruction_stays_visible_above_changing_substep() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")
    locales_dir = _IMAGE_PREVIEW.parent.parent / "locales"
    zh = (locales_dir / "zh.json").read_text(encoding="utf-8")
    en = (locales_dir / "en.json").read_text(encoding="utf-8")

    assert "ASSEMBLY_STEP_CODES" in source
    assert "activityHeadline" in source
    assert "activitySubstepText" in source
    assert '"currentInstruction"' in zh
    assert '"currentSubstep"' in zh
    assert '"currentInstruction"' in en
    assert '"currentSubstep"' in en
