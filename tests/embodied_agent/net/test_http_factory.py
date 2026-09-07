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


def test_factory_accepts_explicit_verify_false() -> None:
    """显式 verify=False 构造不抛（自签证书/禁验证场景的透传入口可用）。

    局限说明：httpx 0.28 只在真实 TLS 握手时消费 verify（公开面无构造期
    判别点，非法值也延迟到连接期才炸），故本用例锁不了「工厂不覆盖显式
    verify=」的 setdefault 语义——该语义由生产 http.py 单行 setdefault
    承担，无独立测试锁。
    """
    client = new_client(verify=False)
    client.close()
