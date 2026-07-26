"""TCP 服务端：VmSmokeServer + 请求处理器 + 协议格式化。"""

from __future__ import annotations

import socketserver
from pathlib import Path
from typing import Iterable

try:
    from .capture import capture_image
    from .scene import COLORS, SCENES, Pose, Scene, normalize_color
except ImportError:
    from capture import capture_image
    from scene import COLORS, SCENES, Pose, Scene, normalize_color


def format_response(color: str, poses: Iterable[Pose]) -> bytes:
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

                if command == "CAPTURE":
                    valid = True
                    if self.server.capture_fail:
                        response = b"FAILED;0;CAPTURE;\r\n"
                    else:
                        self.server.pool_index += 1
                        path = capture_image(self.server.image_dir, self.server.image_pool, self.server.pool_index)
                        response = b"SUCCESS;0;CAPTURE;\r\n"
                        print(f"  拍照 -> {path}", flush=True)
                elif command in COLORS:
                    if self.server.backend == "opencv":
                        valid = False
                        response = format_error(command)
                    else:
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

    def __init__(
        self,
        server_address: tuple[str, int],
        scene: Scene,
        region: str,
        image_dir: str = "./data/images",
        image_pool: str = "./data/image_pool",
        capture_fail: bool = False,
        backend: str = "vm",
        scene_image_base: str = "./data/smoke_images",
    ):
        self.scene = scene
        self.region = region
        self.backend = backend
        self.current_scene = region if region in SCENES else "source_area"
        self.image_dir = Path(image_dir)
        self.capture_fail = capture_fail
        self._scene_image_base = Path(scene_image_base)
        pool_dir = Path(image_pool)
        self._default_pool: list[Path] = (
            sorted(p for p in pool_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg")) if pool_dir.is_dir() else []
        )
        self.image_pool = self._default_pool
        self.pool_index = 0
        self._load_scene_pool()
        super().__init__(server_address, VmSmokeRequestHandler)

    def _load_scene_pool(self) -> None:
        scene_dir = self._scene_image_base / self.current_scene
        if scene_dir.is_dir():
            self.image_pool = sorted(p for p in scene_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg"))
        else:
            self.image_pool = self._default_pool

    def switch_scene(self, scene_name: str) -> bool:
        if scene_name not in SCENES:
            return False
        self.current_scene = scene_name
        self.pool_index = 0
        self._load_scene_pool()
        return True
