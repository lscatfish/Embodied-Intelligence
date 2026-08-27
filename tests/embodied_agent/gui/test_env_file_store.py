# SPDX-License-Identifier: Apache-2.0
"""`EnvFileStore` 白名单式 .env 读写服务单元测试（唯一实现，issue #934）。

四条路径：read 解析 / validate 校验 / update 保留式编辑 / 模板补建。
两现场实例（`BRIDGE_ENV` / `SPEECH_BOX_ENV`）的行为锁分别在
`tests/embodied_agent/deploy/test_eai_box_env.py` 与
`tests/embodied_agent/gui/test_speech_box_deploy.py`，此处不重复锁现场行为。
"""

from __future__ import annotations

import pytest

from embodied_agent.gui.ops import env_file
from embodied_agent.gui.ops.env_file import EnvFileStore


@pytest.fixture
def store(tmp_path) -> EnvFileStore:
    """指向临时目录的最小实例：两个白名单 key，其一为整数键，带补建模板。"""
    return EnvFileStore(
        tmp_path / ".env",
        frozenset({"HOST", "PORT"}),
        frozenset({"PORT"}),
        template="# header\nHOST=0.0.0.0\nPORT=8765\n",
    )


# ─── read ───


def test_read_parses_key_value_and_skips_noise(store):
    store.env_path.write_text(
        "# comment\nHOST=1.2.3.4\n\nno-equal-line\nPORT = 9000 \n",
        encoding="utf-8",
    )
    assert store.read() == {"HOST": "1.2.3.4", "PORT": "9000"}


# ─── validate ───


def test_validate_drops_unknown_keys_and_strips_values(store):
    validated = store.validate({"HOST": " 1.2.3.4 ", "UNKNOWN": "x", "PORT": 9000})
    assert validated == {"HOST": "1.2.3.4", "PORT": "9000"}


def test_validate_rejects_empty_value(store):
    with pytest.raises(ValueError, match="不能为空"):
        store.validate({"HOST": "   "})


def test_validate_rejects_non_int_for_int_keys(store):
    with pytest.raises(ValueError, match="必须是整数"):
        store.validate({"PORT": "abc"})


# ─── update ───


def test_update_replaces_known_and_keeps_other_lines(store):
    store.env_path.write_text("# keep me\nHOST=1.1.1.1\nPORT=8765\n", encoding="utf-8")
    store.update({"PORT": "9999"})
    text = store.env_path.read_text(encoding="utf-8")
    assert "PORT=9999" in text
    assert "HOST=1.1.1.1" in text
    assert "# keep me" in text


def test_update_appends_missing_key(store):
    store.env_path.write_text("HOST=1.1.1.1\n", encoding="utf-8")
    store.update({"PORT": "9000"})
    assert "PORT=9000" in store.env_path.read_text(encoding="utf-8")


def test_update_rejects_invalid_before_touching_disk(store):
    store.env_path.write_text("HOST=1.1.1.1\n", encoding="utf-8")
    with pytest.raises(ValueError):
        store.update({"PORT": "abc", "HOST": "2.2.2.2"})
    # validate 先于落盘：非法输入不得改动文件任何内容
    assert store.env_path.read_text(encoding="utf-8") == "HOST=1.1.1.1\n"


# ─── 模板补建 ───


def test_read_rebuilds_missing_file_from_template(store):
    assert not store.env_path.exists()
    data = store.read()
    assert data == {"HOST": "0.0.0.0", "PORT": "8765"}
    assert store.env_path.read_text(encoding="utf-8") == store.template


def test_update_rebuilds_missing_file_from_template(store):
    store.update({"PORT": "9000"})
    text = store.env_path.read_text(encoding="utf-8")
    assert "# header" in text  # 模板先补建，再在其上做保留式编辑
    assert "PORT=9000" in text
    assert "HOST=0.0.0.0" in text


def test_read_missing_file_without_template_raises(tmp_path):
    bare = EnvFileStore(tmp_path / ".env", frozenset({"HOST"}))
    with pytest.raises(FileNotFoundError):
        bare.read()


# ─── 现场实例装配（常量单一事实来源） ───


def test_bridge_env_assembled_from_module_constants():
    assert env_file.BRIDGE_ENV.env_path == env_file.ENV_PATH
    assert env_file.BRIDGE_ENV.editable_keys == frozenset(env_file.EDITABLE_KEYS)
    assert env_file.BRIDGE_ENV.int_keys == frozenset(env_file.INT_KEYS)
