"""asyncio TCP 服务端：LF 分隔一问一答，完整实现 robot_tcp_server.aubo 协议。"""

from __future__ import annotations

import asyncio
import logging
import time

from .state import ArmState, check_ik

logger = logging.getLogger("aubo_smoke")

_MOTION_COMMANDS = {"MOVEJ", "MOVEL", "MOVE_REL", "ROTATE_REL", "DESCEND", "ASCEND", "HOME"}
_IO_COMMANDS = {"GRIP", "RELEASE", "LIGHT_ON", "LIGHT_OFF"}
_OTHER_COMMANDS = {"SPEED", "GETPOSE", "GET_MOTION_PROFILES"}
_ALL_COMMANDS = _MOTION_COMMANDS | _IO_COMMANDS | _OTHER_COMMANDS
_SPEED_GEARS = {"VERY_SLOW", "SLOW", "MEDIUM", "FAST", "VERY_FAST"}
_MOTION_PROFILES = (
    ("VERY_SLOW", 0.05, 0.075, 0.025, 0.05),
    ("SLOW", 0.10, 0.15, 0.05, 0.10),
    ("MEDIUM", 0.20, 0.30, 0.10, 0.20),
    ("FAST", 0.40, 0.60, 0.20, 0.40),
    ("VERY_FAST", 0.80, 1.20, 0.40, 0.80),
)
_MOTION_ARG_COUNTS = {
    "MOVEJ": 7,
    "MOVEL": 7,
    "MOVE_REL": 3,
    "ROTATE_REL": 3,
    "DESCEND": 1,
    "ASCEND": 1,
    "HOME": 0,
}


def _parse_floats(parts: list[str]) -> list[float] | None:
    try:
        return [float(v) for v in parts]
    except ValueError:
        return None


def _motion_args_and_gear(cmd: str, parts: list[str]) -> tuple[list[str], str] | None:
    """拆出运动参数和可选挡位；旧格式默认 MEDIUM。"""
    expected = _MOTION_ARG_COUNTS[cmd]
    raw_args = parts[1:]
    if len(raw_args) == expected:
        return raw_args, "MEDIUM"
    if len(raw_args) != expected + 1:
        return None

    gear = raw_args[-1].strip().upper()
    if gear not in _SPEED_GEARS:
        raise ValueError("BAD_SPEED_GEAR")
    return raw_args[:-1], gear


