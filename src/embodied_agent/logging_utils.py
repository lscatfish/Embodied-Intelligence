"""方法级日志装饰器：服务对象的每个公开方法调用记录 调用参数/结果/耗时/异常。

用法：
    class RobotService:
        def __init__(self, ..., logger=None):
            self._logger = logger   # AgentLogger | None，None 时零开销静默

        @logged("robot")                # info 级：业务方法，Web 默认可见
        async def pick_at(self, pose): ...

        @logged("vm", level="debug")    # debug 级：wire 收发，只进 .log 文件
        async def send_raw(self, cmd): ...

异常自动记录 `{method}_error`（error 级，Web 必上浮）。
仅支持 async 方法（本项目服务对象全部异步）。
"""

from __future__ import annotations

import functools
import time

MAX_LEN = 120


def _fmt_value(v) -> str:
    """单个值的摘要：位姿/视觉物体给关键字段，其余 repr 截断。"""
    if hasattr(v, "to_command_args"):  # RobotPose
        return f"({v.x:.4f},{v.y:.4f},{v.z:.4f})"
    if hasattr(v, "camera_x") or (hasattr(v, "x") and hasattr(v, "color")):  # VisionObject
        color = getattr(v, "color", "")
        return f"{type(v).__name__}({color} {v.x:.1f},{v.y:.1f})"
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
    """async 方法日志装饰器。self._logger 为 None 时直接透传（零开销）。"""

    def deco(fn):
        name = action or fn.__name__

        @functools.wraps(fn)
        async def wrapper(self, *args, **kwargs):
            logger = getattr(self, "_logger", None)
            if logger is None:
                return await fn(self, *args, **kwargs)
            logger.log(module, name, f"调用 {_fmt_args(args, kwargs)}", level=level)
            t0 = time.monotonic()
            try:
                result = await fn(self, *args, **kwargs)
            except Exception as exc:
                ms = (time.monotonic() - t0) * 1000
                logger.log(module, f"{name}_error", f"{type(exc).__name__}: {exc} ({ms:.0f}ms)", level="error")
                raise
            ms = (time.monotonic() - t0) * 1000
            logger.log(module, name, f"完成 → {_fmt_result(result)} ({ms:.0f}ms)", level=level)
            return result

        return wrapper

    return deco
