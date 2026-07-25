"""意图判断：大模型 → 模糊匹配 → unknown。"""

from __future__ import annotations

from embodied_agent.ai.client import AIClient

FUZZY_RULES: dict[str, list[str]] = {
    # stop 优先匹配："停止装配"必须先命中停止，不能被"装配"截胡
    "stop": ["停止", "停下", "取消", "不做", "暂停", "终止", "别动", "算了"],
    # reset 必须排在 task1/task2 前："重新开始"含"开始"，会被 task2 截胡
    "reset": ["复位", "重置", "重新开始", "重新来", "再来一轮", "清空"],
    "task1": ["场景", "识别", "任务一", "任务1", "拍照", "看看", "观察", "描述"],
    "task2": ["装配", "组装", "任务二", "任务2", "放置", "抓取", "方块", "开始"],
}


def fuzzy_match(text: str) -> str:
    """关键词模糊匹配。返回 task1|task2|stop|reset|unknown。"""
    for intent, keywords in FUZZY_RULES.items():
        for kw in keywords:
            if kw in text:
                return intent
    return "unknown"


async def judge_intent(text: str, ai_client: AIClient) -> str:
    """意图判断：大模型 → 模糊匹配兜底 → unknown。"""
    try:
        result = await ai_client.recognize_intent(text)
        if result.intent != "unknown":
            return result.intent
    except Exception:
        pass
    return fuzzy_match(text)
