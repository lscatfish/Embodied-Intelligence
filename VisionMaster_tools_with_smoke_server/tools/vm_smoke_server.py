"""Stateful VisionMaster-compatible TCP server for controller smoke tests.

Wire protocol:
    request:  RED\r\n
    response: BRANCH;<count>;RED;(<x>;<y>;<angle>)...;\r\n

The server is bound to one fixed region (``--region block`` or ``--region
tray``) chosen at startup, mirroring the physical rig: the arm moves between
the block and tray areas and the controller knows which area it is viewing,
while VisionMaster itself is region-agnostic and only reports same-color
blobs. Every color query returns that fixed region's results; start one
server per region you want to test.
"""

from __future__ import annotations

import argparse
import socketserver
from dataclasses import dataclass
from typing import Iterable, Mapping, Sequence


COLORS = ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE")
DEFAULT_HOST = "192.168.0.200"
DEFAULT_PORT = 8000


@dataclass(frozen=True)
class Pose:
    x: float
    y: float
    angle: float

    def as_fragment(self) -> str:
        return f"({self.x:.3f};{self.y:.3f};{self.angle:.3f})"


# These deterministic coordinates are smoke-test fixtures, not calibration data.
# Edit them if the controller test needs a different synthetic layout.
TRAY_POSES: Mapping[str, Pose] = {
    "RED": Pose(-15.530, -51.353, -0.348),
    "ORANGE": Pose(80.000, -50.000, 1.200),
    "YELLOW": Pose(175.000, -49.000, 2.000),
    "GREEN": Pose(270.000, -48.000, -1.000),
    "BLUE": Pose(365.000, -47.000, 3.000),
    "PURPLE": Pose(460.000, -46.000, -4.000),
}

BLOCK_POSES: Mapping[str, Pose] = {
    "RED": Pose(-47.437, -232.965, -9.174),
    "ORANGE": Pose(48.000, -231.000, 5.000),
    "YELLOW": Pose(144.000, -230.000, 12.000),
    "GREEN": Pose(240.000, -229.000, -7.000),
    "BLUE": Pose(336.000, -228.000, 18.000),
    "PURPLE": Pose(432.000, -227.000, -15.000),
}


class MoveSpecError(ValueError):
    """Raised when a BLOCK:TRAY startup move is invalid."""


def normalize_color(value: str) -> str:
    return value.strip().upper()


def parse_moves(specs: Iterable[str]) -> dict[str, str]:
    """Parse BLOCK_COLOR:TRAY_COLOR specifications."""
    moves: dict[str, str] = {}
    occupied_trays: set[str] = set()

    for raw_spec in specs:
        parts = raw_spec.split(":")
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            raise MoveSpecError(f"移行参数格式错误：{raw_spec!r}；应写成 BLOCK_COLOR:TRAY_COLOR")

        block_color = normalize_color(parts[0])
        tray_color = normalize_color(parts[1])

        if block_color not in COLORS:
            raise MoveSpecError(f"未知物块颜色：{block_color}")
        if tray_color not in COLORS:
            raise MoveSpecError(f"未知托盘颜色：{tray_color}")
        if block_color in moves:
            raise MoveSpecError(f"重复指定物块：{block_color}")
        if tray_color in occupied_trays:
            raise MoveSpecError(f"托盘被重复占用：{tray_color}")

        moves[block_color] = tray_color
        occupied_trays.add(tray_color)

    return moves


class Scene:
    """Immutable synthetic tray/block placement used by all connections."""

    def __init__(self, moves: Mapping[str, str]):
        self.moves = dict(moves)
        self._occupant_by_tray = {tray_color: block_color for block_color, tray_color in self.moves.items()}

    @staticmethod
    def _sorted(poses: Iterable[Pose]) -> tuple[Pose, ...]:
        return tuple(sorted(poses, key=lambda pose: (pose.x, pose.y)))

    def _moved_pose(self, block_color: str, tray_color: str) -> Pose:
        tray_pose = TRAY_POSES[tray_color]
        return Pose(
            x=tray_pose.x,
            y=tray_pose.y,
            angle=BLOCK_POSES[block_color].angle,
        )

    def tray_results(self, color: str) -> tuple[Pose, ...]:
        """Return visible targets of *color* in the tray-camera region."""
        color = normalize_color(color)
        poses: list[Pose] = []

        occupant = self._occupant_by_tray.get(color)
        if occupant is None:
            poses.append(TRAY_POSES[color])
        elif occupant == color:
            poses.append(self._moved_pose(color, color))
        # A different-color block physically covers this color's tray.

        destination = self.moves.get(color)
        if destination is not None and destination != color:
            poses.append(self._moved_pose(color, destination))

        return self._sorted(poses)

    def block_results(self, color: str) -> tuple[Pose, ...]:
        """Return visible targets of *color* in the block-camera region."""
        color = normalize_color(color)
        if color in self.moves:
            return ()
        return (BLOCK_POSES[color],)