def handle_command(state: ArmState, line: str) -> str:
    """处理一条命令，返回响应字符串（不含 LF）。"""
    parts = line.strip().split(",")
    cmd = parts[0].strip().upper() if parts and parts[0].strip() else ""

    if not cmd:
        return "ERROR,EMPTY"

    if state.error_cmd is not None and cmd == state.error_cmd:
        return "ERROR,INJECTED"

    if cmd not in _ALL_COMMANDS:
        return f"ERROR,UNKNOWN_CMD,{cmd}"

    if cmd in _MOTION_COMMANDS:
        try:
            motion = _motion_args_and_gear(cmd, parts)
        except ValueError:
            return "ERROR,BAD_SPEED_GEAR"
        if motion is None:
            return "ERROR,BAD_ARGS"
        motion_args, gear = motion
        parts = [cmd, *motion_args]
        state.speed_gear = gear

    if cmd == "GETPOSE":
        return state.format_pose()

    if cmd == "GET_MOTION_PROFILES":
        fields = ["MOTION_PROFILES"]
        for profile in _MOTION_PROFILES:
            fields.extend(str(value) for value in profile)
        return ",".join(fields)

    if cmd in ("MOVEJ", "MOVEL"):
        args = _parse_floats(parts[1:])
        if args is None or len(args) != 7:
            return "ERROR,BAD_ARGS"
        x, y, z, qw, qx, qy, qz = args
        if not check_ik(x, y, z):
            return "ERROR,IK_FAIL"
        state.set_pose(x, y, z, qw, qx, qy, qz)
        return "OK"

    if cmd == "MOVE_REL":
        args = _parse_floats(parts[1:])
        if args is None or len(args) != 3:
            return "ERROR,BAD_ARGS"
        nx, ny, nz = state.x + args[0], state.y + args[1], state.z + args[2]
        if not check_ik(nx, ny, nz):
            return "ERROR,IK_FAIL"
        state.translate(args[0], args[1], args[2])
        return "OK"

    if cmd == "ROTATE_REL":
        args = _parse_floats(parts[1:])
        if args is None or len(args) != 3:
            return "ERROR,BAD_ARGS"
        state.rotate_rel(args[0], args[1], args[2])
        return "OK"

    if cmd == "DESCEND":
        args = _parse_floats(parts[1:])
        if args is None or len(args) != 1:
            return "ERROR,BAD_ARGS"
        nz = state.z - args[0]
        if not check_ik(state.x, state.y, nz):
            return "ERROR,IK_FAIL"
        state.translate(0, 0, -args[0])
        return "OK"

    if cmd == "ASCEND":
        args = _parse_floats(parts[1:])
        if args is None or len(args) != 1:
            return "ERROR,BAD_ARGS"
        nz = state.z + args[0]
        if not check_ik(state.x, state.y, nz):
            return "ERROR,IK_FAIL"
        state.translate(0, 0, args[0])
        return "OK"

    if cmd == "HOME":
        state.go_home()
        return "OK"

    if cmd == "GRIP":
        state.suction = True
        return "OK"

    if cmd == "RELEASE":
        state.suction = False
        return "OK"

    if cmd == "LIGHT_ON":
        state.light = True
        return "OK"

    if cmd == "LIGHT_OFF":
        state.light = False
        return "OK"

    if cmd == "SPEED":
        args = _parse_floats(parts[1:])
        if args is None or len(args) != 1:
            return "ERROR,BAD_ARGS"
        state.speed = args[0]
        return "OK"

    return f"ERROR,UNKNOWN_CMD,{cmd}"


_active_writers: set[asyncio.StreamWriter] = set()


def close_all_clients() -> None:
    """强制关闭所有活跃的 TCP 客户端连接（用于服务端优雅退出）。"""
    for writer in list(_active_writers):
        writer.close()
    _active_writers.clear()


async def _handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, state: ArmState) -> None:
    peer = writer.get_extra_info("peername")
    state.connection_count += 1
    _active_writers.add(writer)
    logger.info("[%s:%s] 已连接（当前 %d 个连接）", peer[0], peer[1], state.connection_count)
    try:
        while True:
            raw = await reader.readline()
            if not raw:
                break
            line = raw.decode("ascii", errors="replace").rstrip("\r\n")

            if state.latency > 0:
                parts = line.strip().split(",")
                cmd = parts[0].strip().upper() if parts and parts[0].strip() else ""
                if cmd in _MOTION_COMMANDS:
                    await asyncio.sleep(state.latency)

            response = handle_command(state, line)
            logger.debug("[%s:%s] %s -> %s", peer[0], peer[1], line, response)
            cmd_name = line.strip().split(",", 1)[0].strip().upper()
            state.command_log.append({"time": time.time(), "command": cmd_name, "raw": line, "response": response})
            writer.write((response + "\n").encode("ascii"))
            await writer.drain()
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        pass
    finally:
        state.connection_count -= 1
        _active_writers.discard(writer)
        logger.info("[%s:%s] 断开（剩余 %d 个连接）", peer[0], peer[1], state.connection_count)
        writer.close()


async def start_tcp_server(state: ArmState, host: str = "0.0.0.0", port: int = 8888) -> asyncio.Server:
    """启动 TCP 服务端，返回 asyncio.Server 实例。"""

    async def _on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _handle_client(reader, writer, state)

    server = await asyncio.start_server(_on_connect, host, port)
    logger.info("TCP 冒烟服务端监听 %s:%d", host, port)
    return server
