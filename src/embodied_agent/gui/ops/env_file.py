# SPDX-License-Identifier: Apache-2.0
"""读写 `deploy/linux/bridge_dist/.env`。

PC 作为 EAI_BOX 配置的唯一来源，前端通过 REST API 编辑后保存到本文件，
部署时由 `EaiBoxDeployer` 传到盒子。

白名单式 `.env` 读写唯一实现是本模块的 `EnvFileStore`（issue #934）：
bridge_dist（本模块 `BRIDGE_ENV`）与 speech_dist（`gui/ops/speech/box_env.py`
的 `SPEECH_BOX_ENV`）两处编辑共用同一实现，仅实例参数（路径/键集/模板）不同，
禁止再复制第三份；根 `.env` 唤醒引擎（`gui/ops/speech/env.py`）带回落/枚举
语义，非同构，不在收敛范围。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from embodied_agent.env_edit import update_env

# bridge_dist 在 PC 上的位置：与 eai_deploy.py 保持一致
LOCAL_DIST = Path(__file__).resolve().parents[4] / "deploy" / "linux" / "bridge_dist"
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

# .env 缺失时的补建模板（默认值与部署预期一致）
_TEMPLATE = (
    "# EAI_BOX bridge environment variables\n"
    "# This file is edited on the PC and deployed to the EAI_BOX.\n"
    "\n"
    "AUBO_SPEECH_BRIDGE_TARGET_HOST=192.168.0.100\n"
    "AUBO_SPEECH_PC_HTTP_PORT=9765\n"
    "AUBO_SPEECH_LOG_INGEST_PORT=8081\n"
    "AUBO_SPEECH_SAMPLE_RATE=16000\n"
    "AUBO_SPEECH_CHANNELS=1\n"
    "AUBO_SPEECH_SAMPLE_WIDTH=2\n"
    "AUBO_SPEECH_BRIDGE_CHUNK_MS=100\n"
)


@dataclass(frozen=True)
class EnvFileStore:
    """白名单式 .env 读写服务：read 解析 / validate 校验 / update 保留式编辑。

    字段即各现场的差异化策略（路径/白名单/整数键集/补建模板），行为全同：
    read/update 前按需补建缺失文件；update = validate → 补建 → 原子写
    （保留式编辑与原子落盘委托 `env_edit.update_env` 单点，issue #373）。
    """

    env_path: Path
    editable_keys: frozenset[str]
    int_keys: frozenset[str] = frozenset()
    # 缺失时补建模板；空串 = 不补建（缺失文件由后续读/写下自然处理）
    template: str = ""

    def read(self) -> dict[str, str]:
        """读取 .env，返回 {key: value}（只包含有等号的行，忽略注释与空行）。"""
        self._ensure()
        result: dict[str, str] = {}
        for line in self.env_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            result[key.strip()] = value.strip()
        return result

    def validate(self, data: dict[str, str]) -> dict[str, str]:
        """校验并转换前端提交的数据：白名单外的 key 静默丢弃，值转 str 去空白后
        必须非空，int_keys 中的 key 必须可解析为整数。"""
        validated: dict[str, str] = {}
        for key, value in data.items():
            if key not in self.editable_keys:
                continue
            value = str(value).strip()
            if not value:
                raise ValueError(f"{key} 不能为空")
            if key in self.int_keys:
                try:
                    int(value)
                except ValueError as exc:
                    raise ValueError(f"{key} 必须是整数") from exc
            validated[key] = value
        return validated

    def update(self, updates: dict[str, str]) -> None:
        """更新 .env。

        - 保留注释和未知 key；
        - 对已知 key 替换值（大小写不敏感匹配，保留原行写法）；
        - 不存在的 key 追加到文件末尾（前插空行分隔）。
        """
        validated = self.validate(updates)
        self._ensure()
        update_env(self.env_path, validated)

    def _ensure(self) -> None:
        """如果 .env 不存在且有补建模板，从模板创建（父目录按需创建）。"""
        if self.env_path.exists() or not self.template:
            return
        self.env_path.parent.mkdir(parents=True, exist_ok=True)
        self.env_path.write_text(self.template, encoding="utf-8")


# bridge_dist/.env 的唯一实例：常量保持模板与白名单的单一事实来源
BRIDGE_ENV = EnvFileStore(ENV_PATH, frozenset(EDITABLE_KEYS), frozenset(INT_KEYS), template=_TEMPLATE)
