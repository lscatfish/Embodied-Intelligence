# SPDX-License-Identifier: Apache-2.0
"""证据保存：任务书要求"大模型解析过程需要以文本形式保存，要有时间戳"。

保存内容（data/evidence/）：
- 任务卡原图（taskcard{1,2}_{ts}.jpeg）
- 大模型原始响应（ai_raw_{tag}_{ts}.txt，含模型名/时间戳）
- 装配指令 JSON（assembly_{ts}.json）
- 任务报告（report_{tag}_{ts}.json，任务状态/耗时/步骤结果）
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime
from pathlib import Path


class EvidenceStore:
    """证据文件存储。每次写入立即落盘。"""

    def __init__(self, root: str = "./data/evidence"):
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _ts() -> str:
        return datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]

    def save_card_image(self, tag: str, image_path: str) -> str:
        """复制任务卡原图到证据目录。tag: taskcard1 / taskcard2。"""
        src = Path(image_path)
        if not src.exists():
            raise FileNotFoundError(f"任务卡图片不存在: {image_path}")
        dst = self._root / f"{tag}_{self._ts()}.jpeg"
        shutil.copy2(src, dst)
        return str(dst)

    def save_ai_raw(self, tag: str, model: str, raw: str) -> str:
        """保存大模型原始响应（带时间戳与模型名）。tag: scene / assembly / intent。"""
        dst = self._root / f"ai_raw_{tag}_{self._ts()}.txt"
        content = f"time: {datetime.now().isoformat(timespec='milliseconds')}\nmodel: {model}\ntag: {tag}\n---\n{raw}\n"
        dst.write_text(content, encoding="utf-8")
        return str(dst)

    def save_assembly(self, tasks: list, model: str, raw: str) -> str:
        """保存解析后的装配指令 JSON。"""
        dst = self._root / f"assembly_{self._ts()}.json"
        payload = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "model": model,
            "tasks": [
                {
                    "seq": t.seq,
                    "block_color": t.block_color,
                    "target_kind": t.target_kind,
                    "target_color": t.target_color,
                }
                for t in tasks
            ],
            "raw": raw,
        }
        dst.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(dst)

    def save_report(self, tag: str, report: dict) -> str:
        """保存任务报告。tag: task1 / task2。"""
        dst = self._root / f"report_{tag}_{self._ts()}.json"
        payload = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            **report,
        }
        dst.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(dst)
