"""读写 `deploy/linux/bridge_dist/.env`。

PC 作为 EAI_BOX 配置的唯一来源，前端通过 REST API 编辑后保存到本文件，
部署时由 `EaiBoxDeployer` 传到盒子。
"""

from __future__ import annotations

from pathlib import Path

# bridge_dist 在 PC 上的位置：与 eai_deploy.py 保持一致
LOCAL_DIST = Path(__file__).resolve().parents[3] / "deploy" / "linux" / "bridge_dist"
ENV_PATH = LOCAL_DIST / ".env"

# 前端可编辑的变量白名单（与 bridge_dist/.env 对应）
EDITABLE_KEYS = {
    "AUBO_SPEECH_BRIDGE_TARGET_HOST",
    "AUBO_SPEECH_PC_HTTP_PORT",
    "AUBO_SPEECH_LOG_INGEST_PORT",
    "AUBO_SPEECH_SAMPLE_RATE",
    "AUBO_SPEECH_CHANNELS",
    "AUBO_SPEECH_SAMPLE_WIDTH",
    "AUBO_SPEECH_BRIDGE_CHUNK_MS",
}

# 必须是整数的 key
INT_KEYS = {
    "AUBO_SPEECH_PC_HTTP_PORT",
    "AUBO_SPEECH_LOG_INGEST_PORT",
    "AUBO_SPEECH_SAMPLE_RATE",
    "AUBO_SPEECH_CHANNELS",
    "AUBO_SPEECH_SAMPLE_WIDTH",
    "AUBO_SPEECH_BRIDGE_CHUNK_MS",
}


def _ensure_env_exists() -> None:
    """如果 .env 不存在，从默认值创建一个空模板。"""
    if ENV_PATH.exists():
        return
    ENV_PATH.write_text(
        "# EAI_BOX bridge environment variables\n"
        "# This file is edited on the PC and deployed to the EAI_BOX.\n\n"
        "AUBO_SPEECH_BRIDGE_TARGET_HOST=192.168.0.100\n"
        "AUBO_SPEECH_PC_HTTP_PORT=8765\n"
        "AUBO_SPEECH_LOG_INGEST_PORT=8081\n"
        "AUBO_SPEECH_SAMPLE_RATE=16000\n"
        "AUBO_SPEECH_CHANNELS=1\n"
        "AUBO_SPEECH_SAMPLE_WIDTH=2\n"
        "AUBO_SPEECH_BRIDGE_CHUNK_MS=100\n",
        encoding="utf-8",
    )


def read_bridge_env() -> dict[str, str]:
    """读取 bridge_dist/.env，返回 {key: value}（只包含有等号的行，忽略注释）。"""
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


def validate_bridge_env(data: dict[str, str]) -> dict[str, str]:
    """校验并转换前端提交的 .env 数据。"""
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


def update_bridge_env(updates: dict[str, str]) -> None:
    """更新 bridge_dist/.env。

    - 保留注释和未知 key；
    - 对已知 key 替换值；
    - 不存在的 key 追加到文件末尾。
    """
    validated = validate_bridge_env(updates)
    _ensure_env_exists()
    text = ENV_PATH.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)

    # 先尝试替换已有 key
    seen: set[str] = set()
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key = stripped.split("=", 1)[0].strip()
        if key in validated:
            # 保留原行尾换行，替换值部分
            prefix = line[: line.index("=") + 1]
            lines[i] = f"{prefix}{validated[key]}\n"
            seen.add(key)

    # 追加未存在的 key
    append_lines = [f"{k}={v}\n" for k, v in validated.items() if k not in seen]
    if append_lines:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        if lines and lines[-1].strip():
            append_lines.insert(0, "\n")
        lines.extend(append_lines)

    ENV_PATH.write_text("".join(lines), encoding="utf-8")
