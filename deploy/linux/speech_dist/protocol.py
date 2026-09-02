# SPDX-License-Identifier: Apache-2.0
"""WebSocket and HTTP message protocols."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


class BridgeHello(BaseModel):
    type: Literal["hello"] = "hello"
    sample_rate: int = 16000
    channels: int = 1
    sample_width: int = 2


class PlaybackControl(BaseModel):
    type: Literal["playback_start", "playback_end", "cancel_playback", "playback_done", "ping", "pong"]
    sample_rate: int | None = Field(default=None, description="Playback sample rate for playback_start")
    channels: int | None = Field(default=None)
    sample_width: int | None = Field(default=None)
    cancelled: bool | None = Field(default=None, description="playback_done: 播放是否被打断")
    seq: int | None = Field(
        default=None,
        description="播放序号：playback_start 下发，playback_done 回显（防连续播报回执串话）",
    )


class AgentEvent(BaseModel):
    event: Literal[
        "wakeup.detected",
        "asr.final",
        "asr.failed",
        "tts.started",
        "tts.finished",
        "tts.cancelled",
    ]
    session_id: str
    timestamp: str = Field(default_factory=utc_now_iso)
    wakeup_source: str | None = None
    text: str | None = None
    error_code: str | None = None
    message: str | None = None
    retryable: bool | None = None
    input_mode: str | None = None
    record_seconds: float | None = None
    sample_rate: int | None = None
    backend: str | None = None
    voice: str | None = None
    duration_ms: float | None = None
    cancel_source: str | None = None


class AsrRequest(BaseModel):
    request_id: str
    mode: Literal["live_capture"] = "live_capture"
    wakeup_required: bool = True
    prewoken: bool = False
    wakeup_timeout_s: float = 30.0
    start_timeout_s: float = 5.0
    max_record_seconds: float = 10.0
    vad_threshold: float = 0.5
    language: str = "zh-CN"
    context: dict[str, Any] = Field(default_factory=dict)


class AsrResponse(BaseModel):
    ok: bool
    error_code: str = "OK"
    message: str = "asr ok"
    retryable: bool = False
    result_digest: dict[str, Any]


class TtsRequest(BaseModel):
    request_id: str
    text: str
    backend: Literal["piper", "edge_tts"] = "piper"
    voice: str = "default"
    interrupt_policy: Literal["cancel_on_wakeup", "none"] = "cancel_on_wakeup"
    context: dict[str, Any] = Field(default_factory=dict)


class TtsResponse(BaseModel):
    ok: bool
    error_code: str = "OK"
    message: str = "tts ok"
    result_digest: dict[str, Any]


class TtsCancelRequest(BaseModel):
    request_id: str
    cancel_source: str = "pc_client"
