# SPDX-License-Identifier: Apache-2.0
"""Debug 证据采集（#1341 证据清单：日志/图片/快照/真值，独立目录）。

输出目录 ``data/acceptance/<run-id>/``：
- ``logs/agent.log``：Agent 日志**合并副本**（旧→新按文件名升序拼接；源目录只读
  不写，每次运行都只在证据目录产出）；``logs/{ts}.log`` 为 Agent 原始文件保留；
- ``logs/speech/``、``logs/eai_box/``：对应源日志副本（按 list_log_files 按源过滤）；
- ``images/``：原始渲染图片（simulator data/images/ 存量 + 运行期新增）与证据目录
  的卡片/场景图副本；
- ``evidence/``：Agent 证据层文件副本（report_*/assembly_*/height_catalog_*/ai_raw_*）；
- ``snapshots/``：运行期公开视图/快照序列（监视采样,含机器人位姿与最终真值）；
- ``final_snapshot.json`` / ``final_view.json``：simulator 最终世界真值；
- ``manifest.json``：每个取证项的采集结果（文件数/复制失败/缺失原因）。

采集纪律（#1341 纪律 6 + 评审 P1-1/P2-3/S2）：源目录（data/logs 等）全程**只读**，
不产生任何新文件；日志合并副本唯一落点 = 证据输出目录；各源日志按来源过滤复制
不互相混淆；单文件复制失败逐个记入 manifest 的 ``copy_failures``（不静默吞错）。

异步纪律（根 AGENTS.md）：所有文件 I/O（读写/复制/列目录）经 `asyncio.to_thread`
下放线程池，不在事件循环阻塞。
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

# 合并产物预留文件名：旧版工具曾把合并副本写入源目录 data/logs/agent.log，
# 该文件会被 gui.logs.reader._source_files 当作 Agent 日志源（mtime 最新会被
# tail 选中污染「构造即锁运行起点」语义）——合并与原始复制一律显式排除该自产名，
# 源目录不再产生任何新文件
_MERGED_LOG_NAME = "agent.log"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@dataclass
class EvidenceSources:
    """证据来源（公开文件目录 + 面板会话；运行窗口用墙钟界定）。"""

    repo_root: Path  # 仓库根（data/ 在此之下）
    log_dir: Path  # data/logs（Agent/speech/eai_box JSONL；只读）
    image_dir: Path | None  # data/images（simulator 采图）
    agent_evidence_dir: Path | None  # data/evidence（Agent 证据层）
    panel: PanelApi
    started_at: str  # 运行开始墙钟（UTC iso）
    ended_at: str  # 运行结束墙钟（UTC iso）


@dataclass
class EvidenceManifest:
    """采集清单：类别 → 文件列表；缺失/失败项带原因（不静默）。"""

    output_dir: Path
    items: dict[str, dict] = field(default_factory=dict)  # 类别 → {"files": [...], ...}

    def record(self, kind: str, files: list[Path], copy_failures: list[str] | None = None) -> None:
        item: dict = {"files": [str(f) for f in files]}
        if copy_failures:
            item["copy_failures"] = copy_failures
        self.items[kind] = item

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
        await asyncio.to_thread(self._dir.mkdir, parents=True, exist_ok=True)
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
        path = self._dir / name
        await asyncio.to_thread(_write_text, path, json.dumps(payload, ensure_ascii=False, indent=1))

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


def _write_text(path: Path, text: str) -> None:
    """同步写盘原语（仅在 to_thread 中调用）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _copy_file(src: Path, dst_dir: Path) -> Path | None:
    """单文件复制原语（to_thread 中调用）；失败返 None（调用方记 manifest）。"""
    try:
        dst_dir.mkdir(parents=True, exist_ok=True)
        dst = dst_dir / src.name
        shutil.copy2(src, dst)
        return dst
    except OSError:
        return None


def _copy_tree(src: Path, dst: Path) -> tuple[list[Path], list[str]]:
    """复制目录全部文件（浅拷贝）；返回（复制出的文件, 失败的 [name: 原因]）。

    单文件失败显式收集（记入 manifest copy_failures），不静默吞错（评审 S2）。
    """
    copied: list[Path] = []
    failures: list[str] = []
    if not src.is_dir():
        return copied, failures
    dst.mkdir(parents=True, exist_ok=True)
    for f in sorted(src.iterdir()):
        if f.is_file():
            out = _copy_file(f, dst)
            if out is not None:
                copied.append(out)
            else:
                failures.append(f"{f.name}: 复制失败")
    return copied, failures


