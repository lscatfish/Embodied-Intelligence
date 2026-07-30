"""分布式通信协议测试。"""

from __future__ import annotations

import pytest

from embodied_agent.distributed.protocol import (
    DecodeError,
    Message,
    MessageType,
    create_heartbeat,
    create_speak_file,
    create_speak_text,
    create_task_result,
    create_tts_finished,
    create_voice_command,
    create_wakeup_detected,
    decode_message,
    encode_message,
)


class TestMessageEncodeDecode:
    """消息编解码测试。"""

    def test_voice_command_roundtrip(self):
        msg = create_voice_command("执行任务一", 0.95)
        encoded = encode_message(msg)
        assert b"\n" in encoded

        decoded = decode_message(encoded)
        assert decoded.msg_type == MessageType.VOICE_COMMAND
        assert decoded.data["command"] == "执行任务一"
        assert decoded.data["confidence"] == 0.95
        assert decoded.sender == "ai_box"

    def test_wakeup_detected_roundtrip(self):
        msg = create_wakeup_detected("小具同学")
        decoded = decode_message(encode_message(msg))
        assert decoded.msg_type == MessageType.WAKEUP_DETECTED
        assert decoded.data["wakeup_word"] == "小具同学"

    def test_task_result_roundtrip(self):
        msg = create_task_result("task1", True, {"description": "场景识别完成"}, tts_text="场景中有6个物品")
        decoded = decode_message(encode_message(msg))
        assert decoded.msg_type == MessageType.TASK_RESULT
        assert decoded.data["success"] is True
        assert decoded.data["tts_text"] == "场景中有6个物品"
        assert decoded.data["result"]["description"] == "场景识别完成"

    def test_speak_text_roundtrip(self):
        msg = create_speak_text("你好", request_id="req-123")
        decoded = decode_message(encode_message(msg))
        assert decoded.msg_type == MessageType.SPEAK_TEXT
        assert decoded.data["text"] == "你好"
        assert decoded.data["request_id"] == "req-123"

    def test_speak_file_roundtrip(self):
        msg = create_speak_file("start_task1.wav", request_id="req-456")
        decoded = decode_message(encode_message(msg))
        assert decoded.msg_type == MessageType.SPEAK_FILE
        assert decoded.data["wav_path"] == "start_task1.wav"
        assert decoded.data["request_id"] == "req-456"

    def test_tts_finished_roundtrip(self):
        msg = create_tts_finished("req-789")
        decoded = decode_message(encode_message(msg))
        assert decoded.msg_type == MessageType.TTS_FINISHED
        assert decoded.data["request_id"] == "req-789"

    def test_heartbeat_roundtrip(self):
        msg = create_heartbeat()
        decoded = decode_message(encode_message(msg))
        assert decoded.msg_type == MessageType.HEARTBEAT
        assert "timestamp" in decoded.data

    def test_chinese_text_preserved(self):
        """中文文本在编解码后应保持原样。"""
        text = "把红色方块放到蓝色托盘"
        msg = create_voice_command(text)
        decoded = decode_message(encode_message(msg))
        assert decoded.data["command"] == text

    def test_decode_empty_raises(self):
        with pytest.raises(DecodeError):
            decode_message(b"")
        with pytest.raises(DecodeError):
            decode_message(b"   \n  ")

    def test_decode_invalid_json_raises(self):
        with pytest.raises(DecodeError):
            decode_message(b"not json\n")

    def test_decode_unknown_type_raises(self):
        raw = b'{"msg_type": "unknown_type", "data": {}, "sender": "test"}\n'
        with pytest.raises(DecodeError):
            decode_message(raw)

    def test_decode_string_input(self):
        """支持字符串输入（不只是 bytes）。"""
        msg = create_heartbeat()
        encoded = encode_message(msg).decode("utf-8")
        decoded = decode_message(encoded)
        assert decoded.msg_type == MessageType.HEARTBEAT

    def test_message_auto_timestamp(self):
        """消息创建时自动填充 timestamp。"""
        msg = Message(msg_type=MessageType.HEARTBEAT, data={})
        assert msg.timestamp > 0

    def test_message_custom_sender(self):
        msg = Message(msg_type=MessageType.HEARTBEAT, data={}, sender="custom")
        decoded = decode_message(encode_message(msg))
        assert decoded.sender == "custom"
