# SPDX-License-Identifier: Apache-2.0
"""等待公开状态/事件（#1341 硬性纪律 1：不读私有字段，不用固定 sleep 猜时机）。

选型说明——**日志 tail 方案**（而非 GUI Socket.IO 订阅）：
- 状态等待的消费者是跨进程工具，Agent 会话可能随时重启/轮转日志文件，日志
  （data/logs/ 下 JSONL）是持久化事实源：重启不丢、断线不丢，重启后照旧可等；
- GUI Socket.IO 是内存推送通道（event 不落盘），且依赖 GUI 服务地址与
  `python-socketio` 客户端的引擎传输库（aiohttp/websocket-client）在场；仓库
  主依赖不含 socketio 客户端引擎（只含服务端 AsyncServer），徒增运行时依赖；
- #1341 允许等价实现（「socket.io 客户端若无依赖则用日志 tail 方案替代订阅」）。

来源约定（公开面，与 gui/logs/reader.py 头注一致）：
- Agent 日志：data/logs/{ts}.log，JSONL {time, module, action, data, level}；
  行归一化复用 `embodied_agent.gui.logs.reader.normalize_line`（同一功能禁止
  重复实现；tools 可 import src 公共能力）；
- 仿真状态谓词：GET /api/panel/view 公开载荷（sim 内部通道中的面向面板字段，
  全部为公开序列化字段，无私有对象访问）。

计时纪律：等待与超时全部使用 `time.monotonic()`（单调时钟）；timeout 只影响
等待时长，不构成业务失败门（#1341 纪律 1/4）——等不到触发点时由调用方记录
「触发未达成」事件并如实反映到退出码。

异步纪律：`AgentLogTail.poll` 是同步文件 I/O（含 open/seek/read/轮转切换，
与 evidence_collector 同文件服务），事件循环调用方必须经 `asyncio.to_thread`
下放线程池（wait_for_trigger/collect_until 已按此口径实现；selfcheck 的同步
直调不经事件循环，保持同步）。
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from embodied_agent.gui.logs.reader import list_log_files, normalize_line
from tools.acceptance.scenarios import (
    LogPattern,
    ScenarioTrigger,
    SimPredicate,
    SimPredicateKind,
)

if TYPE_CHECKING:
    from tools.acceptance.fault_injectors import PanelApi

# 轮询间隔（秒）：日志行与面板视图各一轮
_POLL_INTERVAL_S = 0.2
# 日志刷新粒度：每次轮询最多读回的行数上限（防御性，防日志爆炸拖慢等待）
_MAX_ENTRIES_PER_TICK = 500


class WaitTimeoutError(RuntimeError):
    """等待公开事件超时（单调时钟；不是业务失败门，调用方记录后继续）。"""


@dataclass(frozen=True)
class TriggerEvent:
    """一次触发成功的事件记录（证据来源：agent 日志 / 仿真面板视图）。"""

    name: str
    source: str  # "agent.log" | "sim.panel"
    wall_time: str  # UTC iso
    monotonic: float
    payload: dict[str, Any] = field(default_factory=dict)


class AgentLogTail:
    """尾随 data/logs 下 Agent 最新 JSONL 日志（增量行，支持文件轮转切换）。

    构造即锁定「运行起点」（首个文件 offset 指向其末尾，运行前的历史日志不进
    入匹配流）；运行期间新出现的文件（Agent 重启轮转）offset=0 从头读——任务
    开始日志可能写在轮转新文件开头；truncate 时重新定位到文件末尾。
    """

    def __init__(self, log_dir: Path) -> None:
        self._log_dir = Path(log_dir)
        self._path: Path | None = None
        self._fp = None
        self._offset = 0
        self._buf = ""
        self._seen_any_file = False  # 是否已见过任一日志文件（起点/轮转两态判定）
        self._file_offsets: dict[Path, int] = {}
        self._open_latest(initial=True)

    @property
    def start_path(self) -> Path | None:
        """运行起点锁定的日志文件（证据采集核对用）。"""
        return self._path

    def close(self) -> None:
        if self._fp is not None:
            self._fp.close()
            self._fp = None

    def _latest(self) -> Path | None:
        """最新 Agent 日志文件（公开 list_log_files：按 mtime+文件名倒序）。"""
        files = list_log_files(str(self._log_dir), "agent")
        if not files:
            return None
        return self._log_dir / files[0]["name"]

    def _open_latest(self, *, initial: bool = False) -> Path | None:
        """打开最新文件并按起点/轮转语义定位 offset；返回当前文件或 None。"""
        path = self._latest()
        if path is None:
            return None
        if path == self._path:
            return path
        if self._fp is not None:
            self._fp.close()
        self._fp = open(path, "rb")
        if initial and not self._seen_any_file:
            # 运行起点：offset 指向当前文件末尾（运行前行不进匹配流）
            self._fp.seek(0, 2)
            self._offset = self._fp.tell()
            self._seen_any_file = True
        elif path in self._file_offsets:
            # 回到运行期间见过的文件：从记录位置继续
            self._offset = self._file_offsets[path]
        else:
            # 运行期间新出现的文件（轮转）：从头读
            self._offset = 0
        self._file_offsets[path] = self._offset
        self._path = path
        return path

    @staticmethod
    def _is_agent_entry(entry: dict) -> bool:
        """公开 face 判定：归一化 entry 带 module/action 才是 Agent 统一格式行。"""
        return bool(entry.get("module", "") or entry.get("action", ""))

    def poll(self) -> list[dict]:
        """取自上轮以来新增的归一化 entry（增量；文件轮转自动跟随）。"""
        path = self._open_latest(initial=False)
        if path is None:
            return []
        assert self._fp is not None
        try:
            self._fp.seek(self._offset)
            chunk = self._fp.read()
        except OSError:
            # truncate/删除竞态：文件被清空，重新定位到末尾
            self._fp.seek(0, 2)
            self._offset = self._fp.tell()
            self._file_offsets[self._path] = self._offset
            return []
        self._offset = self._fp.tell()
        self._file_offsets[self._path] = self._offset
        self._buf += chunk.decode("utf-8", errors="replace")
        lines = self._buf.split("\n")
        self._buf = lines[-1]  # 无换行结尾的部分行留待下次
        entries: list[dict] = []
        for line in lines[-_MAX_ENTRIES_PER_TICK:]:
            entry = normalize_line(line, "agent")
            if self._is_agent_entry(entry):
                entries.append(entry)
        return entries


def _match_log(entry: dict, pattern: LogPattern) -> bool:
    """归一化 Agent 日志 entry 与 LogPattern 匹配（module/action/data 正则）。"""
    if pattern.module and entry.get("module") != pattern.module:
        return False
    if pattern.action_regex and not re.search(pattern.action_regex, str(entry.get("action", ""))):
        return False
    if pattern.data_regex and not re.search(pattern.data_regex, str(entry.get("data", ""))):
        return False
    return True


class StateWaiter:
    """公开事件等待器：Agent 日志 tail + 仿真面板视图谓词（跨进程，零私有访问）。"""

    def __init__(self, *, log_dir: Path, panel: PanelApi) -> None:
        self.tail = AgentLogTail(log_dir)
        self._panel = panel
        self._log_matched: dict[str, dict] = {}  # trigger name → 命中的日志 entry

    def close(self) -> None:
        self.tail.close()

    async def wait_for_trigger(self, trigger: ScenarioTrigger, *, timeout_s: float | None = None) -> TriggerEvent:
        """等待一个触发点（日志模式与仿真谓词 AND 组合），超时抛 WaitTimeout。

        命中日志后谓词未立即满足时继续等（不重置日志命中）；谓词每 tick 现读。
        """
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        self._log_matched.pop(trigger.name, None)
        while True:
            # 1) 增量刷日志流（先消费，再判定谓词）；同步文件 I/O 经
            # asyncio.to_thread 下放线程池（与 evidence_collector 口径一致，
            # 根 AGENTS.md 事件循环不阻塞纪律）
            if trigger.log is not None:
                for entry in await asyncio.to_thread(self.tail.poll):
                    if trigger.name not in self._log_matched and _match_log(entry, trigger.log):
                        self._log_matched[trigger.name] = entry
            # 2) 仿真谓词每 tick 现读（AND 全真才触发）
            sim_ok = True
            sim_payload: dict[str, Any] = {"predicates": []}
            if trigger.sim:
                view = await self._panel.view()
                for pred in trigger.sim:
                    result = _eval_predicate(view, pred)
                    if not result:
                        sim_ok = False
                        break
                    sim_payload["predicates"].append({"kind": pred.kind.value, "state": result})
            if sim_ok and (trigger.log is None or trigger.name in self._log_matched):
                entry = self._log_matched.get(trigger.name)
                source = "agent.log" if entry is not None else "sim.panel"
                return TriggerEvent(
                    name=trigger.name,
                    source=source,
                    wall_time=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                    monotonic=time.monotonic(),
                    payload={"log": entry, **sim_payload},
                )
            # 3) 单调时钟 deadline；超时只影响等待，不构成业务失败门
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WaitTimeoutError(
                        f"触发点 [{trigger.name}] 等待超时（{timeout_s}s）："
                        f"日志已匹配={trigger.name in self._log_matched}"
                    )
                await asyncio.sleep(min(_POLL_INTERVAL_S, max(remaining, 0.01)))
            else:
                await asyncio.sleep(_POLL_INTERVAL_S)

    async def collect_until(
        self, until: LogPattern, collector: list[dict], *, timeout_s: float | None = None
    ) -> TriggerEvent | None:
        """观察窗口：把窗口内全部 Agent 日志条目收集进 collector，直至命中终止
        模式或单调时钟超时（超时返回 None，只影响等待不构成业务失败门）。"""
        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while True:
            # 观察窗口日志收集：同步文件 I/O 经 asyncio.to_thread 下放线程池
            for entry in await asyncio.to_thread(self.tail.poll):
                collector.append(entry)
                if _match_log(entry, until):
                    return TriggerEvent(
                        name="observe_end",
                        source="agent.log",
                        wall_time=datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                        monotonic=time.monotonic(),
                        payload={"entry": entry},
                    )
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                await asyncio.sleep(min(_POLL_INTERVAL_S, max(remaining, 0.01)))
            else:
                await asyncio.sleep(_POLL_INTERVAL_S)


def _eval_predicate(view: dict, pred: SimPredicate) -> dict | None:
    """求值单个仿真视图谓词；真返回状态快照 dict（供事件负载），假返回 None。"""
    args = pred.args
    if pred.kind is SimPredicateKind.FLANGE_NEAR:
        x, y, dist = args
        flange = view["toolhead"]["flange"]
        near = ((flange["x"] - x) ** 2 + (flange["y"] - y) ** 2) ** 0.5 <= dist
        return {"flange_x": flange["x"], "flange_y": flange["y"], "near": near} if near else None
    if pred.kind is SimPredicateKind.FLANGE_FAR:
        x, y, dist = args
        flange = view["toolhead"]["flange"]
        far = ((flange["x"] - x) ** 2 + (flange["y"] - y) ** 2) ** 0.5 > dist
        return {"flange_x": flange["x"], "flange_y": flange["y"], "far": far} if far else None
    if pred.kind is SimPredicateKind.HOLDING:
        color = args[0] if args else None
        holding = view["toolhead"].get("holding")
        ok = holding is not None and (color is None or holding == color)
        return {"holding": holding, "want": color} if ok else None
    if pred.kind is SimPredicateKind.RELEASED:
        holding = view["toolhead"].get("holding")
        return {"holding": None} if holding is None else None
    if pred.kind is SimPredicateKind.BLOCK_NEAR:
        # 基系语义（与 FLANGE 谓词一致）：取视图 pose3d（基系），参数 x/y 为基系
        color, x, y, tol = args
        bx, by = _block_base_xy(view, color)
        near = abs(bx - x) <= tol and abs(by - y) <= tol
        return {"block_x": bx, "block_y": by, "near": near} if near else None
    if pred.kind is SimPredicateKind.BLOCK_FAR:
        color, x, y, dist = args
        bx, by = _block_base_xy(view, color)
        d = ((bx - x) ** 2 + (by - y) ** 2) ** 0.5
        far = d > dist
        return {"block_x": bx, "block_y": by, "far": far} if far else None
    if pred.kind is SimPredicateKind.SCENE_UNLOCKED:
        return {"scene_locked": False} if not view.get("scene_locked") else None
    raise ValueError(f"未知仿真谓词: {pred.kind}")


def _block_base_xy(view: dict, color: str) -> tuple[float, float]:
    """方块基系坐标（视图 pose3d 公开字段；与 fault_injectors 的引用口径一致）。"""
    for block in view["blocks"]:
        if block["color"] == color:
            return (block["pose3d"]["x"], block["pose3d"]["y"])
    raise KeyError(f"视图内无 {color} 块（布局与场景定义不一致）")
