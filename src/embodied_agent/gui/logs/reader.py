# SPDX-License-Identifier: Apache-2.0
"""日志历史读取 + 归一化。

三个源的日志文件都落在 data/logs/：
- Agent：{ts}.log（无前缀），JSONL {time, module, action, data}
- PC 语音：speech_{ts}.log，JSONL {time, level, message, source:"speech"}
- EAI_BOX：eai_box_{ts}.log，JSONL {time, level, message, source:"eai_box"}

console_*（如 console_speech_{ts}.log）是 GUI 拉起子进程时的 stdout/stderr
崩溃取证文件，内容未经归一化，不属于任何日志源：tail/历史读取一律排除
（issue #124，旧名 speech_console_* 会撞上 speech_ 前缀遮蔽 JSONL）。

读取时统一归一化为 {time, source, level, message, module, action}。
"""

from __future__ import annotations

import json
import os
from collections import deque
from pathlib import Path

from embodied_agent.gui.path_utils import resolve_within

# 源 -> 文件名前缀。Agent 无前缀（沿用 AgentLogger 现状，不改名）。
SOURCE_PREFIXES: dict[str, str] = {"agent": "", "speech": "speech_", "eai_box": "eai_box_"}

# 事件循环看门狗的心跳文本（eai_bridge "hb alive" / pc_service "pc hb alive"）。
# 心跳是冻结取证信号，文件必须全量保留；但 5s 一条会把 Web 日志刷屏，
# 归一化时降为 debug——Web 默认隐藏（可开 debug 开关查看），文件内容不变。
_HEARTBEAT_MESSAGES = frozenset({"hb alive", "pc hb alive"})


def downgrade_heartbeat(level: str, message: str) -> str:
    """心跳条目 info → debug。lag/frozen 等 warning/error 不命中白名单，自然上浮。"""
    if level == "info" and message.strip().lower() in _HEARTBEAT_MESSAGES:
        return "debug"
    return level


def infer_agent_level(action: str) -> str:
    """按 action 后缀推断日志级别。"""
    if action.endswith("_error"):
        return "error"
    if action.endswith("_fail") or action.endswith("_ignored"):
        return "warning"
    return "info"


def _normalize_dict(raw: dict, source: str) -> dict:
    """把已解析的日志 dict 归一化为统一格式。"""
    if source == "agent":
        module = raw.get("module", "")
        action = raw.get("action", "")
        data = raw.get("data", "")
        message = f"[{module}] {action}: {data}" if action else f"[{module}] {data}"
        return {
            "time": raw.get("time", ""),
            "source": "agent",
            # 显式 level 优先（新格式）；无则按 action 后缀推断（兼容老日志文件）
            "level": raw.get("level") or infer_agent_level(action),
            "message": message,
            "module": module,
            "action": action,
        }
    # speech / eai_box：已是 {time, level, message, ...} 统一格式
    level = str(raw.get("level", "info")).lower()
    if level == "critical":
        level = "error"
    message = raw.get("message", str(raw))
    return {
        "time": raw.get("time", ""),
        "source": source,
        "level": downgrade_heartbeat(level, message),
        "message": message,
        "module": "",
        "action": "",
    }


def normalize_entry(raw: dict, source: str) -> dict:
    """归一化内存中的日志 dict（供 server.push_log / ingest 调用）。"""
    return _normalize_dict(raw, source)


def normalize_line(line: str, source: str) -> dict:
    """归一化文件中的一行（JSON 解析失败则降级为纯文本）。"""
    try:
        raw = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        message = line.rstrip("\n")
        return {
            "time": "",
            "source": source,
            "level": downgrade_heartbeat("info", message),
            "message": message,
            "module": "",
            "action": "",
        }
    if not isinstance(raw, dict):
        message = str(raw)
        return {
            "time": "",
            "source": source,
            "level": downgrade_heartbeat("info", message),
            "message": message,
            "module": "",
            "action": "",
        }
    return _normalize_dict(raw, source)


def _source_files(log_dir: Path, source: str) -> list[Path]:
    """返回某源的全部日志文件，按 mtime 倒序（最新在前）。"""
    if source == "agent":
        # 无前缀：排除 speech_/eai_box_ 前缀的文件；console_* 是 GUI 拉起子进程时的
        # stdout/stderr 崩溃取证文件（未经归一化），不属于任何日志源（issue #124）
        files = [p for p in log_dir.glob("*.log") if not p.name.startswith(("speech_", "eai_box_", "console_"))]
    else:
        prefix = SOURCE_PREFIXES[source]
        files = list(log_dir.glob(f"{prefix}*.log"))
    # mtime 分辨率粗时按文件名（时间戳）tie-break，最新在前
    return sorted(files, key=lambda p: (p.stat().st_mtime, p.name), reverse=True)


def list_log_files(log_dir: str, source: str | None = None) -> list[dict]:
    """扫描 data/logs，按前缀分类。返回 [{name, source, size, mtime}]，最新在前。"""
    d = Path(log_dir)
    if not d.exists():
        return []
    sources = [source] if source else ["agent", "speech", "eai_box"]
    out: list[dict] = []
    for src in sources:
        for p in _source_files(d, src):
            st = p.stat()
            out.append({"name": p.name, "source": src, "size": st.st_size, "mtime": st.st_mtime})
    return out


def _resolve_file(log_dir: str, source: str, file: str | None) -> Path | None:
    """解析要读的文件：指定 file 则校验路径安全；否则取该源最新文件。"""
    d = Path(log_dir)
    if file:
        return resolve_within(d, file)
    files = _source_files(d, source)
    return files[0] if files else None


def _tail_lines(path: Path, n: int) -> list[str]:
    """从文件末尾反读取最后 n 行（不全量加载）。

    n<=0 约定为 0 条（issue #1068）：lines[-0:] 等价 lines[0:] 会反转成整块，
    显式短路避免 n=0 时返回不确定条数。
    """
    if n <= 0:
        return []
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        if size == 0:
            return []
        block = 8192
        pos = size
        data = b""
        while pos > 0 and data.count(b"\n") <= n:
            read_size = min(block, pos)
            pos -= read_size
            f.seek(pos)
            data = f.read(read_size) + data
        lines = data.decode("utf-8", errors="replace").splitlines()
        if pos > 0 and lines:
            lines = lines[1:]  # 未从头读，首行可能不完整，丢弃
        return lines[-n:]


def read_tail(log_dir: str, source: str, file: str | None = None, n: int = 500) -> list[dict]:
    """取某源最新/指定文件末尾 n 条归一化 entries。"""
    path = _resolve_file(log_dir, source, file)
    if path is None or not path.exists():
        return []
    return [normalize_line(ln, source) for ln in _tail_lines(path, n)]


def read_before(log_dir: str, source: str, file: str, before_time: str, limit: int = 500) -> list[dict]:
    """取早于 before_time 的最近 limit 条（往前翻页，时间游标）。

    流式扫描文件，仅保留最近 limit 条匹配，控制内存。返回按时间升序。
    limit<=0 约定为 0 条（issue #1296）：与 _tail_lines 的 n<=0 显式短路口径收敛，
    负 limit 不再经 deque(maxlen=-1) 抛 ValueError。
    """
    if limit <= 0:
        return []
    path = _resolve_file(log_dir, source, file)
    if path is None or not path.exists():
        return []
    matches: deque = deque(maxlen=limit)
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            entry = normalize_line(line, source)
            if entry["time"] and entry["time"] < before_time:
                matches.append(entry)
    return list(matches)
