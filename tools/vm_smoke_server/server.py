"""TCP 服务端：VmSmokeServer + 请求处理器 + 协议格式化。"""

from __future__ import annotations

import socketserver
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

try:
    from .capture import capture_image, write_capture_image
    from .scene import COLORS, SCENES, Pose, Scene, normalize_color
except ImportError:
    from capture import capture_image, write_capture_image
    from scene import COLORS, SCENES, Pose, Scene, normalize_color

_CUSTOM_STAGED_CAP = 200
_MAX_UPLOAD_BYTES = 30 * 1024 * 1024


@dataclass(frozen=True)
class PoolImage:
    """自定义图像池 / 暂存区中的一张源图。waypoint 为回放池的点位归属（可空）。"""

    id: int
    name: str
    data: bytes
    waypoint: str | None = None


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


def _is_valid_stage_name(name: str) -> bool:
    """basename、无路径分隔/..、扩展名 jpg/jpeg（大小写不敏感）。"""
    if not name or name != Path(name).name or ".." in Path(name).parts:
        return False
    return Path(name).suffix.lower() in (".jpg", ".jpeg")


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
                    response, captured = self.server.perform_capture()
                    if captured is not None:
                        print(f"  拍照 -> {captured}", flush=True)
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
        self.image_pool: list[Path] = []
        self.pool_index = 0
        # 自定义模式状态（一次性队列）。字节只存内存，重启回退场景模式。
        self._pool_lock = threading.Lock()
        self.pool_source = "scene"
        self.custom_pool: list[PoolImage] = []
        self._staged: list[PoolImage] = []
        self._next_id = 0
        self._load_scene_pool()
        super().__init__(server_address, VmSmokeRequestHandler)

    # ---- 场景模式（无限循环，零破坏）----

    def _load_scene_pool(self) -> None:
        scene_dir = self._scene_image_base / self.current_scene
        if scene_dir.is_dir():
            self.image_pool = sorted(p for p in scene_dir.iterdir() if p.suffix.lower() in (".jpg", ".jpeg", ".png"))
        else:
            self.image_pool = []

    def switch_scene(self, scene_name: str) -> bool:
        """切回场景模式：清空自定义字节/顺序/指针，重载场景池。"""
        with self._pool_lock:
            if scene_name not in SCENES:
                return False
            self.current_scene = scene_name
            self.pool_source = "scene"
            self.custom_pool = []
            self._staged = []
            self.pool_index = 0
            self._load_scene_pool()
            return True

    # ---- CAPTURE（唯一出图入口；两模式推进时机不同）----

    def perform_capture(self) -> tuple[bytes, "Path | None"]:
        """返回 (响应字节, 已写图路径或 None)。capture_fail 与 exhausted 都回 FAILED、不写图。"""
        with self._pool_lock:
            if self.capture_fail:
                return b"FAILED;0;CAPTURE;\r\n", None
            if self.pool_source == "custom":
                # 自定义模式一次性队列：先读后推，首张发 custom_pool[0]。
                if self.pool_index < len(self.custom_pool):
                    data = self.custom_pool[self.pool_index].data
                    self.pool_index += 1
                    path = write_capture_image(self.image_dir, data)
                    return b"SUCCESS;0;CAPTURE;\r\n", path
                return b"FAILED;0;CAPTURE;\r\n", None  # exhausted
            # 场景模式无限循环：维持历史 quirk（先推后读，首张发 pool[1]）。
            self.pool_index += 1
            path = capture_image(self.image_dir, self.image_pool, self.pool_index)
            return b"SUCCESS;0;CAPTURE;\r\n", path

    # ---- 自定义模式配置方法（均在锁内完成；调用方锁外打印）----

    def stage_image(self, name: str, data: bytes) -> dict:
        """暂存一张 JPEG。校验 name（basename/jpg/jpeg）与 data（非空 + JPEG SOI）。满 200 抛错。"""
        with self._pool_lock:
            if not _is_valid_stage_name(name):
                raise ValueError("invalid name")
            if not data or not data.startswith(b"\xff\xd8\xff"):
                raise ValueError("not jpeg data")
            if len(self._staged) >= _CUSTOM_STAGED_CAP:
                raise ValueError("staged full")
            item = PoolImage(id=self._next_id, name=Path(name).name, data=data)
            self._next_id += 1
            self._staged.append(item)
            return {"id": item.id, "name": item.name}

    def commit_custom_pool(self) -> dict:
        """_staged 非空 → 按名升序成 custom_pool、切自定义模式、指针归 0、清 _staged。"""
        with self._pool_lock:
            if not self._staged:
                raise ValueError("empty staged")
            self.custom_pool = sorted(self._staged, key=lambda it: it.name)
            self.pool_source = "custom"
            self.pool_index = 0
            self._staged = []
            return {"total": len(self.custom_pool), "sent_count": 0, "next_index": 0}

    def commit_replay_pool(self, entries: list[tuple[str, "str | None", bytes]]) -> dict:
        """回放池装载（replay.load_replay_pool 专用）：entries 为 (文件名, 点位, 字节)，
        顺序即回放序（调用方已按时间线排好，这里不再排序）。"""
        with self._pool_lock:
            if not entries:
                raise ValueError("empty replay pool")
            self.custom_pool = [
                PoolImage(id=self._next_id + i, name=name, data=data, waypoint=waypoint)
                for i, (name, waypoint, data) in enumerate(entries)
            ]
            self._next_id += len(entries)
            self.pool_source = "custom"
            self.pool_index = 0
            self._staged = []
            # 锁内手工拼快照（custom_pool_state 会重入同一把锁）
            items = [
                {"id": it.id, "name": it.name, "state": "next" if i == 0 else "pending", "waypoint": it.waypoint}
                for i, it in enumerate(self.custom_pool)
            ]
            return {
                "source": "custom",
                "total": len(self.custom_pool),
                "sent_count": 0,
                "next_index": 0,
                "exhausted": False,
                "items": items,
            }

    def reorder_pending(self, order: list[int]) -> None:
        """order 必须是当前未发区(custom_pool[pool_index:]) id 的精确置换，否则抛错。

        已发送(锁定) / 未发(含下一张，可拖)。下一张尚未发送，属未发区，可重排。
        """
        with self._pool_lock:
            if self.pool_source != "custom":
                raise ValueError("not custom")
            unsent = self.custom_pool[self.pool_index :]
            unsent_ids = [it.id for it in unsent]
            if sorted(order) != sorted(unsent_ids):
                raise ValueError("not a permutation of unsent ids")
            by_id = {it.id: it for it in unsent}
            self.custom_pool[self.pool_index :] = [by_id[i] for i in order]

    def sort_pending(self, direction: str) -> None:
        """direction ∈ {asc,desc}：按名排未发区(custom_pool[pool_index:])，已发送不动。"""
        with self._pool_lock:
            if direction not in ("asc", "desc"):
                raise ValueError("bad direction")
            if self.pool_source != "custom":
                raise ValueError("not custom")
            reverse = direction == "desc"
            self.custom_pool[self.pool_index :] = sorted(
                self.custom_pool[self.pool_index :], key=lambda it: it.name, reverse=reverse
            )

    def reset_pointer(self) -> None:
        """指针拨回 0，全部图变回待发；仅自定义模式。"""
        with self._pool_lock:
            if self.pool_source == "custom":
                self.pool_index = 0

    def custom_pool_state(self) -> dict:
        """返回状态快照。scene 模式 total=len(image_pool)、其余字段 null/[]。"""
        with self._pool_lock:
            if self.pool_source != "custom":
                return {
                    "source": "scene",
                    "total": len(self.image_pool),
                    "sent_count": None,
                    "next_index": None,
                    "exhausted": False,
                    "items": [],
                }
            n = len(self.custom_pool)
            p = self.pool_index
            exhausted = p >= n
            items = []
            for i, it in enumerate(self.custom_pool):
                if i < p:
                    state = "sent"
                elif i == p:
                    state = "next"
                else:
                    state = "pending"
                items.append({"id": it.id, "name": it.name, "state": state, "waypoint": it.waypoint})
            return {
                "source": "custom",
                "total": n,
                "sent_count": p,
                "next_index": p if p < n else None,
                "exhausted": exhausted,
                "items": items,
            }

    def thumb_bytes(self, item_id: int) -> "bytes | None":
        """按 id 查自定义池图字节；找不到返回 None。"""
        with self._pool_lock:
            for it in self.custom_pool:
                if it.id == item_id:
                    return it.data
            return None

    # 暴露给 HTTP 层的上传上限常量（避免控制层硬编码）
    MAX_UPLOAD_BYTES = _MAX_UPLOAD_BYTES
