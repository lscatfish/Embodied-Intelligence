"""
分布式通信协议模块 — AI 盒子与 PC 端通信格式定义

功能：
1. 定义消息格式
2. 消息编解码
3. 消息类型枚举

使用：
    from distributed_protocol import Message, MessageType, encode_message, decode_message
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, asdict
from enum import Enum
from typing import Any, Dict, Optional


class MessageType(Enum):
    """消息类型枚举"""
    # AI 盒子 → PC 端
    VOICE_COMMAND = "voice_command"          # 语音指令
    WAKEUP_DETECTED = "wakeup_detected"      # 唤醒检测
    STATUS_UPDATE = "status_update"          # 状态更新
    
    # PC 端 → AI 盒子
    TASK_RESULT = "task_result"              # 任务结果
    SPEAK_TEXT = "speak_text"                # 播报文本
    SYSTEM_STATUS = "system_status"          # 系统状态
    
    # 双向
    HEARTBEAT = "heartbeat"                  # 心跳
    ERROR = "error"                          # 错误


@dataclass
class Message:
    """通信消息"""
    msg_type: MessageType
    data: Dict[str, Any]
    timestamp: float = None
    sender: str = "unknown"
    
    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = time.time()


def encode_message(msg: Message) -> str:
    """编码消息为 JSON 字符串"""
    msg_dict = asdict(msg)
    msg_dict["msg_type"] = msg.msg_type.value
    return json.dumps(msg_dict, ensure_ascii=False)


def decode_message(json_str: str) -> Optional[Message]:
    """解码 JSON 字符串为消息"""
    try:
        data = json.loads(json_str)
        msg_type = MessageType(data["msg_type"])
        return Message(
            msg_type=msg_type,
            data=data["data"],
            timestamp=data.get("timestamp"),
            sender=data.get("sender", "unknown")
        )
    except (json.JSONDecodeError, KeyError, ValueError) as e:
        print(f"消息解码失败: {e}")
        return None


# ─── 消息构造函数 ─────────────────────────────────────────

def create_voice_command(command: str, confidence: float = 1.0) -> Message:
    """创建语音指令消息"""
    return Message(
        msg_type=MessageType.VOICE_COMMAND,
        data={
            "command": command,
            "confidence": confidence
        },
        sender="ai_box"
    )


def create_wakeup_detected(wakeup_word: str) -> Message:
    """创建唤醒检测消息"""
    return Message(
        msg_type=MessageType.WAKEUP_DETECTED,
        data={
            "wakeup_word": wakeup_word
        },
        sender="ai_box"
    )


def create_task_result(task_type: str, success: bool, result: Dict[str, Any], tts_text: str = "") -> Message:
    """创建任务结果消息"""
    return Message(
        msg_type=MessageType.TASK_RESULT,
        data={
            "task_type": task_type,
            "success": success,
            "result": result,
            "tts_text": tts_text
        },
        sender="pc"
    )


def create_speak_text(text: str, priority: int = 1) -> Message:
    """创建播报文本消息"""
    return Message(
        msg_type=MessageType.SPEAK_TEXT,
        data={
            "text": text,
            "priority": priority
        },
        sender="pc"
    )


def create_heartbeat() -> Message:
    """创建心跳消息"""
    return Message(
        msg_type=MessageType.HEARTBEAT,
        data={"timestamp": time.time()},
        sender="system"
    )


def create_error(error_msg: str, error_code: int = 0) -> Message:
    """创建错误消息"""
    return Message(
        msg_type=MessageType.ERROR,
        data={
            "error_msg": error_msg,
            "error_code": error_code
        },
        sender="system"
    )


# ─── 消息解析函数 ─────────────────────────────────────────

def parse_voice_command(msg: Message) -> tuple[str, float]:
    """解析语音指令消息"""
    if msg.msg_type != MessageType.VOICE_COMMAND:
        raise ValueError("不是语音指令消息")
    
    command = msg.data.get("command", "")
    confidence = msg.data.get("confidence", 1.0)
    return command, confidence


def parse_task_result(msg: Message) -> tuple[str, bool, Dict[str, Any], str]:
    """解析任务结果消息"""
    if msg.msg_type != MessageType.TASK_RESULT:
        raise ValueError("不是任务结果消息")
    
    task_type = msg.data.get("task_type", "")
    success = msg.data.get("success", False)
    result = msg.data.get("result", {})
    tts_text = msg.data.get("tts_text", "")
    return task_type, success, result, tts_text


def parse_speak_text(msg: Message) -> tuple[str, int]:
    """解析播报文本消息"""
    if msg.msg_type != MessageType.SPEAK_TEXT:
        raise ValueError("不是播报文本消息")
    
    text = msg.data.get("text", "")
    priority = msg.data.get("priority", 1)
    return text, priority


# ─── 测试代码 ─────────────────────────────────────────────

if __name__ == "__main__":
    # 测试消息编解码
    print("测试通信协议...")
    
    # 创建语音指令消息
    cmd_msg = create_voice_command("执行任务卡1", 0.95)
    encoded = encode_message(cmd_msg)
    print(f"编码消息: {encoded}")
    
    # 解码消息
    decoded = decode_message(encoded)
    if decoded:
        command, confidence = parse_voice_command(decoded)
        print(f"解码成功: 指令={command}, 置信度={confidence}")
    
    # 创建任务结果消息
    result_msg = create_task_result(
        task_type="taskcard1",
        success=True,
        result={"description": "场景中有6个物品"},
        tts_text="场景识别完成"
    )
    encoded = encode_message(result_msg)
    print(f"编码结果: {encoded}")
    
    decoded = decode_message(encoded)
    if decoded:
        task_type, success, result, tts_text = parse_task_result(decoded)
        print(f"解码成功: 任务={task_type}, 成功={success}, TTS={tts_text}")
    
    print("通信协议测试完成")