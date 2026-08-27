# SPDX-License-Identifier: Apache-2.0
"""读写 `deploy/linux/speech_dist/.env`（盒子端推理服务配置）。

与 gui/ops/env_file.py（bridge_dist）同构：PC 作为盒子配置的唯一来源，
前端通过 REST API 编辑后保存到本文件，部署时由 SpeechBoxDeployer 传到盒子。

读写实现收敛为 `env_file.EnvFileStore` 唯一实例（issue #934）：本模块只保留
路径/白名单/模板常量（单一事实来源）与 `SPEECH_BOX_ENV` 实例装配。
"""

from __future__ import annotations

from pathlib import Path

from embodied_agent.gui.ops.env_file import EnvFileStore

# speech_dist 在 PC 上的位置（box_deploy.py 传输代码消费）
LOCAL_SPEECH_DIST = Path(__file__).resolve().parents[5] / "deploy" / "linux" / "speech_dist"
ENV_PATH = LOCAL_SPEECH_DIST / ".env"

# 前端可编辑的变量白名单
EDITABLE_KEYS = {
    "AUBO_SPEECH_PC_HOST",
    "AUBO_SPEECH_PC_HTTP_PORT",
    "AUBO_SPEECH_BRIDGE_TARGET_HOST",
    "AUBO_SPEECH_LOG_INGEST_PORT",
    "AUBO_SPEECH_SAMPLE_RATE",
    "AUBO_SPEECH_CHANNELS",
    "AUBO_SPEECH_SAMPLE_WIDTH",
    "AUBO_SPEECH_BRIDGE_CHUNK_MS",
    "AUBO_SPEECH_WAKEUP_ENGINE",
    "AUBO_SPEECH_ASR_PROVIDER",
    "AUBO_SPEECH_ASR_NUM_THREADS",
    "AUBO_SPEECH_ASR_IDLE_UNLOAD_S",
    "AUBO_SPEECH_KEYWORD_MODEL_PATH",
    "AUBO_SPEECH_VAD_MODEL_PATH",
    "AUBO_SPEECH_ASR_MODEL_DIR",
    "AUBO_SPEECH_TTS_MODEL_PATH",
    "AUBO_SPEECH_KWS_MODEL_DIR",
    "AUBO_SPEECH_KWS_KEYWORDS_FILE",
    "AUBO_SPEECH_KWS_THRESHOLD",
    "AUBO_SPEECH_KWS_NUM_THREADS",
    "AUBO_SPEECH_KWS_PRECISION",
    "AUBO_SPEECH_WAKEUP_REPLY_PATH",
}

INT_KEYS = {
    "AUBO_SPEECH_PC_HTTP_PORT",
    "AUBO_SPEECH_LOG_INGEST_PORT",
    "AUBO_SPEECH_SAMPLE_RATE",
    "AUBO_SPEECH_CHANNELS",
    "AUBO_SPEECH_SAMPLE_WIDTH",
    "AUBO_SPEECH_BRIDGE_CHUNK_MS",
    "AUBO_SPEECH_ASR_NUM_THREADS",
    "AUBO_SPEECH_ASR_IDLE_UNLOAD_S",
}

# .env 缺失时的补建模板（最小默认值）
_TEMPLATE = (
    "# EAI_BOX box-side speech service environment variables\n"
    "# This file is edited on the PC and deployed to the EAI_BOX.\n"
    "\n"
    "AUBO_SPEECH_PC_HOST=0.0.0.0\n"
    "AUBO_SPEECH_PC_HTTP_PORT=8765\n"
    "AUBO_SPEECH_BRIDGE_TARGET_HOST=192.168.0.100\n"
    "AUBO_SPEECH_LOG_INGEST_PORT=8081\n"
    "AUBO_SPEECH_SAMPLE_RATE=16000\n"
    "AUBO_SPEECH_CHANNELS=1\n"
    "AUBO_SPEECH_SAMPLE_WIDTH=2\n"
    "AUBO_SPEECH_BRIDGE_CHUNK_MS=100\n"
    "AUBO_SPEECH_WAKEUP_ENGINE=azure\n"
    "AUBO_SPEECH_ASR_PROVIDER=cpu\n"
    "AUBO_SPEECH_ASR_NUM_THREADS=4\n"
    "AUBO_SPEECH_ASR_IDLE_UNLOAD_S=0\n"
    "AUBO_SPEECH_KWS_THRESHOLD=0.4\n"
    "AUBO_SPEECH_KWS_NUM_THREADS=2\n"
    "AUBO_SPEECH_KWS_PRECISION=fp32\n"
)

# speech_dist/.env 的唯一实例
SPEECH_BOX_ENV = EnvFileStore(ENV_PATH, frozenset(EDITABLE_KEYS), frozenset(INT_KEYS), template=_TEMPLATE)
