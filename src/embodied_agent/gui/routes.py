"""REST API 路由。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from embodied_agent.config import AppConfig
from embodied_agent.gui import env_file, host_info, log_reader
from embodied_agent.gui.eai_deploy import SERVICE_NAME, EaiBoxDeployer
from embodied_agent.gui.server import GuiServer


class ConfigUpdateRequest(BaseModel):
    data: dict


class WaypointCaptureRequest(BaseModel):
    name: str
    note: str = ""


class WaypointCreateRequest(BaseModel):
    name: str
    note: str = ""


class WaypointGotoRequest(BaseModel):
    name: str


class TextCommandRequest(BaseModel):
    text: str


class ZoneGotoRequest(BaseModel):
    key: str


class CalibDetectRequest(BaseModel):
    zone: str  # "source"（物块源区） | "target"（托盘区）
    color: str


class CalibCheckStartRequest(BaseModel):
    kind: str  # "pick"（上半校核） | "place"（下半校核）
    color: str


class EaiBoxRequest(BaseModel):
    ip: str
    user: str
    password: str


class EaiBoxEnvUpdateRequest(BaseModel):
    data: dict[str, str]


def _spawn_background(coro) -> None:
    """后台任务 + 异常回收（避免 "exception was never retrieved"）。"""
    task = asyncio.create_task(coro)
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)


# 拍照区（校核页展示）：key = WaypointManager 点位名
# 任务一与任务二的任务卡是不同的物理拍照位，点位不共用
ZONES = [
    {"key": "scene_obs", "label": "任务一拍照区"},
    {"key": "task_card_obs", "label": "任务二卡拍照区"},
    {"key": "source_area_obs", "label": "物块源拍照区"},
    {"key": "target_area_obs", "label": "托盘拍照区"},
]


def create_router(gui: GuiServer, config: AppConfig, calibration=None) -> APIRouter:
    """创建 REST API 路由。calibration：CalibrationService（固定偏移校核）。

    路由实例每次调用新建（不用模块级共享实例）：否则重复调用会残留旧
    gui/config 闭包，先注册的处理器遮蔽后注册的（测试间顺序污染的根因）。
    """
    router = APIRouter(prefix="/api")

    @router.get("/config")
    async def get_config():
        return config.to_groups()

    @router.post("/config")
    async def update_config(req: ConfigUpdateRequest):
        config.update(req.data)
        config.save()
        restart_required: list[str] = []
        if gui._orchestrator:
            # 热更新运行时：标量立即生效，连接参数变了自动重连；结构性参数提示重启
            restart_required = await gui._orchestrator.ctx.apply_config(set(req.data))
        return {"ok": True, "restart_required": restart_required}

    @router.get("/waypoints")
    async def get_waypoints():
        return gui.waypoints.list_all()

    @router.post("/waypoints/capture")
    async def capture_waypoint(req: WaypointCaptureRequest):
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = await gui._orchestrator.ctx.robot.get_pose()
        gui.waypoints.set(req.name, pose, req.note)
        gui.push_waypoint_update(req.name, {"x": pose.x, "y": pose.y, "z": pose.z})
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}}

    @router.post("/waypoints/create")
    async def create_waypoint(req: WaypointCreateRequest):
        gui.waypoints.create(req.name, req.note)
        return {"ok": True}

    @router.post("/waypoints/goto")
    async def goto_waypoint(req: WaypointGotoRequest):
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = gui.waypoints.get(req.name)
        if pose is None:
            raise HTTPException(status_code=404, detail=f"点位 {req.name} 不存在")
        await gui._orchestrator.ctx.robot.move_to(pose)
        return {"ok": True}

    @router.delete("/waypoints/{name}")
    async def delete_waypoint(name: str):
        gui.waypoints.delete(name)
        return {"ok": True}

    @router.post("/text_command")
    async def text_command(req: TextCommandRequest):
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        # 后台执行：意图判断 + 任务启动可能耗时较长，HTTP 立即返回
        _spawn_background(gui._orchestrator.handle_text_command(req.text))
        return {"ok": True}

    @router.post("/task/abort")
    async def abort_task():
        if gui._orchestrator:
            # 后台执行：停止流程含机器人复位与播报
            _spawn_background(gui._orchestrator.handle_stop())
        return {"ok": True}

    @router.post("/precheck")
    async def precheck():
        results = await gui._run_precheck()
        return {"items": results}

    @router.get("/speech/status")
    async def speech_status():
        return gui.speech_service.status()

    @router.post("/speech/start")
    async def speech_start():
        return gui.speech_service.start()

    @router.post("/speech/stop")
    async def speech_stop():
        return gui.speech_service.stop()

    @router.get("/images")
    async def list_images():
        img_dir = Path(config.image_dir)
        if not img_dir.exists():
            return []
        files = sorted(img_dir.glob("*.jpeg"), key=lambda p: p.name, reverse=True)
        return [f.name for f in files[:20]]

    @router.get("/images/{filename}")
    async def get_image(filename: str, request: Request):
        """按文件名返回图片。支持 ETag 条件请求（304），缓存正确性交给 HTTP 语义：

        浏览器每次带 If-None-Match 重新验证——内容没变回 304（几十字节），
        变了回 200 给新内容。不依赖文件名唯一性约定，覆写同名文件也能正确刷新。
        """
        img_path = Path(config.image_dir) / filename
        if not img_path.exists():
            raise HTTPException(status_code=404, detail="图片不存在")
        stat = img_path.stat()
        etag = f'"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304)
        # no-cache = 可缓存但每次都重新验证（配合 ETag 才能走 304）
        return FileResponse(img_path, headers={"ETag": etag, "Cache-Control": "no-cache"})

    @router.get("/health")
    async def health():
        return {"ok": True, "state": gui._orchestrator.state.value if gui._orchestrator else "idle"}

    # ─── 日志查看（历史读取 + 翻页） ───

    @router.get("/logs/files")
    async def list_logs(source: str | None = None):
        if source is not None and source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        return {"files": log_reader.list_log_files(config.log_dir, source)}

    @router.get("/logs/read")
    async def read_logs(source: str, file: str | None = None, tail: int = 500):
        if source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        return {"entries": log_reader.read_tail(config.log_dir, source, file, min(tail, 1000))}

    @router.get("/logs/read_before")
    async def read_logs_before(source: str, file: str, before_time: str, limit: int = 500):
        if source not in log_reader.SOURCE_PREFIXES:
            raise HTTPException(status_code=400, detail=f"unknown source: {source}")
        return {"entries": log_reader.read_before(config.log_dir, source, file, before_time, min(limit, 1000))}

    # ─── EAI_BOX 配置（PC 侧 .env 编辑器） ───

    @router.get("/eai_box/env")
    async def eai_box_env():
        """读取 bridge_dist/.env 当前内容。"""
        return {"ok": True, "data": env_file.read_bridge_env()}

    @router.post("/eai_box/env")
    async def eai_box_env_update(req: EaiBoxEnvUpdateRequest):
        """保存 bridge_dist/.env。"""
        try:
            env_file.update_bridge_env(req.data)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

    @router.get("/host/ips")
    async def host_ips():
        """返回本机候选 IP 列表，已按「优先有线/交换机」规则排序。"""
        return {"ok": True, "ips": host_info.get_host_ips()}

    # ─── 拍照区（校核页） ───

    @router.get("/zones")
    async def list_zones():
        """四个拍照区点位（含已存坐标）。"""
        all_wp = gui.waypoints.list_all()
        return {"zones": [{**z, "pose": all_wp.get(z["key"])} for z in ZONES]}

    @router.post("/zones/save")
    async def save_zone(req: ZoneGotoRequest):
        """把机器人当前位姿保存为该拍照区点位（覆盖）。"""
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = await gui._orchestrator.ctx.robot.get_pose()
        gui.waypoints.set(req.key, pose)
        gui.push_waypoint_update(req.key, {"x": pose.x, "y": pose.y, "z": pose.z})
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}}

    @router.post("/zones/goto")
    async def goto_zone(req: ZoneGotoRequest):
        """移动到指定拍照区点位。"""
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = gui.waypoints.get(req.key)
        if pose is None:
            raise HTTPException(status_code=404, detail=f"点位 {req.key} 不存在")
        await gui._orchestrator.ctx.robot.move_to(pose)
        return {"ok": True}

    # ─── 固定偏移校核 ───

    def _require_calibration():
        if calibration is None:
            raise HTTPException(status_code=503, detail="校核服务未启动")
        if not gui._orchestrator:
            raise HTTPException(status_code=503, detail="Agent 未启动")

    @router.post("/calibration/detect")
    async def calib_detect(req: CalibDetectRequest):
        """在当前拍照位识别指定颜色（不移动机器人），返回相机坐标 + 基坐标。"""
        _require_calibration()
        ctx = gui._orchestrator.ctx
        pose = await ctx.robot.get_pose()
        if req.zone == "source":
            objs = await ctx.vision.detect_blocks(req.color, pose)
        elif req.zone == "target":
            objs = await ctx.vision.detect_trays(req.color, pose)
        else:
            raise HTTPException(status_code=400, detail="zone 必须是 source 或 target")
        return {
            "objects": [
                {"x": o.x, "y": o.y, "angle": o.angle, "base": ctx.vision.base_position(o)}
                for o in objs
            ]
        }

    @router.post("/calibration/check/start")
    async def calib_check_start(req: CalibCheckStartRequest):
        """开始校核：识别目标 → 机械臂移动到理论位（之后人工微调，再保存样本）。"""
        _require_calibration()
        try:
            if req.kind == "pick":
                target = await calibration.start_pick_check(req.color)
            elif req.kind == "place":
                target = await calibration.start_place_check(req.color)
            else:
                raise HTTPException(status_code=400, detail="kind 必须是 pick 或 place")
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"ok": True, "theoretical": {"x": target.x, "y": target.y, "z": target.z}}

    @router.post("/calibration/sample")
    async def calib_sample():
        """保存校核样本（当前位姿 vs 理论位姿）。"""
        _require_calibration()
        try:
            sample = await calibration.save_sample()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "sample": sample}

    @router.get("/calibration/samples")
    async def calib_samples():
        _require_calibration()
        return {"samples": calibration.list_samples()}

    @router.delete("/calibration/samples/{sample_id}")
    async def calib_delete_sample(sample_id: int):
        _require_calibration()
        if not calibration.delete_sample(sample_id):
            raise HTTPException(status_code=404, detail=f"样本 {sample_id} 不存在")
        return {"ok": True}

    @router.get("/calibration/offset")
    async def calib_offset():
        """当前生效的固定偏移。"""
        _require_calibration()
        return {"offset": gui._orchestrator.ctx.transform.offset}

    @router.post("/calibration/apply")
    async def calib_apply():
        """计算平均偏移并生效（写 offset.json + 热更新解算）。"""
        _require_calibration()
        try:
            offset = calibration.apply_offset()
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "offset": offset}

    # ─── EAI_BOX SSH 部署（paramiko 密码认证） ───

    def _ssh_run(ip: str, user: str, password: str, command: str, timeout: float = 10.0) -> tuple[bool, str]:
        """通过 paramiko 执行 SSH 命令（密码认证，阻塞，需在线程中调用）。返回 (成功, 输出)。"""
        import paramiko

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                ip,
                username=user,
                password=password,
                timeout=timeout,
                allow_agent=False,
                look_for_keys=False,
            )
            _, stdout, stderr = client.exec_command(command, timeout=timeout)
            out = stdout.read().decode("utf-8", errors="replace")
            err = stderr.read().decode("utf-8", errors="replace")
            status = stdout.channel.recv_exit_status()
            return status == 0, (out + err).strip()
        finally:
            client.close()

    async def _ssh(ip: str, user: str, password: str, command: str, timeout: float = 10.0) -> tuple[bool, str]:
        """_ssh_run 的异步包装（在线程池中执行，避免阻塞事件循环）。"""
        import asyncio

        return await asyncio.to_thread(_ssh_run, ip, user, password, command, timeout)

    @router.post("/eai_box/test")
    async def eai_box_test(req: EaiBoxRequest):
        """测试 SSH 连接（密码认证）。"""
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, "echo ok", timeout=8)
            return {"ok": ok and "ok" in out, "msg": "连接成功" if ok else f"连接失败: {out}"}
        except Exception as exc:
            return {"ok": False, "msg": f"连接失败: {exc}"}

    @router.post("/eai_box/deploy")
    async def eai_box_deploy(req: EaiBoxRequest):
        """一键部署：传输 bridge_dist + setup.sh + systemd 服务 + 启动（systemd 常驻）。"""
        deployer = EaiBoxDeployer(req.ip, req.user, req.password)
        try:
            return await asyncio.to_thread(deployer.deploy)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"部署失败: {exc}", "steps": []}

    @router.post("/eai_box/start")
    async def eai_box_start(req: EaiBoxRequest):
        """启动 systemd 服务。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user start {SERVICE_NAME} && echo started"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=20)
            return {"ok": ok, "msg": "已启动" if ok else f"启动失败: {out}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"启动失败: {exc}"}

    @router.post("/eai_box/stop")
    async def eai_box_stop(req: EaiBoxRequest):
        """停止 systemd 服务。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user stop {SERVICE_NAME} && echo stopped"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=20)
            return {"ok": ok, "msg": "已停止" if ok else f"停止失败: {out}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"停止失败: {exc}"}

    @router.post("/eai_box/status")
    async def eai_box_status(req: EaiBoxRequest):
        """检查 systemd 服务状态。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user is-active {SERVICE_NAME}"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=10)
            running = out.strip() == "active"
            return {"ok": running, "msg": "运行中" if running else f"未运行({out.strip()})", "detail": out}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"检查失败: {exc}"}

    return router
