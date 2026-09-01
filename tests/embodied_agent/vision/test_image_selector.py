# SPDX-License-Identifier: Apache-2.0
"""latest_capture_image 选择器 L0 单测（issue #1029 收敛后唯一锁定点）。

VmClient / OpenCVDetectBackend 两处语义包装（"" 轮询中间态 / FileNotFoundError
终止态）经各自既有公开接口测试锁定，选择器本体只在本文锁定一次。
"""

from __future__ import annotations

from embodied_agent.vision.image_selector import latest_capture_image


def test_nonexistent_dir_returns_none(tmp_path):
    assert latest_capture_image(tmp_path / "missing") is None


def test_empty_dir_returns_none(tmp_path):
    assert latest_capture_image(tmp_path) is None


def test_non_capture_files_ignored(tmp_path):
    (tmp_path / "other_1.jpeg").write_bytes(b"x")
    (tmp_path / "_preview.jpg").write_bytes(b"x")
    assert latest_capture_image(tmp_path) is None


def test_single_capture_image_returned(tmp_path):
    path = tmp_path / "00_20260731120000000.jpeg"
    path.write_bytes(b"x")
    assert latest_capture_image(tmp_path) == path


def test_newest_by_name_desc_order(tmp_path):
    old = tmp_path / "00_20260731115900000.jpeg"
    new = tmp_path / "00_20260731120000000.jpeg"
    old.write_bytes(b"old")
    new.write_bytes(b"new")
    assert latest_capture_image(tmp_path) == new


def test_jpeg_jpg_mixed_newest_wins(tmp_path):
    """命名规则变化（.jpeg → .jpg 并存窗口）下取全局最新，不受扩展名影响。"""
    jpeg = tmp_path / "00_20260731115900000.jpeg"
    jpg = tmp_path / "00_20260731120000000.jpg"
    jpeg.write_bytes(b"jpeg")
    jpg.write_bytes(b"jpg")
    assert latest_capture_image(tmp_path) == jpg


def test_accepts_str_path(tmp_path):
    path = tmp_path / "00_20260731120000000.jpeg"
    path.write_bytes(b"x")
    assert latest_capture_image(str(tmp_path)) == path
