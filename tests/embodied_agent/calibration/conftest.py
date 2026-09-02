# SPDX-License-Identifier: Apache-2.0
"""calibration 域测试共享 fixture（issue #783）：VISION_BACKEND=opencv 的 AppConfig。

补偿会话测试（test_compensation_session / test_compensation_centering）共用；
本目录 test_verticality.py 自带同名 config fixture（模块内 fixture 优先遮蔽，
行为不变）。
"""

from __future__ import annotations

import pytest

from embodied_agent.config import AppConfig


@pytest.fixture
def config(monkeypatch):
    monkeypatch.setenv("VISION_BACKEND", "opencv")
    return AppConfig(_env_file=None)
