"""循环看门狗测试：心跳正常记日志；循环冻结时 faulthandler C 定时器 dump 全线程栈。"""

from __future__ import annotations

import asyncio
import time

import pytest
from loguru import logger

from embodied_agent.speech.pc_service import _loop_watchdog


@pytest.mark.asyncio
async def test_heartbeat_logs_when_healthy(tmp_path):
    messages: list[str] = []
    sink_id = logger.add(lambda m: messages.append(str(m)), level="DEBUG")
    task = asyncio.create_task(_loop_watchdog(tmp_path, interval_s=0.05, dump_threshold_s=10.0))
    try:
        await asyncio.sleep(0.2)
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        logger.remove(sink_id)
    assert any("pc hb alive" in m for m in messages)
    # 无冻结：不产生栈转储内容
    dumps = list(tmp_path.glob("loop_dump_*.txt"))
    assert len(dumps) == 1 and dumps[0].read_text(encoding="utf-8") == ""


@pytest.mark.asyncio
async def test_freeze_triggers_stack_dump(tmp_path):
    """time.sleep 模拟 GIL 冻结：C 定时器在冻结中 dump 栈，恢复后记 error 日志。"""
    messages: list[str] = []
    sink_id = logger.add(lambda m: messages.append(str(m)), level="INFO")
    task = asyncio.create_task(_loop_watchdog(tmp_path, interval_s=0.05, dump_threshold_s=0.15))
    try:
        await asyncio.sleep(0.1)  # 先让看门狗起跑并完成布防
        time.sleep(0.5)  # 冻结事件循环 0.5s（> dump_threshold 0.15s）
        await asyncio.sleep(0.2)  # 让看门狗跑下一轮（记 error + 重新布防）
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        logger.remove(sink_id)
    dumps = list(tmp_path.glob("loop_dump_*.txt"))
    assert len(dumps) == 1
    content = dumps[0].read_text(encoding="utf-8")
    assert "Thread" in content  # faulthandler 在冻结中 dump 了全线程栈
    assert "test_freeze_triggers_stack_dump" in content  # 栈里能看到本测试函数
    assert any("event loop frozen" in m for m in messages)
