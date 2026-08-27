# SPDX-License-Identifier: Apache-2.0
"""VisibilityPolicy 单元测试：Web 可见性裁决（debug 隐藏 + info 节流 + error 直通）。"""

from __future__ import annotations

from embodied_agent.gui.logs.visibility import VisibilityPolicy


def _entry(level: str = "info", module: str = "robot", action: str = "get_pose") -> dict:
    return {"level": level, "module": module, "action": action, "message": "x"}


def test_debug_hidden():
    p = VisibilityPolicy()
    assert p.visible(_entry("debug")) is False


def test_error_warning_always_visible():
    p = VisibilityPolicy()
    assert p.visible(_entry("error")) is True
    assert p.visible(_entry("warning")) is True


def test_info_first_visible_then_deduped_within_window(monkeypatch):
    p = VisibilityPolicy()
    times = iter([0.0, 0.5, 1.0])
    monkeypatch.setattr("embodied_agent.gui.logs.visibility.time.monotonic", lambda: next(times))
    assert p.visible(_entry()) is True  # 首条下发
    assert p.visible(_entry()) is False  # 0.5s 后同 key 抑制
    assert p.visible(_entry()) is False  # 1.0s 仍 <2s 抑制（窗口不滑动）


def test_info_visible_after_window_reset(monkeypatch):
    p = VisibilityPolicy()
    times = iter([0.0, 2.5])
    monkeypatch.setattr("embodied_agent.gui.logs.visibility.time.monotonic", lambda: next(times))
    assert p.visible(_entry()) is True
    assert p.visible(_entry()) is True  # 2.5s > 2s，窗口重置，再下发


def test_different_action_not_deduped(monkeypatch):
    p = VisibilityPolicy()
    times = iter([0.0, 0.1])
    monkeypatch.setattr("embodied_agent.gui.logs.visibility.time.monotonic", lambda: next(times))
    assert p.visible(_entry(action="movej")) is True
    assert p.visible(_entry(action="get_pose")) is True  # 不同 action 不互相抑制


def test_speech_no_module_not_deduped():
    # speech/eai_box 源 module 为空，事件驱动，不节流
    p = VisibilityPolicy()
    assert p.visible(_entry(module="")) is True
    assert p.visible(_entry(module="")) is True
