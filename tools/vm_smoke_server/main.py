"""Stateful VisionMaster-compatible TCP server for controller smoke tests.

Wire protocol:
    request:  RED\r\n
    response: BRANCH;<count>;RED;(<x>;<y>;<angle>)...;\r\n
    request:  CAPTURE\r\n
    response: SUCCESS;0;CAPTURE;\r\n（并按 00_YYYYMMDDhhmmssXXXX.jpeg 命名写一张占位图到 --image-dir）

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
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping, Sequence

COLORS = ("RED", "ORANGE", "YELLOW", "GREEN", "BLUE", "PURPLE")
DEFAULT_HOST = "192.168.0.200"
DEFAULT_PORT = 8000
MAX_CAPTURE_IMAGES = 50  # 与真机 VM 的最大保存照片数一致

# 占位 jpeg（仅 SOI/EOI 标记）：照片池为空时兜底，只验证协议与文件生成
_STUB_JPEG = bytes.fromhex("ffd8ffd9")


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


def capture_image(image_dir: Path, pool: Sequence[Path], pool_index: int) -> Path:
    """按真机命名规则生成一张新照片，并维护保存上限（删最旧）。

    照片池非空时循环复制池内真实照片（托盘数据集），否则写占位图。
    命名：00_YYYYMMDDhhmmssXXXX.jpeg（XXXX 取微秒高四位，真机含义未约定）。
    """
    image_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    stamp = time.strftime("%Y%m%d%H%M%S", time.localtime(now))
    suffix = int((now - int(now)) * 1_000_000) // 100
    path = image_dir / f"00_{stamp}{suffix:04d}.jpeg"
    while path.exists():  # 快速连拍同名时递增后缀，避免覆盖
        suffix = (suffix + 1) % 10000
        path = image_dir / f"00_{stamp}{suffix:04d}.jpeg"
    if pool:
        path.write_bytes(pool[pool_index % len(pool)].read_bytes())
    else:
        path.write_bytes(_STUB_JPEG)
    images = sorted(image_dir.glob("00_*.jpeg"), key=lambda p: p.name)
    for old in images[:-MAX_CAPTURE_IMAGES]:
        old.unlink()
    return path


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

                if command == "CAPTURE":
                    valid = True
                    if self.server.capture_fail:
                        response = b"FAILED;0;CAPTURE;\r\n"
                    else:
                        self.server.pool_index += 1
                        path = capture_image(self.server.image_dir, self.server.image_pool,
                                             self.server.pool_index)
                        response = b"SUCCESS;0;CAPTURE;\r\n"
                        print(f"  拍照 -> {path}", flush=True)
                elif command in COLORS:
                    valid = True
                    if region == "tray":
                        poses = self.server.scene.tray_results(command)
                    else:
                        poses = self.server.scene.block_results(command)
                    response = format_response(command, poses)
                else:
                    valid = False
                    response = format_error(command)

            try:
                self.wfile.write(response)
                self.wfile.flush()
            except OSError:
                return

            if valid:
                if command != "CAPTURE":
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

    def __init__(self, server_address: tuple[str, int], scene: Scene, region: str,
                 image_dir: str = "./data/images", image_pool: str = "./data/image_pool",
                 capture_fail: bool = False):
        self.scene = scene
        self.region = region
        self.image_dir = Path(image_dir)
        self.capture_fail = capture_fail
        pool_dir = Path(image_pool)
        self.image_pool: list[Path] = (
            sorted(p for p in pool_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg"))
            if pool_dir.is_dir() else []
        )
        self.pool_index = 0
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
    parser.add_argument(
        "--image-dir",
        default="./data/images",
        help="CAPTURE 拍照保存目录（默认：./data/images，最大保存 50 张）",
    )
    parser.add_argument(
        "--image-pool",
        default="./data/image_pool",
        help="CAPTURE 照片池目录（默认：./data/image_pool，循环取真实照片；为空写占位图）",
    )
    parser.add_argument(
        "--capture-fail",
        action="store_true",
        help="模拟拍照失败：CAPTURE 一律回 FAILED",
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
    print(f"拍照目录：{args.image_dir}{'（模拟失败）' if args.capture_fail else ''}", flush=True)
    print("按 Ctrl+C 停止。", flush=True)

    try:
        with VmSmokeServer((args.host, args.port), scene, args.region,
                           image_dir=args.image_dir, image_pool=args.image_pool,
                           capture_fail=args.capture_fail) as server:
            server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务端已停止。", flush=True)
        return 0
    except OSError as exc:
        parser.error(f"无法监听 {args.host}:{args.port}：{exc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
