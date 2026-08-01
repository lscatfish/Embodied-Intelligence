"""aiohttp HTTP 控制页：REST API + 静态文件服务。"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from aiohttp import web

from .server import handle_command
from .state import ArmState

logger = logging.getLogger("aubo_smoke")

_STATIC_DIR = Path(__file__).resolve().parent / "static"


def _load_presets(path: str) -> dict[str, list[float]]:
    p = Path(path)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    return {}


def _save_presets(path: str, presets: dict[str, list[float]]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(presets, ensure_ascii=False, indent=2), encoding="utf-8")


def create_web_app(state: ArmState, presets_path: str) -> web.Application:
    app = web.Application()
    app["state"] = state
    app["presets_path"] = presets_path
    app["presets"] = _load_presets(presets_path)

    app.router.add_get("/", _handle_index)
    app.router.add_get("/api/pose", _handle_get_pose)
    app.router.add_post("/api/pose", _handle_set_pose)
    app.router.add_get("/api/io", _handle_get_io)
    app.router.add_post("/api/io", _handle_set_io)
    app.router.add_get("/api/presets", _handle_get_presets)
    app.router.add_post("/api/presets", _handle_set_preset)
    app.router.add_delete("/api/presets", _handle_delete_preset)
    app.router.add_post("/api/presets/apply", _handle_apply_preset)
    app.router.add_get("/api/config", _handle_get_config)
    app.router.add_post("/api/config", _handle_set_config)
    app.router.add_post("/api/command", _handle_command)
    app.router.add_get("/api/commands", _handle_get_commands)
    app.router.add_get("/api/connections", _handle_connections)
    return app


async def start_web_server(app: web.Application, host: str, port: int) -> web.AppRunner:
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host, port)
    await site.start()
    return runner


async def _handle_index(request: web.Request) -> web.Response:
    index = _STATIC_DIR / "index.html"
    if index.exists():
        text = await asyncio.to_thread(index.read_text, encoding="utf-8")
        return web.Response(text=text, content_type="text/html")
    return web.json_response({"error": "index.html not found"}, status=404)


async def _handle_get_pose(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    return web.json_response({"pose": state.pose})


async def _handle_set_pose(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    body = await request.json()
    pose = body.get("pose")
    if not isinstance(pose, list) or len(pose) != 7:
        return web.json_response({"error": "pose 需要 7 个数值 [x,y,z,qw,qx,qy,qz]"}, status=400)
    try:
        pose = [float(v) for v in pose]
    except (TypeError, ValueError):
        return web.json_response({"error": "pose 包含非数值"}, status=400)
    state.pose = pose
    return web.json_response({"ok": True})


async def _handle_get_io(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    return web.json_response({"suction": state.suction, "light": state.light})


async def _handle_set_io(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    body = await request.json()
    if "suction" in body:
        state.suction = bool(body["suction"])
    if "light" in body:
        state.light = bool(body["light"])
    return web.json_response({"ok": True})


async def _handle_get_presets(request: web.Request) -> web.Response:
    return web.json_response({"presets": request.app["presets"]})


async def _handle_set_preset(request: web.Request) -> web.Response:
    body = await request.json()
    name = body.get("name")
    pose = body.get("pose")
    if not name or not isinstance(pose, list) or len(pose) != 7:
        return web.json_response({"error": "需要 name 和 pose（7 个数值）"}, status=400)
    try:
        pose = [float(v) for v in pose]
    except (TypeError, ValueError):
        return web.json_response({"error": "pose 包含非数值"}, status=400)
    request.app["presets"][name] = pose
    await asyncio.to_thread(_save_presets, request.app["presets_path"], request.app["presets"])
    return web.json_response({"ok": True})


async def _handle_delete_preset(request: web.Request) -> web.Response:
    body = await request.json()
    name = body.get("name")
    if name not in request.app["presets"]:
        return web.json_response({"error": f"预设 '{name}' 不存在"}, status=404)
    del request.app["presets"][name]
    await asyncio.to_thread(_save_presets, request.app["presets_path"], request.app["presets"])
    return web.json_response({"ok": True})


async def _handle_apply_preset(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    body = await request.json()
    name = body.get("name")
    if name not in request.app["presets"]:
        return web.json_response({"error": f"预设 '{name}' 不存在"}, status=404)
    state.pose = list(request.app["presets"][name])
    return web.json_response({"ok": True, "pose": state.pose})


async def _handle_get_config(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    return web.json_response({"error_cmd": state.error_cmd, "latency": state.latency})


async def _handle_set_config(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    body = await request.json()
    if "error_cmd" in body:
        state.error_cmd = body["error_cmd"]
    if "latency" in body:
        state.latency = float(body["latency"])
    return web.json_response({"ok": True})


async def _handle_command(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    body = await request.json()
    command = body.get("command", "")
    response = handle_command(state, command)
    return web.json_response({"response": response})


async def _handle_get_commands(request: web.Request) -> web.Response:
    """GET /api/commands?limit=N&cmd=MOVEJ：指令环形日志查询（回放比对用）。"""
    state: ArmState = request.app["state"]
    entries = list(state.command_log)
    cmd_filter = request.query.get("cmd", "").strip().upper()
    if cmd_filter:
        entries = [e for e in entries if e["command"] == cmd_filter]
    limit = request.query.get("limit", "").strip()
    if limit.isdigit():
        entries = entries[-int(limit) :]
    return web.json_response({"commands": entries, "total": len(state.command_log)})


async def _handle_connections(request: web.Request) -> web.Response:
    state: ArmState = request.app["state"]
    return web.json_response({"count": state.connection_count})
