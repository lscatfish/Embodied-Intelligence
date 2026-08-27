# SPDX-License-Identifier: Apache-2.0
"""env_edit.update_env 统一语义测试（issue #373 / #381）。

覆盖：保留注释/未知键、大小写不敏感替换且保留原行写法、追加空行分隔与尾换行、
文件缺失、重复键、export 行、原子写。
"""

from __future__ import annotations

import os

from embodied_agent import env_edit
from embodied_agent.env_edit import update_env


def test_preserves_comments_blank_lines_and_unknown_keys(tmp_path):
    path = tmp_path / ".env"
    path.write_text("# 注释\n\nUNKNOWN_KEY=keep\nFOO=1\n", encoding="utf-8")
    update_env(path, {"FOO": "2"})
    text = path.read_text(encoding="utf-8")
    assert text == "# 注释\n\nUNKNOWN_KEY=keep\nFOO=2\n"


def test_replace_is_case_insensitive_and_preserves_original_spelling(tmp_path):
    path = tmp_path / ".env"
    # 行键小写、updates 键大写；替换后行键保持原小写写法的值被更新
    path.write_text("foo=old\n", encoding="utf-8")
    update_env(path, {"FOO": "new"})
    assert path.read_text(encoding="utf-8") == "foo=new\n"


def test_replace_preserves_leading_whitespace_and_spacing(tmp_path):
    path = tmp_path / ".env"
    path.write_text("  FOO  =old\n", encoding="utf-8")
    update_env(path, {"foo": "new"})
    assert path.read_text(encoding="utf-8") == "  FOO  =new\n"


def test_untouched_lines_keep_original_line_endings(tmp_path):
    path = tmp_path / ".env"
    path.write_bytes(b"# c\r\nFOO=1\nUNKNOWN=keep\r\n")
    update_env(path, {"FOO": "2"})
    data = path.read_bytes()
    assert data == b"# c\r\nFOO=2\nUNKNOWN=keep\r\n"


def test_appends_missing_keys_with_blank_separator_in_insertion_order(tmp_path):
    path = tmp_path / ".env"
    path.write_text("A=1\n", encoding="utf-8")
    update_env(path, {"B": "2", "C": "3"})
    assert path.read_text(encoding="utf-8") == "A=1\n\nB=2\nC=3\n"


def test_append_fixes_missing_trailing_newline_before_separator(tmp_path):
    path = tmp_path / ".env"
    path.write_text("A=1", encoding="utf-8")
    update_env(path, {"B": "2"})
    assert path.read_text(encoding="utf-8") == "A=1\n\nB=2\n"


def test_append_after_blank_line_adds_no_extra_blank(tmp_path):
    path = tmp_path / ".env"
    path.write_text("A=1\n\n", encoding="utf-8")
    update_env(path, {"B": "2"})
    assert path.read_text(encoding="utf-8") == "A=1\n\nB=2\n"


def test_file_always_ends_with_newline_even_without_appends(tmp_path):
    path = tmp_path / ".env"
    path.write_text("FOO=1\nUNKNOWN=keep", encoding="utf-8")
    update_env(path, {"FOO": "2"})
    assert path.read_text(encoding="utf-8") == "FOO=2\nUNKNOWN=keep\n"


def test_missing_file_appends_from_empty(tmp_path):
    path = tmp_path / ".env"
    update_env(path, {"A": "1", "B": "2"})
    assert path.read_text(encoding="utf-8") == "A=1\nB=2\n"


def test_duplicate_key_lines_all_replaced(tmp_path):
    path = tmp_path / ".env"
    path.write_text("FOO=1\nFOO=2\n", encoding="utf-8")
    update_env(path, {"FOO": "9"})
    assert path.read_text(encoding="utf-8") == "FOO=9\nFOO=9\n"


def test_export_lines_treated_as_unknown(tmp_path):
    path = tmp_path / ".env"
    path.write_text("export FOO=old\n", encoding="utf-8")
    update_env(path, {"FOO": "new"})
    # export 行不更新；FOO 视为缺失键追加
    assert path.read_text(encoding="utf-8") == "export FOO=old\n\nFOO=new\n"


def test_write_is_atomic_via_write_text_atomic(tmp_path, monkeypatch):
    calls: list[tuple] = []
    original = env_edit.write_text_atomic

    def spy(path, content):
        calls.append((path, content))
        original(path, content)

    monkeypatch.setattr(env_edit, "write_text_atomic", spy)
    path = tmp_path / ".env"
    update_env(path, {"A": "1"})
    assert calls == [(path, "A=1\n")]
    # 原子替换生效：目标文件存在且没有残留临时文件
    assert path.read_text(encoding="utf-8") == "A=1\n"
    assert [p for p in os.listdir(tmp_path) if p.endswith(".tmp")] == []
