# SPDX-License-Identifier: Apache-2.0
"""统一日志抽象：LogSink 契约 + get_logger 零样板 + @logged 方法级装饰器。

分层：
- LogSink：最小日志契约（log(module, action, data, level)）。各进程在组合根注入自己的
  sink——agent 用 AgentLogger（JSONL + GUI fanout），语音进程用 loguru sink。
- get_logger(module)：返回绑定 module 名的 BoundLogger，模块级取用即可，无需往构造函数塞 logger。
- @logged：方法级调用/结果/耗时/异常日志。self._logger 为 None 时回退默认 sink（不再静默漏日志）；
  未配置默认 sink 时才 no-op（CLI/测试等无日志场景）。

分级策略只在 @logged 一处：业务方法 info（Web 可见）、wire 收发 debug（只进 .log）、
异常自动 `{method}_error`（error，Web 必上浮）。仅支持 async 方法。
"""

from __future__ import annotations

import functools
import time
from typing import Protocol, runtime_checkable

MAX_LEN = 120


# ─── 日志契约与默认 sink ───


@runtime_checkable
class LogSink(Protocol):
    """最小日志契约。实现者：AgentLogger（JSONL + GUI fanout）、语音进程 loguru sink 等。"""

    def log(self, module: str, action: str, data: str, level: str = "info") -> None: ...


_default_sink: LogSink | None = None


def set_default_sink(sink: LogSink | None) -> None:
    """设置进程默认日志 sink（组合根调用：cli serve / 语音进程入口）。"""
    global _default_sink
    _default_sink = sink


class BoundLogger:
    """绑定 module 名的日志记录器，委托默认 sink；无默认 sink 时 no-op。

    log 内部动态读取 _default_sink，故模块级提前取用的 logger 在组合根
    set_default_sink 之后也能正常记录（无时序陷阱）。
    """

    def __init__(self, module: str):
        self._module = module

    def log(self, action: str, data: str, level: str = "info") -> None:
        if _default_sink is not None:
            _default_sink.log(self._module, action, data, level)


class _BoundAdapter:
    """把注入的外部 logger（如 AgentLogger，签名 log(module, action, data, level)，
    即 LogSink 契约）适配成 module 绑定接口 log(action, data, level)，使 @logged 调用约定统一。"""

    def __init__(self, logger: LogSink, module: str):
        self._logger = logger
        self._module = module

    def log(self, action: str, data: str, level: str = "info") -> None:
        self._logger.log(self._module, action, data, level)


def get_logger(module: str) -> BoundLogger:
    """返回绑定 module 名的记录器（委托默认 sink；无 sink 时 no-op）。"""
    return BoundLogger(module)


class LoguruSink:
    """把 LogSink 契约适配到 loguru（语音进程组合根用）。

    loguru 已配置 JSONL 文件 sink（供前端日志查看器 tail），本 sink 让语音进程内
    经 get_logger/@logged 的日志也汇入同一 loguru 管道。
    """

    _LEVELS = {"debug": "DEBUG", "info": "INFO", "warning": "WARNING", "error": "ERROR"}

    def __init__(self, loguru_logger):
        self._loguru = loguru_logger

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        self._loguru.log(self._LEVELS.get(level, "INFO"), f"[{module}] {action}: {data}")


def _resolve_logger(obj, module: str):
    """解析 @logged 用的记录器，统一为 module 绑定接口 log(action, data, level)。

    优先用对象注入的 self._logger（包成适配器）；否则回退默认 sink（不再静默）。
    """
    injected = getattr(obj, "_logger", None)
    if injected is not None:
        return _BoundAdapter(injected, module)
    return get_logger(module)


# ─── 摘要格式化 ───


def _fmt_value(v) -> str:
    """单个值的摘要：位姿给坐标+四元数，目标/视觉物体给坐标+角度，其余 repr 截断。

    角度字段必须完整（issue #268：旧格式只打 xyz 或在角度前截断，
    整个补偿会话没有一条 yaw 指令落日志，排查全靠 runtime_config 反推）。
    """
    if hasattr(v, "to_command_args"):  # RobotPose
        return f"({v.x:.4f},{v.y:.4f},{v.z:.4f} q={v.qw:.4f},{v.qx:.4f},{v.qy:.4f},{v.qz:.4f})"
    if hasattr(v, "angle_deg") and hasattr(v, "capture_pose"):  # PickTarget
        return f"{type(v).__name__}({v.x:.4f},{v.y:.4f},{v.z:.4f} @{v.angle_deg:+.2f}°)"
    if hasattr(v, "camera_x") or (hasattr(v, "x") and hasattr(v, "color")):  # VisionObject
        color = getattr(v, "color", "")
        angle = getattr(v, "angle", 0.0)
        return f"{type(v).__name__}({color} {v.x:.4f},{v.y:.4f} @{angle:+.2f}°)"
    r = repr(v)
    return r if len(r) <= 60 else r[:57] + "..."


def _fmt_args(args: tuple, kwargs: dict) -> str:
    parts = [_fmt_value(a) for a in args]
    parts += [f"{k}={_fmt_value(v)}" for k, v in kwargs.items()]
    text = ", ".join(parts)
    return text if len(text) <= MAX_LEN else text[: MAX_LEN - 3] + "..."


def _fmt_result(result) -> str:
    text = _fmt_value(result)
    return text if len(text) <= MAX_LEN else text[: MAX_LEN - 3] + "..."


def logged(module: str, level: str = "info", action: str | None = None):
    """async 方法日志装饰器。self._logger 为 None 时回退默认 sink（不再静默）。

    保留参数约定：调用方传 ``logged=False`` 时本条调用完全静默（不打调用/结果/异常
    日志）——供被装饰方法暴露同名开关（如 ``RobotService.get_pose(*, logged=True)``，
    issue #424：调试页 250ms 高频轮询防刷屏走此开关，业务缺省保持打日志）。
    """

    def deco(fn):
        name = action or fn.__name__

        @functools.wraps(fn)
        async def wrapper(self, *args, **kwargs):
            if kwargs.get("logged") is False:
                return await fn(self, *args, **kwargs)
            logger = _resolve_logger(self, module)
            logger.log(name, f"调用 {_fmt_args(args, kwargs)}", level=level)
            t0 = time.monotonic()
            try:
                result = await fn(self, *args, **kwargs)
            except Exception as exc:
                ms = (time.monotonic() - t0) * 1000
                logger.log(f"{name}_error", f"{type(exc).__name__}: {exc} ({ms:.0f}ms)", level="error")
                raise
            ms = (time.monotonic() - t0) * 1000
            logger.log(name, f"完成 → {_fmt_result(result)} ({ms:.0f}ms)", level=level)
            return result

        return wrapper

    return deco
