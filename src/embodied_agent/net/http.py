# SPDX-License-Identifier: Apache-2.0
"""HTTP 客户端工厂：进程内共享一份 SSLContext，消除每次构造的证书初始化暗账。

根因（issue #354/#355 实测）：httpx 默认 verify=True 时内部走
`ssl.create_default_context()` 并枚举 Windows 系统证书存储 + 解析 certifi
CA bundle，本机实测 2.15s/次；传入现成的 SSLContext 后构造仅 0.0002s。
该成本藏在 speech/ai/health/gui 各处 client 的构造函数里，测试 setup 与
生产启动路径逐处各付一遍。

等价性依据：httpx 默认 verify=True 走 `httpx._config.create_ssl_context`，
即 `ssl.create_default_context(cafile=certifi.where())`（certifi CA bundle，
验证开启）。此处用同一调用形态构造，CA 来源与验证行为与 httpx 默认完全一致；
只共享这份构建结果，client 仍各自构造、各自持有——不引入跨事件循环的 client
单例（已否决，见 #354 决议记录），close/生命周期语义不变。
"""

from __future__ import annotations

import ssl
from functools import lru_cache

import certifi
import httpx

__all__ = ["new_async_client", "new_client", "shared_ssl_context"]


@lru_cache(maxsize=1)
def shared_ssl_context() -> ssl.SSLContext:
    """进程内共享的默认验证 SSLContext（每 xdist worker 只初始化一次）。

    与 httpx 默认 verify=True 等价：certifi CA bundle + 证书验证开启。
    显式传 cafile 跳过 Windows 系统证书存储枚举，这正是 2.15s 暗账的大头。
    """
    return ssl.create_default_context(cafile=certifi.where())


def new_async_client(**kwargs) -> httpx.AsyncClient:
    """构造注入共享 SSLContext 的 httpx.AsyncClient，其余参数透传。

    调用方显式传 verify= 时尊重调用方（工厂不覆盖）。
    """
    kwargs.setdefault("verify", shared_ssl_context())
    return httpx.AsyncClient(**kwargs)


def new_client(**kwargs) -> httpx.Client:
    """同步版：构造注入共享 SSLContext 的 httpx.Client，其余参数透传。"""
    kwargs.setdefault("verify", shared_ssl_context())
    return httpx.Client(**kwargs)
