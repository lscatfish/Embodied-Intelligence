"""pytest 全局夹具：测试基础设施的唯一共享层（按域的用例放各子目录）。"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import lru_cache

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


@lru_cache(maxsize=1)
def _lm_studio_up() -> bool:
    """LM Studio 在线探测：超时 0.3s，lru_cache 保证每 worker 只真实探测一次。

    ADR 0016：外部服务探测一律惰性化（执行期）+ 亚秒级超时——
    曾在各测试模块 import 期探测（3s 超时），离线时白吃 ~12s collect 时间。
    """
    from openai import OpenAI

    from embodied_agent.net.http import new_client

    cfg = AppConfig()
    try:
        # http_client 走共享 SSLContext 工厂（issue #355）：SDK 注入 client 后
        # timeout 由 client 承载，0.3s 探测超时的对外效果不变
        client = OpenAI(
            base_url=cfg.ai_base_url,
            api_key=cfg.ai_api_key,
            http_client=new_client(timeout=0.3),
        )
        return len(client.models.list().data) > 0
    except Exception:
        return False


@pytest.fixture
def lm_studio_online():
    """LM Studio 不在线则跳过（执行期探测，不拖慢 collect）。

    用法：模块级 `pytestmark = [pytest.mark.usefixtures("lm_studio_online")]`。
    替代旧的模块级 `skipif(not _lm_studio_up())`（import 期真实 HTTP 探测）。
    """
    if not _lm_studio_up():
        pytest.skip("LM Studio 不在线")


@pytest.fixture
def wait_until() -> Callable[..., object]:
    """异步条件同步点（issue #363）：轮询 predicate 直到为真立即返回，超时抛 TimeoutError。

    替代「睡够再等」：等的是什么（服务就绪 / 任务开跑 / 日志已推）必须落成显式条件，
    条件达成即返回，不再为固定 sleep 白等，也不再因「睡得不够」偶红。

    选 fixture 而非模块函数：tests/ 根无 __init__.py，跨目录（gui/net/agent）共享
    只有 conftest 一条通路，fixture 注入免 import 接线，与 lm_studio_online 同层同风格。

    predicate 为同步可调用，返回 truthy 即停；timeout 是兜底上限而非预期耗时。
    """

    async def _wait(predicate: Callable[[], bool], *, timeout: float = 2.0, interval: float = 0.01) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            if predicate():
                return
            if loop.time() >= deadline:
                raise TimeoutError(f"wait_until 超时：{timeout}s 内条件未满足")
            await asyncio.sleep(interval)

    return _wait
