"""HTTP 场景控制页（静态文件 + JSON API）。"""

from __future__ import annotations

import json
import socketserver
from pathlib import Path

try:
    from .server import VmSmokeServer
except ImportError:
    from server import VmSmokeServer

_STATIC_DIR = Path(__file__).resolve().parent / "static"


class ControlHTTPHandler(socketserver.StreamRequestHandler):
    """GET / 返回 static/index.html，GET/POST /scene 查询/切换场景。"""

    def handle(self) -> None:
        try:
            request_line = self.rfile.readline().decode("ascii", errors="replace").strip()
            if not request_line:
                return
            parts = request_line.split(" ")
            method, path = parts[0], parts[1] if len(parts) > 1 else "/"

            content_length = 0
            while True:
                line = self.rfile.readline()
                if line in (b"\r\n", b"\n", b""):
                    break
                if line.lower().startswith(b"content-length:"):
                    content_length = int(line.split(b":")[1].strip())

            body = self.rfile.read(content_length) if content_length else b""
            vm_server: VmSmokeServer = self.server.vm_server  # type: ignore[attr-defined]

            if method == "GET" and path == "/scene":
                resp_body = json.dumps(
                    {"scene": vm_server.current_scene, "pool_count": len(vm_server.image_pool)}
                ).encode()
                self._respond(200, resp_body, "application/json")
            elif method == "POST" and path == "/scene":
                data = json.loads(body) if body else {}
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
            else:
                self._respond(404, b'{"error":"not found"}', "application/json")
        except Exception:
            pass

    def _respond(self, status: int, body: bytes, content_type: str) -> None:
        reason = {200: "OK", 400: "Bad Request", 404: "Not Found"}.get(status, "Error")
        header = f"HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        self.wfile.write(header.encode("ascii") + body)
        self.wfile.flush()


class ControlHTTPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address: tuple[str, int], vm_server: VmSmokeServer):
        self.vm_server = vm_server
        super().__init__(address, ControlHTTPHandler)
