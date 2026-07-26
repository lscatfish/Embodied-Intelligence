"""HTTP 场景控制页。"""

from __future__ import annotations

import json
import socketserver

try:
    from .scene import SCENES, SCENE_LABELS
    from .server import VmSmokeServer
except ImportError:
    from scene import SCENES, SCENE_LABELS
    from server import VmSmokeServer

_CONTROL_HTML = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>VM 冒烟服务 - 场景控制</title>
<style>
body{font-family:system-ui;max-width:600px;margin:40px auto;padding:0 16px}
h1{font-size:20px} .info{color:#666;margin:8px 0}
.scenes{display:flex;flex-wrap:wrap;gap:8px;margin:16px 0}
.scenes button{padding:10px 16px;font-size:14px;border:2px solid #d1d5db;border-radius:6px;cursor:pointer;background:#fff}
.scenes button.active{border-color:#2563eb;background:#eff6ff;font-weight:bold}
.scenes button:hover{border-color:#93c5fd}
.status{padding:12px;background:#f0fdf4;border-radius:6px;margin:12px 0}
</style></head><body>
<h1>VM 冒烟服务 - 场景控制</h1>
<div class="info">后端: <b>{backend}</b> | TCP: <b>{host}:{port}</b></div>
<div class="status">当前场景: <b id="current">{current}</b> ({current_label})<br>图像池: <span id="pool">{pool_count}</span> 张</div>
<div class="scenes" id="scenes"></div>
<script>
const scenes = {scenes_json};
const labels = {labels_json};
const current = "{current}";
const el = document.getElementById("scenes");
scenes.forEach(s => {{
  const btn = document.createElement("button");
  btn.textContent = labels[s];
  if (s === current) btn.className = "active";
  btn.onclick = async () => {{
    await fetch("/scene", {{method:"POST",headers:{{"Content-Type":"application/json"}},body:JSON.stringify({{scene:s}})}});
    location.reload();
  }};
  el.appendChild(btn);
}});
</script></body></html>"""


class ControlHTTPHandler(socketserver.StreamRequestHandler):
    """GET / 控制页，POST /scene 切换，GET /scene 查询。"""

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
                html = _CONTROL_HTML.format(
                    backend=vm_server.backend,
                    host=vm_server.server_address[0],
                    port=vm_server.server_address[1],
                    current=vm_server.current_scene,
                    current_label=SCENE_LABELS.get(vm_server.current_scene, ""),
                    pool_count=len(vm_server.image_pool),
                    scenes_json=json.dumps(list(SCENES)),
                    labels_json=json.dumps(SCENE_LABELS, ensure_ascii=False),
                )
                self._respond(200, html.encode("utf-8"), "text/html; charset=utf-8")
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
