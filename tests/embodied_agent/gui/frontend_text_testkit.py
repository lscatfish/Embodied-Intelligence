# SPDX-License-Identifier: Apache-2.0
"""前端契约测试的源码文本匹配助手（单一实现，issue #1841）。

`*_frontend_contract.py` 以源码子串锁前后端契约（路径/字段/事件名与关键表达式）；
前端源码经 prettier 重排（缩进/换行/行宽折行）属零行为变化，逐字符匹配会对等价
重排误红。本助手把源码与锚点均归一化空白（连续空白折叠为单空格）后再做子串
匹配——对换行/缩进/折行零敏感，锚点 token 序列仍逐字敏感。新增前端契约断言
涉及跨行/缩进敏感的源码文本时一律经此匹配，不直接 `in` 原文。
"""

from __future__ import annotations


def normalized(text: str) -> str:
    """归一化空白：所有连续空白（含换行/缩进/制表）折叠为单个空格。"""
    return " ".join(text.split())


def contains_normalized(source: str, needle: str) -> bool:
    """归一化空白后的子串包含判断（锚点按单空格分隔 token 书写）。"""
    return normalized(needle) in normalized(source)
