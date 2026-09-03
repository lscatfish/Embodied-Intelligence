# SPDX-License-Identifier: Apache-2.0
"""首页任务图片预览的前端布局契约测试。"""

from pathlib import Path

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

    assert "--workspace-height: clamp(430px, 62vh, 584px)" in source
    assert "height: var(--workspace-height)" in source
    assert ".history { min-height: 0; overflow-y: auto;" in source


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

    assert (
        ".image-workspace { grid-template-columns: 1fr; grid-template-rows: auto auto auto; height: auto; min-height: 430px; }"
        in source
    )
    assert "max-height: 280px" in source


def test_successful_image_load_clears_stale_error_state() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")

    assert '@load="onImageLoad"' in source
    assert "onImageLoad()" in source
    assert "this.imageError = false" in source
    assert "imageUrl() { this.imageError = false }" in source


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
    # target_kind 分型键（issue #1338）：tray/block 各自文案
    assert '"currentInstruction_tray"' in zh
    assert '"currentInstruction_block"' in zh
    assert '"currentSubstep"' in zh
    assert '"currentInstruction_tray"' in en
    assert '"currentInstruction_block"' in en
    assert '"currentSubstep"' in en
