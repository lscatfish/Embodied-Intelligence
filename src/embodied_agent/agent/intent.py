# SPDX-License-Identifier: Apache-2.0
"""意图判断：大模型 → 模糊匹配 → unknown。"""

from __future__ import annotations

from embodied_agent.agent.protocols import AIProtocol
from embodied_agent.agent.registry import TASK_SPECS

# stop/reset 是非任务意图，保留在本模块；任务关键词已迁入任务注册表（issue #398）
_STOP_KEYWORDS = ("停止", "停下", "取消", "不做", "暂停", "终止", "别动", "算了")
_RESET_KEYWORDS = ("复位", "重置", "重新开始", "重新来", "再来一轮", "清空")

FUZZY_RULES: dict[str, tuple[str, ...]] = {
    # stop 优先匹配："停止装配"必须先命中停止，不能被"装配"截胡
    "stop": _STOP_KEYWORDS,
    # reset 必须排在任务关键词前："重新开始"含"开始"，会被任务关键词截胡
    "reset": _RESET_KEYWORDS,
    # 任务关键词来自注册表，顺序即 TASK_SPECS 顺序
    **{spec.name: spec.fuzzy_keywords for spec in TASK_SPECS},
}


def fuzzy_match(text: str) -> str:
    """关键词模糊匹配。返回注册表任务 name | stop | reset | unknown。"""
    for intent, keywords in FUZZY_RULES.items():
        for kw in keywords:
            if kw in text:
                return intent
    return "unknown"


async def judge_intent(text: str, ai_client: AIProtocol) -> str:
    """意图判断：大模型 → 模糊匹配兜底 → unknown。"""
    try:
        result = await ai_client.recognize_intent(text)
        if result.intent != "unknown":
            return result.intent
    except Exception:
        pass
    return fuzzy_match(text)
