"""Speech subsystem configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SpeechConfig(BaseSettings):
    """Environment-driven configuration for the speech subsystem."""

    model_config = SettingsConfigDict(
        env_prefix="AUBO_SPEECH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Audio
    sample_rate: int = Field(default=16000, description="Capture/ASR/VAD sample rate")
    channels: int = Field(default=1, description="Mono audio")
    sample_width: int = Field(default=2, description="Bytes per sample (2 = int16)")
    bridge_chunk_ms: int = Field(default=100, description="EAI_BOX -> PC chunk duration")

    # Network
    pc_host: str = Field(default="0.0.0.0", description="PC service bind host")
    pc_port: int = Field(default=9000, description="PC WebSocket port")
    pc_http_port: int = Field(default=8765, description="PC HTTP port")
    eai_box_host: str = Field(default="192.168.1.153", description="PC IP for bridge target")

    # Models
    porcupine_keyword_path: Path = Field(default=Path("resources/xiaojutongxue.ppn"))
    porcupine_access_key: str | None = Field(default=None)
    porcupine_model_path: Path | None = Field(default=None)
    porcupine_sensitivity: float = Field(default=0.5, ge=0.0, le=1.0)

    vad_model_path: Path = Field(default=Path("resources/silero_vad.onnx"))
    vad_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    vad_min_speech_ms: int = Field(default=128)
    vad_min_silence_ms: int = Field(default=800)

    asr_model_dir: Path = Field(default=Path("MODELS/asr"))
    asr_feature_dim: int = Field(default=128)
    asr_decoding_method: Literal["greedy_search", "modified_beam_search"] = Field(default="greedy_search")
    asr_num_threads: int = Field(default=2)
    asr_provider: Literal["cpu", "cuda"] = Field(default="cpu")

    tts_model_path: Path = Field(default=Path("MODELS/tts/zh/zh_CN-huayan-medium.onnx"))
    tts_config_path: Path | None = Field(default=None)
    tts_length_scale: float = Field(default=1.05)
    tts_noise_scale: float = Field(default=0.6)
    tts_noise_w: float = Field(default=0.75)

    # Timeouts
    wakeup_timeout_s: float = Field(default=30.0)
    asr_start_timeout_s: float = Field(default=5.0)
    asr_max_record_seconds: float = Field(default=10.0)

    @property
    def bridge_chunk_samples(self) -> int:
        return int(self.sample_rate * self.bridge_chunk_ms / 1000)

    @property
    def asr_tokens_path(self) -> Path:
        return self.asr_model_dir / "tokenizer" / "tokens.txt"
