"""首页任务图片预览的前端布局契约测试。"""

from pathlib import Path

_IMAGE_PREVIEW = (
    Path(__file__).parents[2]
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


def test_mobile_history_keeps_independent_height_limit() -> None:
    source = _IMAGE_PREVIEW.read_text(encoding="utf-8")

    assert ".image-workspace { grid-template-columns: 1fr; height: auto; min-height: 430px; }" in source
    assert "max-height: 280px" in source
