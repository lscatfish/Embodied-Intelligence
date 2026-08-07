"""机器人运动命令序列回放工具（针对机器人侧 Lua 的仿真复现）。

从 tests/data/packN_taskM/timeline.json 提取真实运行时的机械臂命令序列，
按时间顺序经 TCP 8888 发给虚拟机上运行的 robot_tcp_server.aubo（Lua 服务端，
机器人做服务端、本工具做客户端）。用于在无真机的虚拟机上复现、验证 Lua 端
对坐标命令的消费。

纯 stdlib 单文件实现：不 import src/，不引入项目依赖，可直接 python 运行。
（协议依据 src/embodied_agent/robot/client.py 与 robot_tcp_server.aubo。）

命令重建规则（与 RobotService 的取景/动作逻辑一致）：
- goto_waypoint → MOVEJ（关节插值），挡位来自 movej 事件（FAST）。
- go_home → MOVEJ home（实测日志未记其 movej 子事件，故在 go_home 调用处补发）。
- pick_at/place_at 内部段（movel 事件）：
  · movel → MOVEL hover（直线），挡位 MEDIUM
  · descend → DESCEND（SLOW）
  · grip/release → GRIP / RELEASE
  · ascend → ASCEND（MEDIUM）
- light_on/light_off → 拍照段光源开关，一并重放（保持顺序忠实）。
- movel 日志只记位置（4 位小数）与挡位，不记四元数；姿态按"当前所在区域最近的
  观测位姿态"重建（源区用 source_area_obs、目标区用 target_area_obs）。
- movej 位姿优先就近匹配 waypoints 取全精度（6 位小数）；无匹配退回日志 4 位。

默认只打印、不发送（--dry-run），联网发送需显式 --send。不设置 --delay 时按
时间线原始间隔（实时步进）；设置后按固定间隔逐条发送。
"""

from __future__ import annotations

import argparse
import json
import socket
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PORT = 8888

# 客户端级 wire 命令事件（@logged 记录的"调用"侧）
_IO_ACTIONS = {"grip", "release", "light_on", "light_off"}

_WAYPOINT_MATCH_TOLERANCE_M = 0.005  # movej 坐标就近匹配 waypoint 的欧氏距离容差


@dataclass(frozen=True)
class Pose:
    """位置（米）+ 姿态四元数 (qw,qx,qy,qz)。"""

    x: float
    y: float
    z: float
    qw: float
    qx: float
    qy: float
    qz: float

    def as_command(self) -> str:
        """x,y,z,qw,qx,qy,qz（与 Lua parse_pose_fields 对齐）。"""
        return f"{self.x:.6f},{self.y:.6f},{self.z:.6f},{self.qw:.6f},{self.qx:.6f},{self.qy:.6f},{self.qz:.6f}"

    @classmethod
    def from_waypoint(cls, wp: dict) -> "Pose":
        return cls(
            x=float(wp["x"]), y=float(wp["y"]), z=float(wp["z"]),
            qw=float(wp["qw"]), qx=float(wp["qx"]), qy=float(wp["qy"]), qz=float(wp["qz"]),
        )

    @classmethod
    def from_xyz(cls, x: float, y: float, z: float, ref: "Pose") -> "Pose":
        """用日志 xyz + 参考姿态重建完整位姿。"""
        return cls(x=x, y=y, z=z, qw=ref.qw, qx=ref.qx, qy=ref.qy, qz=ref.qz)


@dataclass
class WireCommand:
    """一条可直接发给 Lua 服务端的命令帧。"""

    raw: str
    src_idx: int  # timeline 事件下标（定位用）
    delay_s: float  # 相对上一条命令的间隔（秒）


@dataclass
class ReplayPlan:
    """一次回放的全部命令与元数据。"""

    timeline: Path
    commands: list[WireCommand] = field(default_factory=list)
    start_ts: str | None = None
    end_ts: str | None = None

    def summary(self) -> str:
        counts: dict[str, int] = {}
        for cmd in self.commands:
            counts[cmd.raw.split(",", 1)[0]] = counts.get(cmd.raw.split(",", 1)[0], 0) + 1
        parts = ", ".join(f"{k}×{v}" for k, v in sorted(counts.items()))
        return f"{self.timeline.name}: 共 {len(self.commands)} 条命令（{parts}）"


