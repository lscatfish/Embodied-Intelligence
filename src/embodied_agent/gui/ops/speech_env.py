"""读写根目录 `.env` 的语音服务唤醒引擎配置（AUBO_SPEECH_WAKEUP_ENGINE）。

前端「本地语音服务」面板通过 REST API 切换唤醒引擎（azure / kws）。
该值仅在语音服务进程启动时读取一次，保存后需重启 `speech pc` 生效。
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
ENV_PATH = REPO_ROOT / ".env"

WAKEUP_ENGINE_KEY = "AUBO_SPEECH_WAKEUP_ENGINE"
ALLOWED_ENGINES = ("azure", "kws")
DEFAULT_ENGINE = "azure"


def read_wakeup_engine() -> str:
    """读取当前配置的唤醒引擎；`.env` 缺失或无该键时返回默认值。"""
    if not ENV_PATH.exists():
        return DEFAULT_ENGINE
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == WAKEUP_ENGINE_KEY:
            value = value.strip()
            return value if value in ALLOWED_ENGINES else DEFAULT_ENGINE
    return DEFAULT_ENGINE


def engine_readiness() -> dict[str, bool]:
    """检查两种引擎的模型文件就绪状态（口径与语音服务 /health 一致）。"""
    from embodied_agent.speech.config import SpeechConfig

    config = SpeechConfig()
    return {
        "azure": Path(config.keyword_model_path).exists(),
        "kws": (
            Path(config.kws_model_dir / "encoder-epoch-12-avg-2-chunk-16-left-64.onnx").exists()
            and Path(config.kws_model_dir / "decoder-epoch-12-avg-2-chunk-16-left-64.onnx").exists()
            and Path(config.kws_model_dir / "joiner-epoch-12-avg-2-chunk-16-left-64.onnx").exists()
            and Path(config.kws_model_dir / "tokens.txt").exists()
            and Path(config.kws_keywords_file).exists()
        ),
    }


def update_wakeup_engine(engine: str) -> None:
    """写入唤醒引擎到根 `.env`。

    - 非法值抛 ValueError；
    - 保留注释和其他 key 原样；
    - 键不存在时追加到文件末尾。
    """
    engine = str(engine).strip()
    if engine not in ALLOWED_ENGINES:
        raise ValueError(f"{WAKEUP_ENGINE_KEY} 必须是 {' / '.join(ALLOWED_ENGINES)} 之一")

    text = ENV_PATH.read_text(encoding="utf-8") if ENV_PATH.exists() else ""
    lines = text.splitlines(keepends=True)

    replaced = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        if stripped.split("=", 1)[0].strip() == WAKEUP_ENGINE_KEY:
            prefix = line[: line.index("=") + 1]
            lines[i] = f"{prefix}{engine}\n"
            replaced = True

    if not replaced:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"{WAKEUP_ENGINE_KEY}={engine}\n")

    ENV_PATH.write_text("".join(lines), encoding="utf-8")
