"""EAI_BOX audio bridge: forwards mic audio to PC and plays PC audio."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import numpy as np
from loguru import logger

from embodied_agent.speech.audio_io import AudioIO
from embodied_agent.speech.config import SpeechConfig
from embodied_agent.speech.protocol import BridgeHello, PlaybackControl

try:
    from websockets.asyncio.client import connect
except Exception:  # pragma: no cover - compatibility fallback
    from websockets.legacy.client import connect  # type: ignore[assignment]


class EaiAudioBridge:
    """Minimal audio gateway that runs on the EAI_BOX."""

    def __init__(self, config: SpeechConfig) -> None:
        self.config = config
        self.audio = AudioIO(
            sample_rate=config.sample_rate,
            blocksize=config.bridge_chunk_samples,
            channels=config.channels,
            dtype="int16",
        )
        self._playing = False

    async def _capture_stream(self) -> AsyncIterator[bytes]:
        async for chunk in self.audio.capture_iter():
            yield chunk.astype(np.int16).tobytes()

    async def run(self) -> None:
        uri = f"ws://{self.config.pc_host}:{self.config.pc_port}/v1/audio"
        logger.info(f"EAI_BOX bridge connecting to {uri}")
        self.audio.start()
        try:
            async with connect(uri) as ws:
                await ws.send(BridgeHello().model_dump_json())
                logger.info("Sent hello to PC speech service")
                send_task = asyncio.create_task(self._send_mic(ws))
                recv_task = asyncio.create_task(self._recv_control(ws))
                await asyncio.gather(send_task, recv_task)
        finally:
            self.audio.stop()

    async def _send_mic(self, ws) -> None:
        async for pcm_bytes in self._capture_stream():
            await ws.send(pcm_bytes)

    async def _recv_control(self, ws) -> None:
        async for message in ws:
            if isinstance(message, bytes):
                if self._playing:
                    pcm = np.frombuffer(message, dtype=np.int16)
                    await self.audio.play(pcm)
                continue
            try:
                ctrl = PlaybackControl.model_validate_json(message)
            except Exception:
                logger.warning(f"Unknown control message: {message!r}")
                continue
            if ctrl.type == "playback_start":
                self._playing = True
                self.audio.clear_playback()
                logger.info("Playback started")
            elif ctrl.type == "playback_end":
                self._playing = False
                logger.info("Playback ended")
            elif ctrl.type == "cancel_playback":
                self._playing = False
                self.audio.clear_playback()
                logger.info("Playback cancelled")
            elif ctrl.type == "ping":
                await ws.send(PlaybackControl(type="pong").model_dump_json())


def run_eai_bridge() -> None:
    config = SpeechConfig()
    bridge = EaiAudioBridge(config)
    try:
        asyncio.run(bridge.run())
    except KeyboardInterrupt:
        logger.info("EAI_BOX bridge stopped")


if __name__ == "__main__":
    run_eai_bridge()