def _parse_ts(value: str) -> float | None:
    """ISO 时间戳 → epoch 秒（仅用于算命令间相对间隔）。"""
    try:
        return time.mktime(time.strptime(value.split(".")[0], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, AttributeError):
        return None


def _coord_in(text: str) -> tuple[float, float, float] | None:
    """从日志摘要提取 (x,y,z)：形如 '(-0.6709,0.0302,0.2790)'。"""
    start = text.find("(")
    end = text.find(")", start)
    if start == -1 or end == -1:
        return None
    fields = text[start + 1 : end].split(",")
    if len(fields) != 3:
        return None
    try:
        return tuple(float(f) for f in fields)  # type: ignore[return-value]
    except ValueError:
        return None


def _gear(text: str) -> str | None:
    """从日志载荷提取挡位名（引号对内的内容）。

    movej/movel 载荷形如 "调用 (-0.6709,0.0302,0.2790), 'MEDIUM'"；
    descend/ascend 载荷形如 "调用 0.05300000000000002, 'SLOW'"。
    取第一个引号之后到结束的挡位名。
    """
    idx = text.find("'")
    if idx == -1:
        return None
    gear = text[idx + 1 :].rstrip("'").strip()
    return gear if gear else None


def _distance(text: str) -> float | None:
    """从 '调用 0.05300000000000002, 'SLOW'' 提取下降/上升距离。"""
    head = text.split(",", 1)[0].strip()
    token = head.split()[-1]
    try:
        return float(token)
    except ValueError:
        return None


def _read_timeline(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _match_waypoint(xyz: tuple[float, float, float], waypoints: dict) -> Pose | None:
    """movej 坐标就近匹配 waypoint，命中返回全精度位姿。"""
    best: tuple[float, Pose] | None = None
    for wp in waypoints.values():
        pose = Pose.from_waypoint(wp)
        d = ((pose.x - xyz[0]) ** 2 + (pose.y - xyz[1]) ** 2 + (pose.z - xyz[2]) ** 2) ** 0.5
        if d <= _WAYPOINT_MATCH_TOLERANCE_M and (best is None or d < best[0]):
            best = (d, pose)
    return best[1] if best else None


def build_plan(timeline_path: Path, *, skip_io: bool = False) -> ReplayPlan:
    """解析 timeline.json，重建命令序列。

    skip_io=True 时跳过 GRIP/RELEASE/LIGHT_ON/LIGHT_OFF（虚拟环境无真实 IO 端口，
    写硬件 DO 会卡死；运动命令不受影响）。
    """
    doc = _read_timeline(timeline_path)
    waypoints = doc.get("waypoints", {})
    events = doc.get("events", [])
    plan = ReplayPlan(timeline=timeline_path, start_ts=doc.get("log_span", {}).get("start"))

    def wp_pose(name: str) -> Pose:
        if name not in waypoints:
            raise KeyError(f"timeline.waypoints 缺少 {name}")
        return Pose.from_waypoint(waypoints[name])

    try:
        source_obs = wp_pose("source_area_obs")
        target_obs = wp_pose("target_area_obs")
        home = wp_pose("home")
    except KeyError as exc:
        raise KeyError(f"timeline.waypoints 不完整（{exc}）：需要 home/source_area_obs/target_area_obs") from exc

    # 当前所在区域：pick_at 在源区、place_at 在目标区。
    # （不能用"最后 goto"判断——pick 前机器人会先去 target_area_obs 拍照检测托盘，
    #   那会让 pick 段错归目标区。movel 姿态按此重建。）
    current_zone = source_obs

    prev_ts: float | None = None

    def emit(raw: str, src_idx: int, ts: float | None) -> None:
        nonlocal prev_ts
        delay = 0.0
        if prev_ts is not None and ts is not None:
            delay = max(0.0, ts - prev_ts)
        plan.commands.append(WireCommand(raw=raw, src_idx=src_idx, delay_s=delay))
        prev_ts = ts

    for ev in events:
        module = ev.get("module")
        action = ev.get("action")
        data = str(ev.get("data", ""))
        ts = _parse_ts(ev.get("time"))
        if module != "robot" or not data.startswith("调用"):
            continue

        # 区域跟踪：pick_at → 源区，place_at → 目标区（movel 姿态据此重建）。
        # pick_at/place_at 本身不是 wire 命令（由 movel/descend/grip/release/ascend 表达）。
        if action == "pick_at":
            current_zone = source_obs
            continue
        if action == "place_at":
            current_zone = target_obs
            continue

        if action == "goto_waypoint":
            # 不发（其 wire 命令由 movej 事件表达）
            continue
        if action == "go_home":
            # go_home 的 movej 子事件未被日志记录，在此补发 home MOVEJ。
            # go_home 有两个"调用"事件（`调用` + `调用 'FAST'`），只补发一次。
            if "'" not in data:
                continue
            emit(f"MOVEJ,{home.as_command()},FAST", ev.get("idx", 0), ts)
            continue
        if action == "movej":
            xyz = _coord_in(data)
            if xyz is None:
                continue
            pose = _match_waypoint(xyz, waypoints) or Pose.from_xyz(*xyz, ref=current_zone)
            emit(f"MOVEJ,{pose.as_command()},{_gear(data) or 'FAST'}", ev.get("idx", 0), ts)
            continue
        if action == "movel":
            xyz = _coord_in(data)
            if xyz is None:
                continue
            pose = Pose.from_xyz(*xyz, ref=current_zone)
            emit(f"MOVEL,{pose.as_command()},{_gear(data) or 'MEDIUM'}", ev.get("idx", 0), ts)
            continue
        if action in ("descend", "ascend"):
            dist = _distance(data)
            if dist is None:
                continue
            cmd = "DESCEND" if action == "descend" else "ASCEND"
            emit(f"{cmd},{dist},{_gear(data) or 'MEDIUM'}", ev.get("idx", 0), ts)
            continue
        if action in _IO_ACTIONS:
            if not skip_io:
                emit(action.upper(), ev.get("idx", 0), ts)
            continue

    plan.end_ts = doc.get("log_span", {}).get("end")
    return plan


def _connect(host: str, port: int) -> socket.socket:
    sock = socket.create_connection((host, port), timeout=30.0)
    sock.settimeout(30.0)
    return sock


def _send_one(sock: socket.socket, cmd: str) -> str:
    sock.sendall((cmd + "\n").encode("utf-8"))
    buf = b""
    while not buf.endswith(b"\n"):
        chunk = sock.recv(4096)
        if not chunk:
            raise ConnectionError("Lua 服务端连接已关闭")
        buf += chunk
    return buf.decode("utf-8", errors="replace").strip()


def run(plan: ReplayPlan, host: str, port: int, send: bool, delay: float | None) -> None:
    """按计划执行回放。send=False 只打印。"""
    print(f"回放计划: {plan.summary()}")
    sock = None
    if send:
        print(f"连接 {host}:{port} ...")
        sock = _connect(host, port)
        print(f"已连接 {host}:{port}（对端 = Lua robot_tcp_server.aubo 或等价服务端）")

    total = len(plan.commands)
    try:
        for i, cmd in enumerate(plan.commands):
            if send and i > 0:
                time.sleep(delay if delay is not None else cmd.delay_s)
            if send:
                resp = _send_one(sock, cmd.raw)
                status = "OK" if resp == "OK" else f"非OK: {resp}"
                print(f"[{i + 1}/{total}] src#{cmd.src_idx} 发送 {cmd.raw!r} → {status}")
            else:
                print(f"[{i + 1}/{total}] src#{cmd.src_idx} {cmd.raw}")
    finally:
        if sock is not None:
            sock.close()
            print("连接已关闭")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="把 timeline.json 记录的机械臂命令序列重放给 Lua robot_tcp_server.aubo（仿真复现）。"
    )
    parser.add_argument("timeline", type=Path, help="tests/data/<pack>_<task>/timeline.json 路径")
    parser.add_argument("--host", default="127.0.0.1", help="Lua 服务端地址（虚拟机 IP）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Lua 服务端端口（默认 8888）")
    parser.add_argument("--send", action="store_true", help="联网发送（默认 dry-run 只打印）")
    parser.add_argument("--delay", type=float, default=None, help="固定命令间隔秒（默认按时间线原始间隔步进）")
    parser.add_argument("--skip-io", action="store_true", help="跳过 IO 命令（GRIP/RELEASE/LIGHT_ON/LIGHT_OFF；虚拟环境无真实 IO 端口）")
    args = parser.parse_args(argv)

    if not args.timeline.exists():
        print(f"错误: timeline 不存在: {args.timeline}", file=sys.stderr)
        return 2
    try:
        plan = build_plan(args.timeline, skip_io=args.skip_io)
    except (KeyError, ValueError, json.JSONDecodeError) as exc:
        print(f"错误: 解析 timeline 失败: {exc}", file=sys.stderr)
        return 2

    run(plan, args.host, args.port, args.send, args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