def format_response(color: str, poses: Iterable[Pose]) -> bytes:
    """Build one exact VisionMaster-style ASCII response line."""
    color = normalize_color(color)
    sorted_poses = tuple(sorted(poses, key=lambda pose: (pose.x, pose.y)))
    points = "".join(pose.as_fragment() for pose in sorted_poses)
    if not points:
        return f"BRANCH;0;{color};;\r\n".encode("ascii")
    return f"BRANCH;{len(sorted_poses)};{color};{points};\r\n".encode("ascii")


def _safe_error_command(command: str) -> str:
    normalized = command.strip().upper()
    if not normalized:
        return "EMPTY"
    return "".join(
        character if character.isascii() and (character.isalnum() or character in "_-") else "?"
        for character in normalized
    )


def format_error(command: str) -> bytes:
    return f"ERROR;0;{_safe_error_command(command)};\r\n".encode("ascii")


class VmSmokeRequestHandler(socketserver.StreamRequestHandler):
    """Serve color queries for the single region fixed at startup."""

    def handle(self) -> None:
        region = self.server.region

        while True:
            try:
                raw_line = self.rfile.readline()
            except OSError:
                return

            if not raw_line:
                return

            if not raw_line.endswith(b"\r\n"):
                response = format_error("BAD_TERMINATOR")
                command = "BAD_TERMINATOR"
                valid = False
            else:
                try:
                    command = raw_line[:-2].decode("ascii").strip().upper()
                except UnicodeDecodeError:
                    command = "NON_ASCII"

                valid = command in COLORS
                if not valid:
                    response = format_error(command)
                else:
                    if region == "tray":
                        poses = self.server.scene.tray_results(command)
                    else:
                        poses = self.server.scene.block_results(command)
                    response = format_response(command, poses)

            try:
                self.wfile.write(response)
                self.wfile.flush()
            except OSError:
                return

            if valid:
                print(
                    f"[{self.client_address[0]}:{self.client_address[1]}] {region} {command} -> {len(poses)}",
                    flush=True,
                )
            else:
                print(
                    f"[{self.client_address[0]}:{self.client_address[1]}] ERROR {command}",
                    flush=True,
                )


class VmSmokeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], scene: Scene, region: str):
        self.scene = scene
        self.region = region
        super().__init__(server_address, VmSmokeRequestHandler)


def port_number(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("端口必须是整数") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口必须在 1 到 65535 之间")
    return port


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="模拟 VisionMaster 的有状态 TCP 服务端，用于总控冒烟测试。")
    parser.add_argument(
        "--host",
        default=DEFAULT_HOST,
        help=f"监听 IP（默认：{DEFAULT_HOST}）",
    )
    parser.add_argument(
        "--port",
        type=port_number,
        default=DEFAULT_PORT,
        help=f"监听端口（默认：{DEFAULT_PORT}）",
    )
    parser.add_argument(
        "--region",
        choices=("block", "tray"),
        required=True,
        help="本次服务固定观察的区域：block=物块区，tray=托盘区（对应机械臂当前所在区域）",
    )

    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("initial", help="初始模式：六个物块均未移动")
    moved = modes.add_parser("moved", help="移行模式：按物块:托盘指定已完成的移动")
    moved.add_argument(
        "moves",
        nargs="+",
        metavar="BLOCK:TRAY",
        help="例如 YELLOW:RED 表示黄色物块已移动到红色托盘",
    )
    return parser


def create_scene_from_args(args: argparse.Namespace) -> Scene:
    if args.mode == "initial":
        return Scene({})
    return Scene(parse_moves(args.moves))


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        scene = create_scene_from_args(args)
    except MoveSpecError as exc:
        parser.error(str(exc))

    print("VisionMaster 冒烟测试模拟服务端", flush=True)
    print(f"模式：{args.mode}；已移动物块数：{len(scene.moves)}", flush=True)
    for block_color, tray_color in scene.moves.items():
        print(f"  {block_color} 物块 -> {tray_color} 托盘", flush=True)
    print(f"监听：{args.host}:{args.port}", flush=True)
    print(f"本次固定观察：{'物块区' if args.region == 'block' else '托盘区'}。", flush=True)
    print("按 Ctrl+C 停止。", flush=True)

    try:
        with VmSmokeServer((args.host, args.port), scene, args.region) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务端已停止。", flush=True)
        return 0
    except OSError as exc:
        parser.error(f"无法监听 {args.host}:{args.port}：{exc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