def _source_files(log_dir: Path, source: str) -> list[tuple[str, Path]]:
    """按源的日志文件清单（公开 list_log_files；排除合并产物残留名，源目录只读）。"""
    out: list[tuple[str, Path]] = []
    for info in list_log_files(str(log_dir), source):
        if info["name"] == _MERGED_LOG_NAME:
            continue
        out.append((info["name"], Path(log_dir) / info["name"]))
    return out


def _merge_agent_log(log_dir: Path, output_dir: Path) -> tuple[Path, list[str]]:
    """Agent 日志合并副本（证据目录唯一落点；旧→新按文件名升序；失败显式收集）。

    与评审 P1-1 对齐：合并写在 ``output_dir/logs/agent.log``，源 data/logs 只读；
    按文件名升序拼接（ts 前缀 YYYYMMDD_HHMMSS 字典序 = 时间序），合并内时间序正确。
    """
    dst = output_dir / "logs" / _MERGED_LOG_NAME
    dst.parent.mkdir(parents=True, exist_ok=True)
    failures: list[str] = []
    sources = sorted(_source_files(log_dir, "agent"), key=lambda item: item[0])
    with open(dst, "w", encoding="utf-8", newline="") as out_f:
        for name, path in sources:
            try:
                out_f.write(path.read_text(encoding="utf-8", errors="replace"))
            except OSError as exc:
                failures.append(f"{name}: {exc}")
    return dst, failures


async def collect_debug_evidence(*, run_id: str, output_dir: Path, sources: EvidenceSources) -> EvidenceManifest:
    """采集全部证据并返回清单；任何采集项失败都不中断（清单记录原因）。"""
    await asyncio.to_thread(output_dir.mkdir, parents=True, exist_ok=True)
    manifest = EvidenceManifest(output_dir=output_dir)

    # 1) Agent 日志：合并副本（证据目录，旧→新）+ 原始文件（logs/）+ speech/eai_box（logs/<src>/）
    merged, failures = await asyncio.to_thread(_merge_agent_log, sources.log_dir, output_dir)
    manifest.record("agent_log", [merged], copy_failures=failures or None)
    raw_agent: list[Path] = []
    raw_failures: list[str] = []
    for name, path in await asyncio.to_thread(_source_files, sources.log_dir, "agent"):
        copied = await asyncio.to_thread(_copy_file, path, output_dir / "logs")
        if copied is not None:
            raw_agent.append(copied)
        else:
            raw_failures.append(f"{name}: 复制失败")
    manifest.record("agent_log_raw", raw_agent, copy_failures=raw_failures or None)
    for source in ("speech", "eai_box"):
        copied_files: list[Path] = []
        copy_failures: list[str] = []
        for name, path in await asyncio.to_thread(_source_files, sources.log_dir, source):
            out = await asyncio.to_thread(_copy_file, path, output_dir / "logs" / source)
            if out is not None:
                copied_files.append(out)
            else:
                copy_failures.append(f"{name}: 复制失败")
        manifest.record(f"{source}_log", copied_files, copy_failures=copy_failures or None)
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
        copied, failures = await asyncio.to_thread(_copy_tree, src_dir, output_dir / kind)
        manifest.record(kind, copied, copy_failures=failures or None)

    # 3) 最终世界真值（公开 REST；写盘走线程池）
    try:
        final_snapshot = await sources.panel.snapshot()
        snapshot_path = output_dir / "final_snapshot.json"
        await asyncio.to_thread(_write_text, snapshot_path, json.dumps(final_snapshot, ensure_ascii=False, indent=2))
        manifest.record("final_snapshot", [snapshot_path])
    except Exception as exc:  # noqa: BLE001 - 面板不可达时如实标缺,不中断
        manifest.mark_unavailable("final_snapshot", f"GET /api/snapshot 不可达: {exc}")
    try:
        final_view = await sources.panel.view()
        view_path = output_dir / "final_view.json"
        await asyncio.to_thread(_write_text, view_path, json.dumps(final_view, ensure_ascii=False, indent=2))
        manifest.record("final_view", [view_path])
    except Exception as exc:  # noqa: BLE001
        manifest.mark_unavailable("final_view", f"GET /api/panel/view 不可达: {exc}")

    # 4) manifest 落盘（含起止时间与采集清单）
    payload = {
        "run_id": run_id,
        "started_at": sources.started_at,
        "ended_at": sources.ended_at,
        "manifest": manifest.to_dict(),
    }
    await asyncio.to_thread(
        _write_text, output_dir / "manifest.json", json.dumps(payload, ensure_ascii=False, indent=2)
    )
    return manifest
