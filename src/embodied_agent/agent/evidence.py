# SPDX-License-Identifier: Apache-2.0
"""证据保存：任务书要求"大模型解析过程需要以文本形式保存，要有时间戳"。

保存内容（data/evidence/）：
- 任务卡原图（taskcard{1,2}_{ts}.jpeg）
- 大模型原始响应（ai_raw_{tag}_{ts}.txt，含模型名/时间戳）
- 装配指令 JSON（assembly_{ts}.json）
- 任务报告（report_{tag}_{ts}.json，任务状态/耗时/步骤结果）
- 高度来源快照（height_catalog_{session}_{ts}.json，#1340 §11 随任务证据保存）
- 高度来源变更记录（height_source_changes_{session}_{ts}.json，#1340 §五.8）
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from embodied_agent.agent.height.models import (
    HeightSessionSnapshot,
    HeightSourceChange,
)

if TYPE_CHECKING:
    from embodied_agent.ai.models import AssemblyResult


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

    def save_assembly(
        self,
        tasks: list,
        model: str,
        raw: str,
        *,
        result: AssemblyResult | None = None,
    ) -> str:
        """保存解析后的装配指令 JSON（归一化任务证据）。

        提供 ``result``（生产路径传入 ``AssemblyResult``，#1368 证据完整化）时，
        证据补齐三计数（card/executable/unresolved）与 ``issues``，并逐条携带
        原始序号 ``raw_seq``（#1338 §四.5「任务报告同时保存原始序号和归一化
        序号」，装配证据同口径）；不传时保持旧行为（仅归一化任务列表）。
        """
        dst = self._root / f"assembly_{self._ts()}.json"
        payload = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "model": model,
            "card_total": result.card_total if result is not None else len(tasks),
            "executable_total": result.executable_total if result is not None else len(tasks),
            "unresolved_total": result.unresolved_total if result is not None else 0,
            "issues": list(result.issues) if result is not None else [],
            "tasks": [
                {
                    "seq": t.seq,
                    "raw_seq": t.raw_seq,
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

    def save_height_catalog(self, session_id: str, snapshot: HeightSessionSnapshot) -> str:
        """保存本局高度来源快照（#1340 §11「模式快照随任务证据保存」）。

        ``snapshot`` 为 ``BlockHeightService.snapshot`` 公开接口返回的会话终态
        快照（end_session 前缓存）；逐实例视觉记录（source=multiview）含证据 ID，
        MANUAL 消费由任务报告/``save_height_source_changes`` 承担，不在此重复登记。
        落盘口径对齐既有 evidence 风格（每次写入立即落盘、返回文件路径字符串）。
        """
        dst = self._root / f"height_catalog_{session_id[:8]}_{self._ts()}.json"
        payload = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "session_id": snapshot.session_id,
            "revision": snapshot.revision,
            "mode": snapshot.mode.value,
            "manual_profile_revision": snapshot.manual_profile_revision,
            "pending_mode": snapshot.pending_mode.value if snapshot.pending_mode is not None else None,
            "records": [
                {
                    "instance_id": record.instance_id,
                    "color": record.color,
                    "height_m": record.height_m,
                    "source": record.source,
                    "state": record.state.value,
                    "measurement_revision": record.measurement_revision,
                    "quality_status": record.quality.status,
                    "evidence_ids": list(record.evidence_ids),
                    "invalidated_reason": record.invalidated_reason,
                }
                for record in snapshot.records
            ],
        }
        dst.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(dst)

    def save_height_source_changes(self, session_id: str, changes: Sequence[HeightSourceChange]) -> str:
        """保存一次任务/会话期间的高度来源变更记录（#1340 §五.8）。

        ``changes`` 为 ``HeightSourceChange`` 序列（每条自带 ``session_id``——无会话
        的进程级空闲切换为 None，照实落盘）；``session_id`` 参数是本次证据的归属
        会话（文件命名与聚合口径）。
        """
        dst = self._root / f"height_source_changes_{session_id[:8]}_{self._ts()}.json"
        payload = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "session_id": session_id,
            "changes": [
                {
                    "session_id": change.session_id,
                    "old_mode": change.old_mode.value,
                    "requested_mode": change.requested_mode.value,
                    "applied": change.applied,
                    "effective_step": change.effective_step,
                    "request_text": change.request_text,
                    "reason": change.reason,
                    "occurred_at": change.occurred_at,
                }
                for change in changes
            ],
        }
        dst.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return str(dst)
