# SPDX-License-Identifier: Apache-2.0
"""Protocol message tests."""

from __future__ import annotations

from embodied_agent.speech.protocol import AgentEvent, AsrRequest, PlaybackControl


def test_asr_request_defaults() -> None:
    req = AsrRequest(request_id="test-001")
    assert req.mode == "live_capture"
    assert req.wakeup_required is True
    assert req.vad_threshold == 0.5


def test_agent_event_wakeup() -> None:
    ev = AgentEvent(event="wakeup.detected", session_id="s1")
    assert ev.event == "wakeup.detected"
    assert ev.model_dump(mode="json")["session_id"] == "s1"


def test_playback_control_cancel() -> None:
    msg = PlaybackControl(type="cancel_playback")
    assert msg.model_dump_json(exclude_none=True) == '{"type":"cancel_playback"}'
