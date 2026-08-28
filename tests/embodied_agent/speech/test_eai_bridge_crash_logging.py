# SPDX-License-Identifier: Apache-2.0
"""崩溃捕获测试：run_eai_bridge 捕获未处理异常 -> logger.exception -> re-raise。

背景：原先 run_eai_bridge 仅 except KeyboardInterrupt，未捕获异常的 traceback 走 Python
默认 excepthook（stderr），不进 loguru，_WsLogPushSink 收不到 -> 前端看不到崩溃原因。
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from loguru import logger

from embodied_agent.speech.eai_bridge import run_eai_bridge


def test_crash_logged_and_reraised() -> None:
    """run() 抛异常时，traceback 进 loguru（可推送/进 stderr），且异常 re-raise 保持非零退出码。"""
    messages: list[str] = []
    sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
    try:
        with (
            patch("embodied_agent.speech.eai_bridge.SpeechConfig"),
            patch("embodied_agent.speech.eai_bridge.EaiAudioBridge") as mock_cls,
        ):
            mock_bridge = MagicMock()
            mock_bridge.run = AsyncMock(side_effect=RuntimeError("boom"))
            mock_cls.return_value = mock_bridge
            with pytest.raises(RuntimeError, match="boom"):
                run_eai_bridge()
    finally:
        logger.remove(sink_id)
    assert any("EAI_BOX bridge crashed" in m for m in messages)
    assert any("RuntimeError" in m for m in messages)


def test_keyboard_interrupt_not_logged_as_crash() -> None:
    """KeyboardInterrupt 仍走原分支（正常停止），不触发崩溃日志。"""
    messages: list[str] = []
    sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
    try:
        with (
            patch("embodied_agent.speech.eai_bridge.SpeechConfig"),
            patch("embodied_agent.speech.eai_bridge.EaiAudioBridge") as mock_cls,
        ):
            mock_bridge = MagicMock()
            mock_bridge.run = AsyncMock(side_effect=KeyboardInterrupt())
            mock_cls.return_value = mock_bridge
            run_eai_bridge()  # 不应 raise
    finally:
        logger.remove(sink_id)
    assert any("EAI_BOX bridge stopped" in m for m in messages)
    assert not any("EAI_BOX bridge crashed" in m for m in messages)
