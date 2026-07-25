"""Stateful fake AUBO TCP server (robot-side role) for offline debugging.

Wire protocol（与 robot_tcp_server.aubo / RobotClient 一致，LF 分隔一问一答）：
    request:  MOVEJ,x,y,z,qw,qx,qy,qz\\n   response: OK\\n
    request:  GETPOSE\\n                   response: POSE,x,y,z,qw,qx,qy,qz\\n
    error:    ERROR,<detail>\\n

状态化位姿：MOVEJ/MOVEL 把内部位姿设为目标值；MOVE_REL/DESCEND/ASCEND 平移；
ROTATE_REL 只打印不改姿态（调试场景不做四元数乘法）；HOME 回启动位姿；
GETPOSE 返回当前值——任务全流程（goto → get_pose → 检测 → 抓放 → 复测）
可离线跑出连贯的位姿序列。
"""

from __future__ import annotations

import argparse
import socketserver
import threading
import time
from dataclasses import dataclass, field

DEFAULT_HOST = "0.0.0.0"
DEFAULT_PORT = 8888
# 启动/原点默认位姿（与测试夹具一致：x=0.3, y=-0.2, z=0.15，四元数单位）
DEFAULT_POSE = (0.3, -0.2, 0.15, 1.0, 0.0, 0.0, 0.0)

_MOTION_COMMANDS = {"MOVEJ", "MOVEL", "MOVE_REL", "ROTATE_REL", "DESCEND", "ASCEND", "HOME"}


@dataclass
class ArmState:
    """机械臂状态（位姿 + 锁；所有连接共享，与真机单臂语义一致）。"""

    pose: list[float] = field(default_factory=lambda: list(DEFAULT_POSE))
    home: tuple[float, ...] = DEFAULT_POSE
    lock: threading.Lock = field(default_factory=threading.Lock)

    def format_pose(self) -> str:
        return "POSE," + ",".join(f"{v:.6f}" for v in self.pose)


def handle_command(state: ArmState, line: str, *, latency: float, error_cmd: str | None,
                   log) -> str:
    """处理一条命令，返回一行响应（不含 LF）。协议之外的输入回 ERROR。"""
    parts = line.strip().split(",")
    cmd = parts[0].strip().upper() if parts and parts[0].strip() else ""
    if not cmd:
        return "ERROR,EMPTY"

    if error_cmd is not None and cmd == error_cmd:
        log(f"  {cmd} -> ERROR,INJECTED（--error-cmd 注入）")
        return "ERROR,INJECTED"

    if cmd == "GETPOSE":
        with state.lock:
            response = state.format_pose()
        log(f"  GETPOSE -> {response}")
        return response

    if cmd not in _MOTION_COMMANDS | {"GRIP", "RELEASE", "LIGHT_ON", "LIGHT_OFF", "SPEED", "STOP"}:
        log(f"  {cmd} -> ERROR,UNKNOWN_CMD")
        return f"ERROR,UNKNOWN_CMD,{cmd}"

    try:
        args = [float(v) for v in parts[1:]]
    except ValueError:
        return f"ERROR,BAD_FORMAT,{line.strip()}"

    if latency > 0 and cmd in _MOTION_COMMANDS:
        time.sleep(latency)  # 模拟机械臂运动耗时

    with state.lock:
        if cmd in ("MOVEJ", "MOVEL"):
            if len(args) != 7:
                return f"ERROR,BAD_FORMAT,{line.strip()}"
            state.pose = list(args)
        elif cmd == "MOVE_REL":
            if len(args) != 3:
                return f"ERROR,BAD_FORMAT,{line.strip()}"
            state.pose[0] += args[0]
            state.pose[1] += args[1]
            state.pose[2] += args[2]
        elif cmd == "ROTATE_REL":
            log("  ROTATE_REL：仅确认，姿态不变（调试不做四元数乘法）")
        elif cmd == "DESCEND":
            if len(args) != 1:
                return f"ERROR,BAD_FORMAT,{line.strip()}"
            state.pose[2] -= args[0]
        elif cmd == "ASCEND":
            if len(args) != 1:
                return f"ERROR,BAD_FORMAT,{line.strip()}"
            state.pose[2] += args[0]
        elif cmd == "HOME":
            state.pose = list(state.home)
    log(f"  {cmd} -> OK（当前 x={state.pose[0]:.3f} y={state.pose[1]:.3f} z={state.pose[2]:.3f}）")
    return "OK"


