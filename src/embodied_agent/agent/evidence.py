# SPDX-License-Identifier: Apache-2.0
"""证据保存：任务书要求"大模型解析过程需要以文本形式保存，要有时间戳"。

保存内容（data/evidence/）：
- 任务卡原图（taskcard{1,2}_{ts}.jpeg）
- 大模型原始响应（ai_raw_{tag}_{ts}.txt，含模型名/时间戳）
- 装配指令 JSON（assembly_{ts}.json）
- 任务报告（report_{tag}_{ts}.json，任务状态/耗时/步骤结果）

I/O 全部经 asyncio.to_thread 封装（禁止在事件循环中阻塞 I/O），错误原样报告。
"""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime
from pathlib import Path


def _jsonable(value: object) -> object:
    """证据载荷的 JSON 可序列化兜底：dict/list/标量原样，其余转可读文本。"""
    if isinstance(value, (dict, list, str, int, float, bool)) or value is None:
        return value
    return repr(value)


class EvidenceStore:
    """证据文件存储。每次写入立即落盘。"""

    def __init__(self, root: str = "./data/evidence"):
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _ts() -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]

    async def save_card_image(self, tag: str, image_path: str) -> str:
        """复制任务卡原图到证据目录。tag: taskcard1 / taskcard2。"""
        src = Path(image_path)
        dst = self._root / f"{tag}_{self._ts()}.jpeg"

        def _copy() -> str:
            # exists 与 copy2 都是阻塞 I/O，一并放工作线程（评审修复 S-03）
            if not src.exists():
                raise FileNotFoundError(f"任务卡图片不存在: {image_path}")
            shutil.copy2(src, dst)
            return str(dst)

        return await asyncio.to_thread(_copy)

    async def save_ai_raw(self, tag: str, model: str, raw: str) -> str:
        """保存大模型原始响应（带时间戳与模型名）。tag: scene / assembly / intent。"""
        dst = self._root / f"ai_raw_{tag}_{self._ts()}.txt"
        content = f"time: {datetime.now().isoformat(timespec='milliseconds')}\nmodel: {model}\ntag: {tag}\n---\n{raw}\n"
        await asyncio.to_thread(dst.write_text, content, encoding="utf-8")
        return str(dst)

    async def save_assembly(self, result, model: str) -> str:
        """保存解析后的装配指令 JSON（含类型/未决步骤/序号，issue #1809）。

        成功、失败与整卡拒绝一律落盘：``unresolved_steps``/``issues`` 留痕供证据回溯。
        """
        dst = self._root / f"assembly_{self._ts()}.json"
        payload = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "model": model,
            "card_total": result.card_total,
            "executable_total": result.executable_total,
            "unresolved_total": result.unresolved_total,
            "tasks": [
                {
                    "seq": task.seq,
                    "block_color": task.block_color,
                    "target_kind": task.target_kind,
                    "target_color": task.target_color,
                    "raw_seq": task.raw_seq,
                }
                for task in result.tasks
            ],
            "unresolved_steps": [
                {"seq": step.seq, "reason": step.reason, "raw": _jsonable(step.raw)} for step in result.unresolved_steps
            ],
            "issues": list(result.issues),
            "success": result.success,
            "error": result.error,
            "raw": result.raw,
        }
        await asyncio.to_thread(dst.write_text, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(dst)

    async def save_report(self, tag: str, report: dict) -> str:
        """保存任务报告。tag: task1 / task2。"""
        dst = self._root / f"report_{tag}_{self._ts()}.json"
        payload = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            **report,
        }
        await asyncio.to_thread(dst.write_text, json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(dst)
