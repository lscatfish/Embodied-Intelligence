# SPDX-License-Identifier: Apache-2.0
"""Speech subsystem configuration."""

from __future__ import annotations

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class SpeechConfig(BaseSettings):
    """Environment-driven configuration for the speech bridge."""

    model_config = SettingsConfigDict(
        env_prefix="AUBO_SPEECH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Audio
    sample_rate: int = Field(default=16000, description="Capture sample rate")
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

    # Timeouts
    wakeup_timeout_s: float = Field(default=30.0)
    asr_start_timeout_s: float = Field(default=5.0)
    asr_max_record_seconds: float = Field(default=10.0)

    @property
    def bridge_chunk_samples(self) -> int:
        return int(self.sample_rate * self.bridge_chunk_ms / 1000)
