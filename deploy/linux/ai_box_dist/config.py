"""AI 盒子分布式客户端配置。"""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AiBoxConfig(BaseSettings):
    """AI 盒子客户端环境配置（从 .env 加载）。"""

    model_config = SettingsConfigDict(
        env_prefix="AI_BOX_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 网络
    pc_host: str = Field(default="192.168.1.100", description="PC 主控 IP 地址")
    pc_port: int = Field(default=8766, description="PC 分布式服务端端口")

    # 音频
    sample_rate: int = Field(default=16000, description="采样率")
    channels: int = Field(default=1, description="声道数")
    sample_width: int = Field(default=2, description="采样位宽（字节）")
    chunk_ms: int = Field(default=100, description="音频分块时长(ms)")

    # 超时
    wakeup_timeout_s: float = Field(default=60.0, description="唤醒等待超时")
    asr_start_timeout_s: float = Field(default=10.0, description="ASR 开始说话超时")
    asr_max_record_seconds: float = Field(default=10.0, description="ASR 最大录音时长")
    reconnect_interval_s: float = Field(default=3.0, description="断线重连间隔")
    heartbeat_interval_s: float = Field(default=10.0, description="心跳发送间隔")

    # 语音模型
    vad_threshold: float = Field(default=0.35, description="VAD 触发阈值")
    asr_model_dir: str = Field(default="./MODELS/asr", description="ASR 模型目录")
    vad_model_path: str = Field(default="./resources/silero_vad.onnx", description="VAD 模型路径")
    tts_backend: str = Field(default="piper", description="TTS 后端")
    tts_model_path: str = Field(default="./MODELS/tts", description="TTS 模型路径")

    # 资源
    speech_assets_dir: str = Field(default="./assets/speech", description="预合成语音文件目录")
