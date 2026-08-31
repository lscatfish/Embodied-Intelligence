# SPDX-License-Identifier: Apache-2.0
"""pytest 全局夹具：测试基础设施的唯一共享层（按域的用例放各子目录）。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import pytest
from filelock import FileLock

from embodied_agent.config import AppConfig

# pydantic-settings 按字段名大写匹配环境变量，从 AppConfig 字段派生隔离清单，
# 新增配置字段自动纳入，不再维护手写清单
_DOTENV_ENV_VARS = tuple(field.upper() for field in AppConfig.model_fields)

# `-n auto` 的 worker 数硬上限：本机 16GB 内存扛不住满核并发出图/推理，
# xdist 的 -n 只认整数/auto/logical，pyproject 静态配置表达不了「auto 但封顶」，
# 用 firstresult hook 抢在 xdist 默认实现前返回封顶值
_XDIST_MAX_WORKERS = 16


@pytest.hookimpl(tryfirst=True)
def pytest_xdist_auto_num_workers(config: pytest.Config) -> int:
    import psutil

    use_logical = config.option.numprocesses == "logical"
    count = psutil.cpu_count(logical=use_logical) or psutil.cpu_count() or 1
    return min(count, _XDIST_MAX_WORKERS)


@pytest.fixture(autouse=True)
def _isolate_dotenv_env(monkeypatch):
    """清除与 AppConfig 字段同名的 OS 环境变量，保证测试只吃默认值/显式注入。

    pydantic-settings 的环境变量优先级高于 `_env_file=None`：OS 环境一旦泄漏
    Z_LOWER_M / SPEECH_INFERENCE_LOCATION 等现场值，隔离 .env 的测试照样成批
    失败（2026-08-10，登录会话残留环境变量打挂 placement/inference 14 例）。
    """
    for var in _DOTENV_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def pytest_collection_modifyitems(config, items):
    """render_gpu 串行组收集前排（issue #901）。

    原理：xdist loadgroup 模式下，同一 xdist_group 的条目整体派给首个取到该组的
    worker 串行执行——把 render_gpu 组（真 GPU 出图：WebGL headless Edge + OptiX，
    ~75s 单核长尾）排到最前即 t≈0 起跑，GPU 串行链与 CPU 大部队重叠，总耗时 =
    max(CPU, GPU) 而非两者相加。单进程（无 xdist）下只改变执行顺序，对结果无害。

    只允许稳定排序把 render_gpu 条目前置：其余条目保持原相对顺序，不重排任何东西。
    （组名漂移修正：#926 起 WebGL/OptiX 统一 xdist_group("render_gpu")，本排序
    曾长期匹配旧组名 webgl_gpu 而静默失效——marker 名 webgl_gpu 是另一概念，勿混）
    """

    def _in_render_gpu_group(item):
        marker = item.get_closest_marker("xdist_group")
        if marker is None:
            return False
        group = marker.args[0] if marker.args else marker.kwargs.get("group")
        return group == "render_gpu"

    items[:] = sorted(items, key=_in_render_gpu_group, reverse=True)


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


# LM Studio 跨 worker 互斥锁（issue #365）：xdist 并行把多个真实 LLM 用例同时打到
# 本地 2B 模型会触发 400 terminated，用文件锁让真实 LLM 用例彼此串行（与离线用例照常并行）。
# filelock 走 OS 级锁（Windows LockFileEx / POSIX fcntl），锁随进程句柄释放——
# worker 崩溃不留 stale 锁，无需手工清理；锁文件放 .pytest_cache/（已 gitignore）
_LM_STUDIO_LOCK_PATH = Path(__file__).parent.parent / ".pytest_cache" / "lm_studio_online.lock"


def _lm_studio_lock(lock_path: Path = _LM_STUDIO_LOCK_PATH) -> FileLock:
    """构造 LM Studio 互斥锁；lock_path 参数仅供单测替换到 tmp 目录。"""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    return FileLock(str(lock_path))


@pytest.fixture
def lm_studio_online():
    """LM Studio 不在线则跳过（执行期探测，不拖慢 collect）。

    用法：模块级 `pytestmark = [pytest.mark.usefixtures("lm_studio_online")]`。
    替代旧的模块级 `skipif(not _lm_studio_up())`（import 期真实 HTTP 探测）。

    在线时持有跨进程文件锁直至用例结束：真实 LLM 用例彼此串行，
    避免并发请求打挂本地 2B 模型（400 terminated）；离线路径零成本（不触锁）。
    """
    if not _lm_studio_up():
        pytest.skip("LM Studio 不在线")
    with _lm_studio_lock():
        yield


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


@pytest.fixture
def wait_until_sync() -> Callable[..., object]:
    """同步条件轮询（线程上下文版 wait_until，issue #903）。

    线程里没有事件循环，同步代码等状态就绪走 time.sleep 轮询：手搓 deadline 循环
    （time.monotonic + while + time.sleep）一律收敛到此 fixture，与 async 版
    wait_until（#363）同层同风格；predicate 为同步可调用，truthy 即返，超时抛
    TimeoutError。timeout 是兜底上限而非预期耗时。
    """

    def _wait_sync(predicate: Callable[[], bool], *, timeout: float = 2.0, interval: float = 0.01) -> None:
        deadline = time.monotonic() + timeout
        while True:
            if predicate():
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(f"wait_until_sync 超时：{timeout}s 内条件未满足")
            time.sleep(interval)

    return _wait_sync
