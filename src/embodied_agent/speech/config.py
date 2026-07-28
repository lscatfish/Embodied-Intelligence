"""Speech subsystem configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
SPEECH_MODELS_ROOT = REPO_ROOT / "speech_models"
SPEECH_RESOURCES = SPEECH_MODELS_ROOT / "speech_resources"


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
    log_ingest_port: int = Field(default=8081, description="PC log ingest port for bridge push (EAI_BOX logs)")
    bridge_target_host: str = Field(
        default="192.168.1.153",
        description="PC IP address that the EAI_BOX bridge connects to",
    )

    # Models (speech_models/ extracted from aubo_dev)
    keyword_model_path: Path = Field(
        default=SPEECH_RESOURCES / "wakeup_xiaoyitx.table",
        description="Azure keyword recognition model (.table)",
    )
    wakeup_engine: Literal["azure", "porcupine", "oww"] = Field(
        default="azure",
        description="Wake word engine type",
    )
    oww_model_dir: Path = Field(
        default=REPO_ROOT / "openWakeWord" / "models",
        description="openWakeWord ONNX 模型目录（melspectrogram.onnx + embedding_model.onnx）",
    )
    oww_classifier_path: Path = Field(
        default=REPO_ROOT / "openWakeWord" / "output" / "xiaoju_wakeword.pkl",
        description="openWakeWord 唤醒词分类器模型路径",
    )
    oww_threshold: float = Field(default=0.6, ge=0.0, le=1.0, description="OWW 唤醒词检测阈值")
    vad_model_path: Path = Field(
        default=SPEECH_RESOURCES / "silero_vad.onnx",
        description="Silero VAD ONNX model",
    )
    vad_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    vad_min_speech_ms: int = Field(default=128)
    vad_min_silence_ms: int = Field(default=800)

    asr_model_dir: Path = Field(
        default=SPEECH_MODELS_ROOT / "asr",
        description="Qwen3-ASR model directory",
    )
    asr_feature_dim: int = Field(default=128)
    asr_decoding_method: Literal["greedy_search", "modified_beam_search"] = Field(default="greedy_search")
    asr_num_threads: int = Field(default=2)
    asr_provider: Literal["cpu", "cuda", "tensorrt"] = Field(default="cuda")
    asr_idle_unload_s: float = Field(
        default=0.0,
        description="ASR 解码完成后先卸载引擎释放显存再返回识别结果的开关：>0 启用，0 禁用（显存常驻）",
    )

    tts_model_path: Path = Field(
        default=SPEECH_MODELS_ROOT / "tts" / "zh" / "zh_CN-huayan-medium.onnx",
        description="Piper TTS ONNX model",
    )
    tts_config_path: Path | None = Field(default=None)
    tts_length_scale: float = Field(default=1.05)
    tts_noise_scale: float = Field(default=0.6)
    tts_noise_w: float = Field(default=0.75)

    # Timeouts
    wakeup_timeout_s: float = Field(default=30.0)
    asr_start_timeout_s: float = Field(default=5.0)
    asr_max_record_seconds: float = Field(default=10.0)

    # Wake word acknowledgment
    wakeup_reply_path: Path | None = Field(
        default=REPO_ROOT / "assets" / "speech" / "wakeup_reply.wav",
        description="Pre-synthesized WAV played right after wake word detection; None disables",
    )

    @property
    def bridge_chunk_samples(self) -> int:
        return int(self.sample_rate * self.bridge_chunk_ms / 1000)

    @property
    def asr_tokens_path(self) -> Path:
        return self.asr_model_dir / "tokenizer" / "tokens.txt"