class AuboSmokeRequestHandler(socketserver.StreamRequestHandler):
    """每条连接一个 handler；命令逐行处理。"""

    def handle(self) -> None:
        server: AuboSmokeServer = self.server  # type: ignore[assignment]
        peer = f"{self.client_address[0]}:{self.client_address[1]}"
        print(f"[{peer}] 已连接", flush=True)
        while True:
            try:
                raw = self.rfile.readline()
            except OSError:
                return
            if not raw:
                break
            line = raw.decode("ascii", errors="replace")
            response = handle_command(
                server.state, line,
                latency=server.latency, error_cmd=server.error_cmd,
                log=lambda msg: print(f"[{peer}]{msg}", flush=True),
            )
            try:
                self.wfile.write((response + "\n").encode("ascii"))
                self.wfile.flush()
            except OSError:
                return
        print(f"[{peer}] 断开", flush=True)


class AuboSmokeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], state: ArmState,
                 latency: float = 0.0, error_cmd: str | None = None):
        self.state = state
        self.latency = latency
        self.error_cmd = error_cmd
        super().__init__(server_address, AuboSmokeRequestHandler)


def _parse_pose(value: str) -> tuple[float, ...]:
    """解析 'x,y,z' 或全量 'x,y,z,qw,qx,qy,qz' 启动位姿。"""
    try:
        parts = tuple(float(v) for v in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"位姿格式错误：{value!r}（应为 x,y,z 或 x,y,z,qw,qx,qy,qz）") from exc
    if len(parts) == 3:
        return (*parts, 1.0, 0.0, 0.0, 0.0)
    if len(parts) == 7:
        return parts
    raise argparse.ArgumentTypeError(f"位姿需要 3 或 7 个分量，收到 {len(parts)} 个")


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="模拟 AUBO 机械臂的状态化 TCP 服务端（机器人侧角色），用于离线联调。")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"监听 IP（默认：{DEFAULT_HOST}）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"监听端口（默认：{DEFAULT_PORT}）")
    parser.add_argument(
        "--pose", type=_parse_pose, default=DEFAULT_POSE, metavar="X,Y,Z",
        help="启动/原点 位姿，'x,y,z' 或 'x,y,z,qw,qx,qy,qz'（默认：0.3,-0.2,0.15）",
    )
    parser.add_argument("--latency", type=float, default=0.0,
                        help="运动命令响应前 sleep 秒数，模拟机械臂运动耗时（默认：0）")
    parser.add_argument("--error-cmd", default=None, metavar="CMD",
                        help="ERROR 注入：指定命令（如 MOVEJ）恒回 ERROR,INJECTED")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_argument_parser().parse_args(argv)
    state = ArmState(pose=list(args.pose), home=args.pose)

    print("AUBO 冒烟测试模拟服务端（状态化位姿）", flush=True)
    print(f"监听：{args.host}:{args.port}", flush=True)
    print(f"启动位姿：{state.format_pose()}", flush=True)
    if args.latency > 0:
        print(f"运动延迟模拟：{args.latency}s/命令", flush=True)
    if args.error_cmd:
        print(f"ERROR 注入：{args.error_cmd} 恒回 ERROR,INJECTED", flush=True)
    print("按 Ctrl+C 停止。", flush=True)

    try:
        with AuboSmokeServer((args.host, args.port), state,
                             latency=args.latency, error_cmd=args.error_cmd) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务端已停止。", flush=True)
        return 0
    except OSError as exc:
        build_argument_parser().error(f"无法监听 {args.host}:{args.port}：{exc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
