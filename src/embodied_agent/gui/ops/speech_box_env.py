"""读写 `deploy/linux/speech_dist/.env`（盒子端推理服务配置）。

与 gui/ops/env_file.py（bridge_dist）同构：PC 作为盒子配置的唯一来源，
前端通过 REST API 编辑后保存到本文件，部署时由 SpeechBoxDeployer 传到盒子。
"""

from __future__ import annotations

from pathlib import Path

# speech_dist 在 PC 上的位置
LOCAL_SPEECH_DIST = Path(__file__).resolve().parents[4] / "deploy" / "linux" / "speech_dist"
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


def _ensure_env_exists() -> None:
    """如果 .env 不存在，从默认值创建一个最小模板。"""
    if ENV_PATH.exists():
        return
    ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    ENV_PATH.write_text(
        "# EAI_BOX box-side speech service environment variables\n"
        "# This file is edited on the PC and deployed to the EAI_BOX.\n\n"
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
        "AUBO_SPEECH_KWS_PRECISION=fp32\n",
        encoding="utf-8",
    )


def read_speech_box_env() -> dict[str, str]:
    """读取 speech_dist/.env，返回 {key: value}（只包含有等号的行，忽略注释）。"""
    _ensure_env_exists()
    result: dict[str, str] = {}
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        result[key.strip()] = value.strip()
    return result


def validate_speech_box_env(data: dict[str, str]) -> dict[str, str]:
    """校验并转换前端提交的 .env 数据（只接受白名单 key）。"""
    validated: dict[str, str] = {}
    for key, value in data.items():
        if key not in EDITABLE_KEYS:
            continue
        value = str(value).strip()
        if not value:
            raise ValueError(f"{key} 不能为空")
        if key in INT_KEYS:
            try:
                int(value)
            except ValueError as exc:
                raise ValueError(f"{key} 必须是整数") from exc
        validated[key] = value
    return validated


def update_speech_box_env(updates: dict[str, str]) -> None:
    """更新 speech_dist/.env：保留注释和未知 key，已知 key 替换，缺失 key 追加。"""
    validated = validate_speech_box_env(updates)
    _ensure_env_exists()
    text = ENV_PATH.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)

    seen: set[str] = set()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in validated:
            prefix = line[: line.index("=") + 1]
            lines[i] = f"{prefix}{validated[key]}\n"
            seen.add(key)

    append_lines = [f"{k}={v}\n" for k, v in validated.items() if k not in seen]
    if append_lines:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        if lines and lines[-1].strip():
            append_lines.insert(0, "\n")
        lines.extend(append_lines)

    ENV_PATH.write_text("".join(lines), encoding="utf-8")
