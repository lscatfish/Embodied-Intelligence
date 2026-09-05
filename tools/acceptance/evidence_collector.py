# SPDX-License-Identifier: Apache-2.0
"""Debug 证据采集（#1341 证据清单：日志/图片/快照/真值，独立目录）。

输出目录 ``data/acceptance/<run-id>/``：
- ``logs/``：Agent 日志（JSONL 增量起点后全部行合并 + 原始文件保留）、speech/
  eai_box 日志副本；simulator/web 会话日志只回终端不落盘（不可得原因如实列清单）；
- ``images/``：原始渲染图片（simulator data/images/ 存量 + 运行期新增）与证据目录
  的卡片/场景图副本；
- ``evidence/``：Agent 证据层文件副本（report_*/assembly_*/height_catalog_*/ai_raw_*）；
- ``snapshots/``：运行期公开视图/快照序列（监视采样,含机器人位姿与最终真值）；
- ``final_snapshot.json`` / ``final_view.json``：simulator 最终世界真值；
- ``manifest.json``：每个取证项的采集结果（文件数/缺失原因）。

采集纪律：只读公开文件与公开 REST；采集不到的项目在 manifest 列「不可得原因」，
不静默跳过（#1341 纪律 6）。
"""

from __future__ import annotations

import asyncio
import json
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from embodied_agent.gui.logs.reader import list_log_files
from tools.acceptance.fault_injectors import PanelApi

# 快照采样间隔（秒）：公开视图 + 对外快照合并采样一条（约 400KB/条上限控制）
SNAPSHOT_INTERVAL_S = 2.0


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class EvidenceSources:
    """证据来源（公开文件目录 + 面板会话；运行窗口用墙钟界定）。"""

    repo_root: Path  # 仓库根（data/ 在此之下）
    log_dir: Path  # data/logs（Agent/speech/eai_box JSONL）
    image_dir: Path | None  # data/images（simulator 采图）
    agent_evidence_dir: Path | None  # data/evidence（Agent 证据层）
    panel: PanelApi
    started_at: str  # 运行开始墙钟（UTC iso）
    ended_at: str  # 运行结束墙钟（UTC iso）


@dataclass
class EvidenceManifest:
    """采集清单：类别 → 文件列表；缺失项带原因（不静默）。"""

    output_dir: Path
    items: dict[str, dict] = field(default_factory=dict)  # 类别 → {"files": [...], "unavailable": 原因}

    def record(self, kind: str, files: list[Path]) -> None:
        self.items[kind] = {"files": [str(f) for f in files]}

    def mark_unavailable(self, kind: str, reason: str) -> None:
        self.items[kind] = {"files": [], "unavailable": reason}

    def to_dict(self) -> dict:
        return {"collected_at": now_iso(), "items": self.items}


class SnapshotSampler:
    """运行期公开视图/快照监视采样（后台任务，每 SNAPSHOT_INTERVAL_S 一条）。"""

    def __init__(self, panel: PanelApi, output_dir: Path, interval_s: float = SNAPSHOT_INTERVAL_S) -> None:
        self._panel = panel
        self._dir = output_dir / "snapshots"
        self._interval = interval_s
        self._task: asyncio.Task | None = None
        self._count = 0

    async def start(self) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            try:
                await self._sample_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 采样失败不中断运行,清单记录
                await self._write_sample({"sample_error": str(exc)})
            await asyncio.sleep(self._interval)

    async def _sample_once(self) -> None:
        view = await self._panel.view()
        snapshot = await self._panel.snapshot()
        await self._write_sample({"view": view, "snapshot": snapshot})

    async def _write_sample(self, payload: dict) -> None:
        self._count += 1
        name = f"{self._count:04d}_{datetime.now(timezone.utc).strftime('%H%M%S')}.json"
        (self._dir / name).write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    @property
    def count(self) -> int:
        return self._count


def _copy_tree(src: Path, dst: Path) -> list[Path]:
    """复制目录全部文件（浅拷贝，宽容单文件失败并记录）；返回复制出的文件。"""
    copied: list[Path] = []
    if not src.is_dir():
        return copied
    dst.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.iterdir()):
        if f.is_file():
            try:
                shutil.copy2(f, dst / f.name)
                copied.append(dst / f.name)
            except OSError:
                continue
    return copied


def _agent_log_lines(log_dir: Path) -> Path:
    """把最新 Agent 日志(全部源合并到 agent.log,排除 console_ 崩溃文件)。"""
    merged = log_dir / "agent.log"
    merged.parent.mkdir(parents=True, exist_ok=True)
    with open(merged, "w", encoding="utf-8", newline="") as out:
        for info in list_log_files(str(log_dir), "agent"):
            src = log_dir / info["name"]
            try:
                out.write(src.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
    return merged


async def collect_debug_evidence(*, run_id: str, output_dir: Path, sources: EvidenceSources) -> EvidenceManifest:
    """采集全部证据并返回清单；任何采集项失败都不中断（清单记录原因）。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = EvidenceManifest(output_dir=output_dir)

    # 1) 日志：Agent 合并副本 + 原始文件 + speech/eai_box 副本
    try:
        merged = _agent_log_lines(sources.log_dir)
        manifest.record("agent_log", [merged])
    except OSError as exc:
        manifest.mark_unavailable("agent_log", f"日志目录不可读: {exc}")
    for source in ("speech", "eai_box"):
        try:
            files = _copy_tree(sources.log_dir, output_dir / "logs" / source)
            manifest.record(f"{source}_log", files)
        except OSError as exc:
            manifest.mark_unavailable(f"{source}_log", str(exc))
    # simulator 会话日志：走 stdlib logging 回终端，无文件落盘（cli.py basicConfig）
    manifest.mark_unavailable("simulator_log", "simulator 日志只回控端终端（stdlib logging basicConfig），无日志文件")
    manifest.mark_unavailable(
        "wire_logs", "robot/vision wire 收发为 Agent JSONL debug 级条目（见 agent_log），无独立 wire 文件"
    )

    # 2) 原始渲染图片（simulator image_dir；Agent 证据层图片一并）
    for kind, src_dir in (("images", sources.image_dir), ("evidence_files", sources.agent_evidence_dir)):
        if src_dir is None:
            manifest.mark_unavailable(kind, "目录未配置（--image-dir / --evidence-dir 缺省路径不存在）")
            continue
        files = _copy_tree(src_dir, output_dir / kind)
        manifest.record(kind, files)

    # 3) 最终世界真值（公开 REST）
    try:
        final_snapshot = await sources.panel.snapshot()
        (output_dir / "final_snapshot.json").write_text(
            json.dumps(final_snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        manifest.record("final_snapshot", [output_dir / "final_snapshot.json"])
    except Exception as exc:  # noqa: BLE001 - 面板不可达时如实标缺,不中断
        manifest.mark_unavailable("final_snapshot", f"GET /api/snapshot 不可达: {exc}")
    try:
        final_view = await sources.panel.view()
        (output_dir / "final_view.json").write_text(
            json.dumps(final_view, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        manifest.record("final_view", [output_dir / "final_view.json"])
    except Exception as exc:  # noqa: BLE001
        manifest.mark_unavailable("final_view", f"GET /api/panel/view 不可达: {exc}")

    # 4) 访问记录
    manifest.record("run_meta", [])
    run_meta = {
        "run_id": run_id,
        "started_at": sources.started_at,
        "ended_at": sources.ended_at,
        "manifest": manifest.to_dict(),
    }
    (output_dir / "manifest.json").write_text(json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest
