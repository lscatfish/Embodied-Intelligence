"""分布式通信协议：消息类型定义、编解码、构造与解析函数。

消息格式：JSON over TCP，每条消息以 LF（\\n）结尾。
消息体结构：
    {"msg_type": "voice_command", "data": {...}, "timestamp": 1234567890.0, "sender": "ai_box"}
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from enum import Enum
from typing import Any


class DecodeError(Exception):
    """消息解码失败。"""


class MessageType(str, Enum):
    """消息类型枚举。值即 JSON 中的 msg_type 字段。"""

    # AI 盒子 → PC
    VOICE_COMMAND = "voice_command"
    WAKEUP_DETECTED = "wakeup_detected"
    HEARTBEAT = "heartbeat"

    # PC → AI 盒子
    TASK_RESULT = "task_result"
    SPEAK_TEXT = "speak_text"
    SPEAK_FILE = "speak_file"
    SYSTEM_STATUS = "system_status"
    ERROR = "error"

    # 双向
    TTS_FINISHED = "tts_finished"


@dataclass
class Message:
    """通信消息。"""

    msg_type: MessageType
    data: dict[str, Any]
    timestamp: float = 0.0
    sender: str = "unknown"

    def __post_init__(self) -> None:
        if self.timestamp == 0.0:
            self.timestamp = time.time()


def encode_message(msg: Message) -> bytes:
    """编码消息为 JSON + LF 的字节序列。"""
    msg_dict = asdict(msg)
    msg_dict["msg_type"] = msg.msg_type.value
    return (json.dumps(msg_dict, ensure_ascii=False) + "\n").encode("utf-8")


def decode_message(raw: bytes | str) -> Message:
    """解码 JSON 字节/字符串为消息。失败抛 DecodeError。"""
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


# ─── 消息构造函数 ─────────────────────────────────────────


def create_voice_command(command: str, confidence: float = 1.0) -> Message:
    return Message(
        msg_type=MessageType.VOICE_COMMAND,
        data={"command": command, "confidence": confidence},
        sender="ai_box",
    )


def create_wakeup_detected(wakeup_word: str = "") -> Message:
    return Message(msg_type=MessageType.WAKEUP_DETECTED, data={"wakeup_word": wakeup_word}, sender="ai_box")


def create_task_result(
    task_type: str, success: bool, result: dict[str, Any], tts_text: str = ""
) -> Message:
    return Message(
        msg_type=MessageType.TASK_RESULT,
        data={"task_type": task_type, "success": success, "result": result, "tts_text": tts_text},
        sender="pc",
    )


def create_speak_text(text: str, request_id: str = "") -> Message:
    return Message(
        msg_type=MessageType.SPEAK_TEXT,
        data={"text": text, "request_id": request_id},
        sender="pc",
    )


def create_speak_file(wav_path: str, request_id: str = "") -> Message:
    return Message(
        msg_type=MessageType.SPEAK_FILE,
        data={"wav_path": wav_path, "request_id": request_id},
        sender="pc",
    )


def create_tts_finished(request_id: str) -> Message:
    return Message(
        msg_type=MessageType.TTS_FINISHED,
        data={"request_id": request_id},
        sender="ai_box",
    )


def create_heartbeat() -> Message:
    return Message(msg_type=MessageType.HEARTBEAT, data={"timestamp": time.time()}, sender="system")
