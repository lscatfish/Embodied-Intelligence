"""AI 盒子与 PC 端通信协议（与 src/embodied_agent/distributed/protocol.py 一致）。

消息格式：JSON over TCP，每条消息以 LF（\\n）结尾。
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any


class DecodeError(Exception):
    pass


class MessageType(str, Enum):
    VOICE_COMMAND = "voice_command"
    WAKEUP_DETECTED = "wakeup_detected"
    HEARTBEAT = "heartbeat"
    TASK_RESULT = "task_result"
    SPEAK_TEXT = "speak_text"
    SPEAK_FILE = "speak_file"
    SYSTEM_STATUS = "system_status"
    ERROR = "error"
    TTS_FINISHED = "tts_finished"


@dataclass
class Message:
    msg_type: MessageType
    data: dict[str, Any]
    timestamp: float = 0.0
    sender: str = "unknown"

    def __post_init__(self) -> None:
        if self.timestamp == 0.0:
            self.timestamp = time.time()


def encode_message(msg: Message) -> bytes:
    msg_dict = asdict(msg)
    msg_dict["msg_type"] = msg.msg_type.value
    return (json.dumps(msg_dict, ensure_ascii=False) + "\n").encode("utf-8")


def decode_message(raw: bytes | str) -> Message:
    if isinstance(raw, bytes):
        text = raw.decode("utf-8", errors="replace")
    else:
        text = raw
    text = text.strip()
    if not text:
        raise DecodeError("空消息")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise DecodeError(f"JSON 解析失败: {exc}") from exc
    try:
        msg_type = MessageType(data["msg_type"])
    except (KeyError, ValueError) as exc:
        raise DecodeError(f"未知消息类型: {data.get('msg_type')}") from exc
    return Message(
        msg_type=msg_type,
        data=data.get("data", {}),
        timestamp=data.get("timestamp", 0.0),
        sender=data.get("sender", "unknown"),
    )


def create_voice_command(command: str, confidence: float = 1.0) -> Message:
    return Message(msg_type=MessageType.VOICE_COMMAND, data={"command": command, "confidence": confidence}, sender="ai_box")


def create_wakeup_detected(wakeup_word: str = "") -> Message:
    return Message(msg_type=MessageType.WAKEUP_DETECTED, data={"wakeup_word": wakeup_word}, sender="ai_box")


def create_heartbeat() -> Message:
    return Message(msg_type=MessageType.HEARTBEAT, data={"timestamp": time.time()}, sender="ai_box")


def create_tts_finished(request_id: str) -> Message:
    return Message(msg_type=MessageType.TTS_FINISHED, data={"request_id": request_id}, sender="ai_box")
