"""embodied-agent debug vm 的单文件照片池 helper 测试（issue #21）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from embodied_agent.cli import _convert_moves, _single_image_pool


class TestSingleImagePool:
    def test_creates_single_file_pool(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        src_dir = tmp_path / "data" / "image_pool"
        src_dir.mkdir(parents=True)
        (src_dir / "taskcard1.jpeg").write_bytes(b"\xff\xd8\xff-taskcard1")

        pool = _single_image_pool("taskcard1")

        pool_dir = Path(pool)
        assert pool_dir.name == ".single_taskcard1"
        files = list(pool_dir.iterdir())
        assert len(files) == 1  # 池内只有一张 → CAPTURE 恒返回它
        assert files[0].name == "taskcard1.jpeg"
        assert files[0].read_bytes() == b"\xff\xd8\xff-taskcard1"

    def test_idempotent_and_refreshes_stale_copy(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        src_dir = tmp_path / "data" / "image_pool"
        src_dir.mkdir(parents=True)
        (src_dir / "taskcard2.jpeg").write_bytes(b"v1")
        _single_image_pool("taskcard2")
        _single_image_pool("taskcard2")  # 幂等：内容一致不重复写

        (src_dir / "taskcard2.jpeg").write_bytes(b"v2-longer")  # 源更新后重新复制
        pool = _single_image_pool("taskcard2")
        assert (Path(pool) / "taskcard2.jpeg").read_bytes() == b"v2-longer"

    def test_missing_image_exits(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        with pytest.raises(SystemExit, match="任务卡照片不存在"):
            _single_image_pool("taskcard1")


class TestConvertMoves:
    def test_chinese_colors(self):
        assert _convert_moves(("黄:红", "绿:蓝")) == ["YELLOW:RED", "GREEN:BLUE"]

    def test_english_colors_normalized(self):
        assert _convert_moves(("yellow:red",)) == ["YELLOW:RED"]

    def test_mixed_and_whitespace(self):
        assert _convert_moves((" 黄 : RED ",)) == ["YELLOW:RED"]

    def test_bad_format_exits(self):
        with pytest.raises(SystemExit, match="--move 格式错误"):
            _convert_moves(("黄-红",))
        with pytest.raises(SystemExit, match="--move 格式错误"):
            _convert_moves(("黄:红:蓝",))
        with pytest.raises(SystemExit, match="--move 格式错误"):
            _convert_moves(("黄:",))
