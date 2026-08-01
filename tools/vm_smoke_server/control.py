"""HTTP 场景控制页（静态文件 + JSON API）。"""

from __future__ import annotations

import json
import socketserver
from pathlib import Path
from urllib.parse import parse_qs

try:
    from .server import VmSmokeServer
except ImportError:
    from server import VmSmokeServer

_STATIC_DIR = Path(__file__).resolve().parent / "static"

_REASON = {
    200: "OK",
    400: "Bad Request",
    404: "Not Found",
    413: "Payload Too Large",
    500: "Internal Server Error",
}


class ControlHTTPHandler(socketserver.StreamRequestHandler):
    """GET / 静态页；GET/POST /scene 场景；/pool/* 自定义模式配置与状态。"""

    def handle(self) -> None:
        try:
            self._dispatch()
        except Exception:
            # 单层兜底：异常即回 500 并关连接，剩余交由 socketserver 框架。
            self._respond(500, b'{"error":"internal"}', "application/json")

    def _dispatch(self) -> None:
        request_line = self.rfile.readline().decode("ascii", errors="replace").strip()
        if not request_line:
            return
        parts = request_line.split(" ")
        method = parts[0]
        full_path = parts[1] if len(parts) > 1 else "/"
        path, _, query = full_path.partition("?")

        content_length = 0
        while True:
            line = self.rfile.readline()
            if line in (b"\r\n", b"\n", b""):
                break
            if line.lower().startswith(b"content-length:"):
                content_length = int(line.split(b":")[1].strip())

        vm_server: VmSmokeServer = self.server.vm_server  # type: ignore[attr-defined]

        if method == "GET" and path == "/scene":
            resp_body = json.dumps({"scene": vm_server.current_scene, "pool_count": len(vm_server.image_pool)}).encode()
            self._respond(200, resp_body, "application/json")
        elif method == "POST" and path == "/scene":
            data = json.loads(self._read_body(content_length)) if content_length else {}
            scene_name = data.get("scene", "")
            ok = vm_server.switch_scene(scene_name)
            if ok:
                print(f"  场景切换 -> {scene_name}（{len(vm_server.image_pool)} 张）", flush=True)
            resp_body = json.dumps({"ok": ok, "scene": vm_server.current_scene}).encode()
            self._respond(200 if ok else 400, resp_body, "application/json")
        elif method == "GET" and path == "/":
            html_file = _STATIC_DIR / "index.html"
            if html_file.exists():
                self._respond(200, html_file.read_bytes(), "text/html; charset=utf-8")
            else:
                self._respond(404, b'{"error":"index.html not found"}', "application/json")
        elif method == "GET" and path == "/pool":
            resp_body = json.dumps(vm_server.custom_pool_state()).encode()
            self._respond(200, resp_body, "application/json")
        elif method == "POST" and path == "/pool/image":
            self._handle_pool_image(vm_server, query, content_length)
        elif method == "POST" and path == "/pool/commit":
            self._handle_pool_commit(vm_server)
        elif method == "POST" and path == "/pool/reorder":
            self._handle_pool_reorder(vm_server, json.loads(self._read_body(content_length)) if content_length else {})
        elif method == "POST" and path == "/pool/sort":
            self._handle_pool_sort(vm_server, json.loads(self._read_body(content_length)) if content_length else {})
        elif method == "POST" and path == "/pool/reset":
            vm_server.reset_pointer()
            self._respond(200, b'{"ok":true}', "application/json")
        elif method == "POST" and path == "/pool/replay":
            self._handle_pool_replay(vm_server, json.loads(self._read_body(content_length)) if content_length else {})
        elif method == "GET" and path == "/pool/thumb":
            self._handle_pool_thumb(vm_server, query)
        else:
            self._respond(404, b'{"error":"not found"}', "application/json")

    def _read_body(self, content_length: int) -> bytes:
        return self.rfile.read(content_length) if content_length else b""

    def _handle_pool_image(self, vm_server: VmSmokeServer, query: str, content_length: int) -> None:
        if content_length > vm_server.MAX_UPLOAD_BYTES:
            self._respond(413, b'{"error":"payload too large"}', "application/json")
            return
        body = self._read_body(content_length)
        params = parse_qs(query)
        name = params.get("name", [None])[0]
        if not name:
            self._respond(400, b'{"error":"missing name"}', "application/json")
            return
        try:
            result = vm_server.stage_image(name, body)
        except ValueError as exc:
            self._respond(400, json.dumps({"error": str(exc)}).encode(), "application/json")
            return
        self._respond(200, json.dumps(result).encode(), "application/json")

    def _handle_pool_commit(self, vm_server: VmSmokeServer) -> None:
        try:
            state = vm_server.commit_custom_pool()
        except ValueError as exc:
            self._respond(400, json.dumps({"error": str(exc)}).encode(), "application/json")
            return
        print(f"  自定义池提交 -> {state['total']} 张", flush=True)
        self._respond(200, json.dumps(state).encode(), "application/json")

    def _handle_pool_reorder(self, vm_server: VmSmokeServer, data: dict) -> None:
        order = data.get("order", [])
        if not isinstance(order, list):
            self._respond(400, b'{"error":"order must be a list"}', "application/json")
            return
        try:
            vm_server.reorder_pending([int(x) for x in order])
        except (ValueError, TypeError) as exc:
            self._respond(400, json.dumps({"error": str(exc)}).encode(), "application/json")
            return
        self._respond(200, b'{"ok":true}', "application/json")

    def _handle_pool_sort(self, vm_server: VmSmokeServer, data: dict) -> None:
        direction = data.get("dir", "")
        try:
            vm_server.sort_pending(direction)
        except ValueError as exc:
            self._respond(400, json.dumps({"error": str(exc)}).encode(), "application/json")
            return
        self._respond(200, b'{"ok":true}', "application/json")

    def _handle_pool_replay(self, vm_server: VmSmokeServer, data: dict) -> None:
        """POST /pool/replay {"dataset_dir": "..."}：从管线测试集目录装载回放池。"""
        dataset_dir = data.get("dataset_dir", "")
        if not dataset_dir:
            self._respond(400, b'{"error":"missing dataset_dir"}', "application/json")
            return
        try:
            from .replay import load_replay_pool
        except ImportError:
            from replay import load_replay_pool
        try:
            state = load_replay_pool(vm_server, dataset_dir)
        except (FileNotFoundError, ValueError, KeyError) as exc:
            self._respond(400, json.dumps({"error": str(exc)}).encode(), "application/json")
            return
        print(f"  回放池装载 -> {state['total']} 张（{dataset_dir}）", flush=True)
        self._respond(200, json.dumps(state).encode(), "application/json")

    def _handle_pool_thumb(self, vm_server: VmSmokeServer, query: str) -> None:
        params = parse_qs(query)
        raw_id = params.get("id", [None])[0]
        try:
            item_id = int(raw_id) if raw_id is not None else None
        except (TypeError, ValueError):
            self._respond(400, b'{"error":"bad id"}', "application/json")
            return
        data = vm_server.thumb_bytes(item_id) if item_id is not None else None
        if data is None:
            self._respond(404, b'{"error":"not found"}', "application/json")
            return
        self._respond(200, data, "image/jpeg")

    def _respond(self, status: int, body: bytes, content_type: str) -> None:
        reason = _REASON.get(status, "Error")
        header = (
            f"HTTP/1.1 {status} {reason}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            f"Connection: close\r\n\r\n"
        )
        self.wfile.write(header.encode("ascii") + body)
        self.wfile.flush()


class ControlHTTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], vm_server: VmSmokeServer):
        self.vm_server = vm_server
        super().__init__(address, ControlHTTPHandler)
