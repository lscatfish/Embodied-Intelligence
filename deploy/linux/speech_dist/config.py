# SPDX-License-Identifier: Apache-2.0
"""盒子端推理服务配置（speech_dist 自包含包）。

与 src/embodied_agent/speech/config.py 同构，差异：
- 模型默认路径指向盒子端独立模型目录 ~/MyProj/speech_models（部署时随包传输）；
- 推理默认 provider=cpu、线程数 4；
- 本文件改动需同步 src 同名文件（反之亦然），见 speech/AGENTS.md 同步纪律。
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

MODELS_ROOT = Path.home() / "MyProj" / "speech_models"
SPEECH_RESOURCES = MODELS_ROOT / "speech_resources"


class SpeechConfig(BaseSettings):
    """Environment-driven configuration for the box-side speech service."""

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
    bridge_chunk_ms: int = Field(default=100, description="Capture chunk duration")

    # Network（PC IP 用于日志推送；部署时由 PC 侧自动 patch）
    pc_host: str = Field(default="0.0.0.0", description="Box service bind host")
    pc_http_port: int = Field(default=9765, description="HTTP/WS port")
    log_ingest_port: int = Field(default=8081, description="PC log ingest port for box log push")
    bridge_target_host: str = Field(
        default="192.168.1.153",
        description="PC IP that the box pushes logs to (patched at deploy time)",
    )

    # Models (~/MyProj/speech_models, transferred at deploy time)
    keyword_model_path: Path = Field(
        default=SPEECH_RESOURCES / "wakeup_xiaoyitx.table",
        description="Azure keyword recognition model (.table)",
    )
    wakeup_engine: Literal["azure", "kws"] = Field(
        default="azure",
        description="Wake word engine type (synced with frontend)",
    )
    kws_model_dir: Path = Field(
        default=MODELS_ROOT / "kws" / "sherpa-onnx-kws-zipformer-wenetspeech-3.3M-2024-01-01",
        description="sherpa-onnx KWS 模型目录（encoder/decoder/joiner/tokens）",
    )
    kws_keywords_file: Path = Field(
        default=MODELS_ROOT / "kws" / "keywords_xiaoju.txt",
        description="KWS 关键词文件（拼音分解 + 中文标注，默认小具同学）",
    )
    kws_threshold: float = Field(default=0.4, ge=0.0, le=1.0, description="KWS 触发阈值（spike 验证区间 0.2~0.4）")
    kws_num_threads: int = Field(default=2, ge=1, description="KWS 推理线程数")
    kws_precision: Literal["fp32", "int8"] = Field(default="fp32", description="KWS 模型精度（fp32 / int8 量化）")
    vad_model_path: Path = Field(
        default=SPEECH_RESOURCES / "silero_vad.onnx",
        description="Silero VAD ONNX model",
    )
    vad_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    vad_min_speech_ms: int = Field(default=128)
    vad_min_silence_ms: int = Field(default=800)

    asr_model_dir: Path = Field(
        default=MODELS_ROOT / "asr",
        description="Qwen3-ASR model directory",
    )
    asr_feature_dim: int = Field(default=128)
    asr_decoding_method: Literal["greedy_search", "modified_beam_search"] = Field(default="greedy_search")
    asr_num_threads: int = Field(default=4)
    asr_provider: Literal["cpu", "cuda", "tensorrt"] = Field(default="cpu")
    asr_idle_unload_s: float = Field(
        default=0.0,
        description="ASR 解码完成后卸载引擎释放内存：>0 启用，0 禁用（CPU 常驻）",
    )
    # 调试取证（issue #237）：设置后每个喂给 ASR 的 VAD 段转储为 wav，默认关闭
    debug_dump_dir: Path | None = Field(default=None, description="ASR 输入音频调试转储目录；None 关闭")

    tts_model_path: Path = Field(
        default=MODELS_ROOT / "tts" / "zh" / "zh_CN-huayan-medium.onnx",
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
    assets_dir: Path = Field(
        default=MODELS_ROOT / "speech",
        description="Pre-synthesized fixed speech assets directory",
    )
    wakeup_reply_path: Path | None = Field(
        default=MODELS_ROOT / "speech" / "wakeup_reply.wav",
        description="Pre-synthesized WAV played right after wake word detection; None disables",
    )

    @property
    def bridge_chunk_samples(self) -> int:
        return int(self.sample_rate * self.bridge_chunk_ms / 1000)

    @property
    def asr_tokens_path(self) -> Path:
        return self.asr_model_dir / "tokenizer" / "tokens.txt"
