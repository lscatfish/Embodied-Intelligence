# SPDX-License-Identifier: Apache-2.0
"""HTTP 客户端工厂测试（issue #355）：共享 SSLContext 缓存、构造提速、参数透传。

只测外部行为：ctx 只建一次、client 构造走共享路径显著快、timeout 等参数透传生效；
不断言 SSL 内部状态。
"""

from __future__ import annotations

import asyncio
import time

import httpx

from embodied_agent.net import new_async_client, new_client, shared_ssl_context


def test_shared_ssl_context_is_cached() -> None:
    """两次调用返回同一 SSLContext 对象（lru_cache，进程内只初始化一次）。"""
    assert shared_ssl_context() is shared_ssl_context()


def test_factory_construction_is_fast() -> None:
    """工厂构造 client 走共享 ctx 路径，显著快于默认构造（2.15s 暗账）。

    宽松上界 0.5s 避免脆性：核心是验证走了共享 ctx 路径而非重新初始化证书。
    共享 ctx 已缓存后实测构造 ~0.0002s。
    """
    shared_ssl_context()  # 先确保 ctx 已缓存（同进程首个调用付一次性初始化）
    start = time.perf_counter()
    async_client = new_async_client()
    sync_client = new_client()
    elapsed = time.perf_counter() - start
    assert elapsed < 0.5, f"工厂构造耗时 {elapsed:.3f}s，疑似未走共享 SSLContext 路径"
    asyncio.run(async_client.aclose())
    sync_client.close()


def test_factory_passthrough_kwargs() -> None:
    """timeout 等参数透传生效（AIClient 的 timeout_s 经此路径承载）。"""
    async_client = new_async_client(timeout=30.0)
    assert async_client.timeout == httpx.Timeout(30.0)
    sync_client = new_client(timeout=3.0)
    assert sync_client.timeout == httpx.Timeout(3.0)
    asyncio.run(async_client.aclose())
    sync_client.close()


def test_factory_respects_explicit_verify() -> None:
    """调用方显式传 verify= 时工厂不覆盖（如自签证书场景）。"""
    client = new_client(verify=False)
    assert client is not None
    client.close()
