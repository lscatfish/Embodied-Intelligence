"""分布式竞赛通信模块。

AI 盒子（语音唤醒+ASR+TTS）通过 TCP Socket 连接 PC 主控，
PC 复用现有 RobotService/VisionService/AIClient 执行任务。

消息格式：JSON over TCP，LF 分隔。
"""

from embodied_agent.distributed.protocol import (
    DecodeError,
    Message,
    MessageType,
    create_heartbeat,
    create_speak_text,
    create_task_result,
    create_voice_command,
    create_wakeup_detected,
    decode_message,
    encode_message,
)
from embodied_agent.distributed.server import DistributedServer

__all__ = [
    "DistributedServer",
    "Message",
    "MessageType",
    "DecodeError",
    "encode_message",
    "decode_message",
    "create_voice_command",
    "create_wakeup_detected",
    "create_task_result",
    "create_speak_text",
    "create_heartbeat",
]
