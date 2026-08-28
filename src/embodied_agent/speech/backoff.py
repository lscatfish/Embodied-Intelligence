# SPDX-License-Identifier: Apache-2.0
"""异步重连的指数退避助手（issue #376/#420）。

语音侧两处 WS 重连循环（SpeechClient 控制通道、EAI_BOX 日志推送 sink）共用一个
退避节拍器：失败翻倍、成功复位。部署包（deploy/linux/speech_dist/log_push.py）
是铺平拷贝，无法 import 本模块，其退避参数必须与本类默认值保持一致。

传输无关：不管连接如何建立/检测断线，只管「这次失败后等多久」。
"""

from __future__ import annotations

import asyncio


class Backoff:
    """指数退避节拍器：失败后 wait() 等待 current 秒并翻倍，成功后 reset() 复位。"""

    def __init__(self, *, initial: float = 1.0, cap: float = 10.0) -> None:
        self._initial = initial
        self._cap = cap
        self._current = initial

    @property
    def current(self) -> float:
        return self._current

    def reset(self) -> None:
        """连接成功后复位到起始值。"""
        self._current = self._initial

    def bump(self) -> None:
        """翻倍（封顶 cap），不等待——调用方自行按 current 等待（可被打断的等待场景）。"""
        self._current = min(self._current * 2, self._cap)

    async def wait(self) -> None:
        """按当前退避等待并翻倍（封顶 cap）。需要可被打断的等待时用 current + bump()。"""
        await asyncio.sleep(self._current)
        self._current = min(self._current * 2, self._cap)
