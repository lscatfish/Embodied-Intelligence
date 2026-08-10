"""pytest 全局夹具：测试基础设施的唯一共享层（按域的用例放各子目录）。"""

from __future__ import annotations

import pytest

from embodied_agent.config import AppConfig

# pydantic-settings 按字段名大写匹配环境变量，从 AppConfig 字段派生隔离清单，
# 新增配置字段自动纳入，不再维护手写清单
_DOTENV_ENV_VARS = tuple(field.upper() for field in AppConfig.model_fields)


@pytest.fixture(autouse=True)
def _isolate_dotenv_env(monkeypatch):
    """清除与 AppConfig 字段同名的 OS 环境变量，保证测试只吃默认值/显式注入。

    pydantic-settings 的环境变量优先级高于 `_env_file=None`：OS 环境一旦泄漏
    Z_LOWER_M / SPEECH_INFERENCE_LOCATION 等现场值，隔离 .env 的测试照样成批
    失败（2026-08-10，登录会话残留环境变量打挂 placement/inference 14 例）。
    """
    for var in _DOTENV_ENV_VARS:
        monkeypatch.delenv(var, raising=False)
