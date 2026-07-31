"""REST API 路由。"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel

from embodied_agent.agent.tasks.color_recognition_debug import DebugSessionError, DebugSessionPrecheckError
from embodied_agent.config import AppConfig
from embodied_agent.gui import log_reader
from embodied_agent.gui.ops import env_file, host_info, speech_env
from embodied_agent.gui.ops.ai_box_deploy import SERVICE_NAME as DIST_SERVICE_NAME
from embodied_agent.gui.ops.ai_box_deploy import AiBoxDistDeployer
from embodied_agent.gui.ops.eai_deploy import SERVICE_NAME, EaiBoxDeployer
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


class WaypointNoteRequest(BaseModel):
    name: str
    note: str


class CalibDetectRequest(BaseModel):
    color: str
    waypoint: str | None = None  # 新入参：拍照点位 key（优先）
    layer: str | None = None  # 标定层名（缺省 = 该点位默认层）
    zone: str | None = None  # 旧入参（兼容一个版本周期）：source→物块源区 / target→托盘区


class CalibCheckStartRequest(BaseModel):
    kind: str  # "pick"（上半校核） | "place"（下半校核）
    color: str


class EaiBoxRequest(BaseModel):
    ip: str
    user: str
    password: str


class AiBoxDistDeployRequest(BaseModel):
    ip: str
    user: str
    password: str
    pc_host: str | None = None
    pc_port: int = 8766
    model_paths: dict[str, str] | None = None


class EaiBoxEnvUpdateRequest(BaseModel):
    data: dict[str, str]


class SpeechEnvUpdateRequest(BaseModel):
    wakeup_engine: str


class HomographyStartRequest(BaseModel):
    waypoint: str
    layer_name: str = "default"
    height: float  # 标定平面 Z（米），必填——逼着现场落实"标定平面=物块顶面高度"
    force: bool = False  # 放弃进行中的会话强制重开


class HomographyDefaultLayerRequest(BaseModel):
    waypoint: str
    layer: str


class HomographyNudgeRequest(BaseModel):
    dz: float  # Z 微调量（米），如 ±0.001 / ±0.005


class HomographyCollectRequest(BaseModel):
    color: str = "RED"


class ColorCaptureRequest(BaseModel):
    waypoint: str  # 观察位（须已示教）


class ColorSampleRequest(BaseModel):
    waypoint: str
    color: str  # 中文（红）或英文（RED），六色之一
    image_filename: str  # capture 返回的文件名（防止与新照片竞态）
    corners_px: list[tuple[float, float]] | None = None  # 点选候选框：四角像素
    rect: tuple[int, int, int, int] | None = None  # 手动框选：(x, y, w, h)


class ColorSampleDeleteRequest(BaseModel):
    waypoint: str
    color: str
    index: int


class ColorRecognitionStepRequest(BaseModel):
    block_color: str
    target_color: str


class ColorRecognitionSessionRequest(BaseModel):
    steps: list[ColorRecognitionStepRequest]
    scene_reset_confirmed: bool


def _spawn_background(coro) -> None:
    """后台任务 + 异常回收（避免 "exception was never retrieved"）。"""
    task = asyncio.create_task(coro)
    task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)


# 拍照区（校核页展示）：key = WaypointManager 点位名
# 显示名统一从点位 note 读取（中文名单一来源），此处只保留角色定义（哪些 key 是拍照区）
# 任务一与任务二的任务卡是不同的物理拍照位，点位不共用
ZONE_KEYS = ["scene_obs", "task_card_obs", "source_area_obs", "target_area_obs"]
# 需要九点标定（OpenCV 像素→世界坐标解算）的拍照区——"哪些区要标定"的单一事实来源。
# 任务一场景拍照位 / 任务二卡拍照位拍照后交大模型识图（analyze_scene / parse_assembly），
# 不做坐标解算，只需保存机器人位姿，无需标定。
CALIB_ZONE_KEYS = {"source_area_obs", "target_area_obs"}


def create_router(
    gui: GuiServer,
    config: AppConfig,
    calibration=None,
    *,
    homography_dir: str | None = None,
    robot=None,
    image_dir: str | None = None,
) -> APIRouter:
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
        changed = {k for k, v in req.data.items() if str(getattr(config, k, None)) != str(v)}
        config.update(req.data)
        config.save()
        restart_required = await gui.apply_config(changed)
        # 保存不拦矛盾组合，但带 warnings（如 z_lower_m 高过抓放最低点，issue #87）
        return {"ok": True, "restart_required": restart_required, "warnings": config.soft_limit_warnings()}

    @router.get("/waypoints")
    async def get_waypoints():
        return gui.waypoints.list_all()

    @router.post("/waypoints/capture")
    async def capture_waypoint(req: WaypointCaptureRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = await gui.robot_get_pose()
        gui.waypoints.set(req.name, pose, req.note)
        gui.push_waypoint_update(req.name, {"x": pose.x, "y": pose.y, "z": pose.z})
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}}

    @router.post("/waypoints/create")
    async def create_waypoint(req: WaypointCreateRequest):
        gui.waypoints.create(req.name, req.note)
        return {"ok": True}

    @router.post("/waypoints/goto")
    async def goto_waypoint(req: WaypointGotoRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = gui.waypoints.get(req.name)
        if pose is None:
            raise HTTPException(status_code=404, detail=f"点位 {req.name} 不存在")
        await gui.robot_move_to(pose)
        return {"ok": True}

    @router.delete("/waypoints/{name}")
    async def delete_waypoint(name: str):
        try:
            gui.waypoints.delete(name)
        except KeyError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True}

    @router.post("/waypoints/note")
    async def update_waypoint_note(req: WaypointNoteRequest):
        """点位改名（note = 中文显示名，点位与校核页可编辑）。"""
        try:
            gui.waypoints.update_note(req.name, req.note)
        except KeyError:
            raise HTTPException(status_code=404, detail=f"点位 {req.name} 不存在") from None
        return {"ok": True}

    @router.post("/text_command")
    async def text_command(req: TextCommandRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        _spawn_background(gui.handle_text_command(req.text))
        return {"ok": True}

    @router.post("/task/abort")
    async def abort_task():
        if gui.agent_running:
            _spawn_background(gui.handle_stop())
        return {"ok": True}

    @router.get("/color-recognition/session")
    async def color_recognition_session():
        return gui.get_color_recognition_debug_session()

    @router.post("/color-recognition/session")
    async def color_recognition_session_create(req: ColorRecognitionSessionRequest):
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        try:
            return await gui.create_color_recognition_debug_session(
                [step.model_dump() for step in req.steps],
                scene_reset_confirmed=req.scene_reset_confirmed,
            )
        except DebugSessionPrecheckError as exc:
            raise HTTPException(
                status_code=412,
                detail={"reason": exc.reason, "message": str(exc), "items": exc.items},
            ) from exc
        except DebugSessionError as exc:
            status = 409 if exc.reason in {"session_active", "task_busy"} else 400
            raise HTTPException(
                status_code=status,
                detail={"reason": exc.reason, "message": str(exc)},
            ) from exc

    @router.post("/color-recognition/session/next")
    async def color_recognition_session_next():
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        try:
            return await gui.run_next_color_recognition_debug_step()
        except DebugSessionError as exc:
            raise HTTPException(
                status_code=409,
                detail={"reason": exc.reason, "message": str(exc)},
            ) from exc

    @router.post("/precheck")
    async def precheck():
        results = await gui._run_precheck()
        return {"items": results}

    @router.get("/service_status")
    async def service_status():
        """App 头部状态条：五项服务聚合（短缓存，可 5s 轮询）。"""
        return {"items": await gui.get_service_status()}

    @router.get("/speech/status")
    async def speech_status():
        """语音服务状态。

        distributed 模式：返回 AI 盒子 TCP 连接状态（盒子主动连 PC）。
        local 模式：返回 PC 本地语音服务的运行状态（可启停）。
        """
        if config.speech_mode == "distributed":
            # 分布式模式：语音在盒子上，PC 只看盒子是否已连接
            orch = gui._orchestrator
            if orch and orch.ctx.speech.is_connected:
                return {
                    "ok": True,
                    "running": True,
                    "reachable": True,
                    "ready": True,
                    "url": "AI 盒子",
                    "msg": "AI 盒子已连接",
                }
            return {
                "ok": False,
                "running": False,
                "reachable": False,
                "ready": False,
                "url": "AI 盒子",
                "msg": "等待 AI 盒子连接",
            }
        # 本地模式：查 PC 语音服务进程状态
        return await asyncio.to_thread(gui.speech_service.status)

    @router.post("/speech/start")
    async def speech_start():
        """启动语音服务。

        distributed 模式：语音在盒子上，PC 端无需启动（返回提示）。
        local 模式：启动 PC 本地语音服务进程。
        """
        if config.speech_mode == "distributed":
            return {"ok": False, "msg": "分布式模式下语音在 AI 盒子上运行，无需在 PC 端启动"}
        # start 含 ≤30s 端口轮询 + 子进程启动，必须卸载到工作线程
        return await asyncio.to_thread(gui.speech_service.start)

    @router.post("/speech/stop")
    async def speech_stop():
        """停止语音服务。

        distributed 模式：语音在盒子上，PC 端无法停止（返回提示）。
        local 模式：停止 PC 本地语音服务进程。
        """
        if config.speech_mode == "distributed":
            return {"ok": False, "msg": "分布式模式下语音在 AI 盒子上运行，请在盒子上停止"}
        # stop 含 subprocess（netstat/taskkill）杀进程树，卸载到工作线程
        return await asyncio.to_thread(gui.speech_service.stop)

    @router.get("/speech/env")
    async def speech_env_get():
        """读取根 .env 的唤醒引擎配置 + 两种引擎的模型就绪状态。"""
        return {
            "ok": True,
            "wakeup_engine": speech_env.read_wakeup_engine(),
            "readiness": speech_env.engine_readiness(),
        }

    @router.post("/speech/env")
    async def speech_env_update(req: SpeechEnvUpdateRequest):
        """保存唤醒引擎到根 .env（重启语音服务后生效）。"""
        try:
            speech_env.update_wakeup_engine(req.wakeup_engine)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True}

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
        return {"ok": True, "state": gui.get_state()}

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

    @router.get("/distributed/status")
    async def distributed_status():
        """分布式语音服务状态详情。"""
        if config.speech_mode != "distributed":
            return {"ok": True, "mode": "local", "box_connected": False, "msg": "非分布式模式"}
        orch = gui._orchestrator
        box_connected = bool(orch and orch.ctx.speech.is_connected)
        return {
            "ok": True,
            "mode": "distributed",
            "listen_host": config.distributed_listen_host,
            "listen_port": config.distributed_listen_port,
            "box_connected": box_connected,
            "msg": "AI 盒子已连接" if box_connected else "等待 AI 盒子连接",
        }

    # ─── 拍照区（校核页） ───

    @router.get("/zones")
    async def list_zones():
        """四个拍照区点位（含已存坐标与是否需标定）。label 从点位 note 读取（中文名单一来源）。"""
        all_wp = gui.waypoints.list_all()
        return {
            "zones": [
                {
                    "key": key,
                    "label": (all_wp.get(key) or {}).get("note") or key,
                    "pose": all_wp.get(key),
                    "needs_calibration": key in CALIB_ZONE_KEYS,
                }
                for key in ZONE_KEYS
            ]
        }

    @router.post("/zones/save")
    async def save_zone(req: ZoneGotoRequest):
        """把机器人当前位姿保存为该拍照区点位（覆盖）。"""
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = await gui.robot_get_pose()
        gui.waypoints.set(req.key, pose)
        gui.push_waypoint_update(req.key, {"x": pose.x, "y": pose.y, "z": pose.z})
        return {"ok": True, "pose": {"x": pose.x, "y": pose.y, "z": pose.z}}

    @router.post("/zones/goto")
    async def goto_zone(req: ZoneGotoRequest):
        """移动到指定拍照区点位。"""
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        pose = gui.waypoints.get(req.key)
        if pose is None:
            raise HTTPException(status_code=404, detail=f"点位 {req.key} 不存在")
        await gui.robot_move_to(pose)
        return {"ok": True}

    # ─── 固定偏移校核 ───

    def _require_calibration():
        if calibration is None:
            raise HTTPException(status_code=503, detail="校核服务未启动")
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")

    @router.post("/calibration/detect")
    async def calib_detect(req: CalibDetectRequest):
        """在当前拍照位识别指定颜色（不移动机器人），返回相机坐标 + 基坐标。

        入参：waypoint（点位 key）+ 可选 layer + color；兼容旧入参 zone（source/target）。
        托盘拍照区走 detect_trays，其余拍照区走 detect_blocks。
        """
        _require_calibration()
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        waypoint = req.waypoint
        if waypoint is None:
            if req.zone == "source":
                waypoint = "source_area_obs"
            elif req.zone == "target":
                waypoint = "target_area_obs"
        if waypoint is None:
            raise HTTPException(status_code=400, detail="waypoint 必填（或兼容入参 zone: source|target）")

        ctx = gui.get_context()
        from embodied_agent.robot.client import RobotCommandError

        try:
            pose = await ctx.robot.get_pose()
        except (ConnectionError, RobotCommandError) as exc:
            raise HTTPException(
                status_code=503,
                detail={
                    "reason": "robot_unavailable",
                    "message": f"机械臂未连接，世界坐标与世界角度不可用: {exc}",
                },
            ) from exc
        try:
            if ctx.config.vision_backend == "opencv":
                if waypoint == "target_area_obs":
                    batch = await ctx.vision.detect_trays_with_evidence(
                        req.color,
                        pose,
                        waypoint=waypoint,
                        layer=req.layer,
                    )
                else:
                    batch = await ctx.vision.detect_blocks_with_evidence(
                        req.color,
                        pose,
                        waypoint=waypoint,
                        layer=req.layer,
                    )
                objects = []
                for obj, detection in zip(batch.objects, batch.detections, strict=True):
                    objects.append(
                        {
                            "x": obj.x,
                            "y": obj.y,
                            "angle": obj.angle,
                            "base": ctx.vision.base_position(obj),
                            "pixel": {"x": detection["center_u"], "y": detection["center_v"]},
                            "corners_px": detection["corners_px"],
                            "world_mm": {"x": obj.x * 1000.0, "y": obj.y * 1000.0},
                            "world_angle": obj.angle,
                        }
                    )
                return {"objects": objects, "image_filename": Path(batch.image_path).name}
            if waypoint == "target_area_obs":
                objs = await ctx.vision.detect_trays(req.color, pose, waypoint=waypoint, layer=req.layer)
            else:
                objs = await ctx.vision.detect_blocks(req.color, pose, waypoint=waypoint, layer=req.layer)
        except CalibrationNotReadyError as exc:
            # 错误三分（无标定/层不存在），前端据此渲染跳九点标定页的引导
            raise HTTPException(
                status_code=400,
                detail={"reason": exc.reason, "waypoint": exc.waypoint, "layer": exc.layer, "message": str(exc)},
            ) from exc
        return {"objects": [{"x": o.x, "y": o.y, "angle": o.angle, "base": ctx.vision.base_position(o)} for o in objs]}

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
        return {"offset": gui.get_transform_offset()}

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

    # ─── AI 盒子分布式模式 SSH 部署 ───

    @router.post("/ai_box_dist/test")
    async def ai_box_dist_test(req: EaiBoxRequest):
        """测试 SSH 连接（密码认证）。"""
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, "echo ok", timeout=8)
            return {"ok": ok and "ok" in out, "msg": "连接成功" if ok else f"连接失败: {out}"}
        except Exception as exc:
            return {"ok": False, "msg": f"连接失败: {exc}"}

    @router.post("/ai_box_dist/deploy")
    async def ai_box_dist_deploy(req: AiBoxDistDeployRequest):
        """一键部署：传输 ai_box_dist + 预打包 venv + systemd 服务 + 启动。"""
        deployer = AiBoxDistDeployer(
            req.ip,
            req.user,
            req.password,
            pc_host=req.pc_host,
            pc_port=req.pc_port,
            model_paths=req.model_paths,
        )
        try:
            return await asyncio.to_thread(deployer.deploy)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"部署失败: {exc}", "steps": []}

    @router.post("/ai_box_dist/start")
    async def ai_box_dist_start(req: EaiBoxRequest):
        """启动 systemd 服务。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user start {DIST_SERVICE_NAME} && echo started"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=20)
            return {"ok": ok, "msg": "已启动" if ok else f"启动失败: {out}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"启动失败: {exc}"}

    @router.post("/ai_box_dist/stop")
    async def ai_box_dist_stop(req: EaiBoxRequest):
        """停止 systemd 服务。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user stop {DIST_SERVICE_NAME} && echo stopped"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=20)
            return {"ok": ok, "msg": "已停止" if ok else f"停止失败: {out}"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"停止失败: {exc}"}

    @router.post("/ai_box_dist/status")
    async def ai_box_dist_status(req: EaiBoxRequest):
        """检查 systemd 服务状态。"""
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user is-active {DIST_SERVICE_NAME}"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=10)
            running = out.strip() == "active"
            return {"ok": running, "msg": "运行中" if running else f"未运行({out.strip()})", "detail": out}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"检查失败: {exc}"}

    # ─── 九点标定（Homography，多层标定层） ───

    from dataclasses import replace as _dc_replace

    from embodied_agent.vision.opencv.homography import CALIB_DIR, HomographyModel

    # Z 微调安全限幅（米）：相对会话开始时法兰 Z，超出拒绝
    _nudge_limit_m = 0.05
    _total_points = 9

    _homography_session: dict = {}

    def _homo_base() -> str:
        return homography_dir or str(CALIB_DIR)

    def _fresh_records() -> list[dict]:
        return [{"status": "pending", "pixel_xy": None, "world_xy": None} for _ in range(_total_points)]

    def _session_view() -> dict:
        """会话全量状态（前端切页恢复用；无会话时 active=False）。"""
        if not _homography_session:
            return {"active": False}
        return {
            "active": True,
            "waypoint": _homography_session["waypoint"],
            "layer_name": _homography_session["layer_name"],
            "height": _homography_session["height"],
            "point_index": _homography_session["point_index"],
            "total_points": _total_points,
            "records": _homography_session["records"],
            "last_pixel_xy": _homography_session.get("last_pixel_xy"),
        }

    def _reload_backend(waypoint: str) -> None:
        """标定写盘后热更新识别后端（免重启）。VM 模式下 VisionService 静默跳过。"""
        ctx = gui.get_context()
        if ctx is not None:
            ctx.vision.reload_calibration(waypoint)

    @router.get("/calibration/homography/status")
    async def homography_status():
        """四个拍照区的标定概况（默认层 + 层数 + 误差警示）。"""
        base = _homo_base()
        status = {}
        for key in ZONE_KEYS:
            models = HomographyModel.list_layers(key, base)
            default = HomographyModel.default_layer_name(key, base)
            default_model = next((m for m in models if m.layer == default), None)
            status[key] = {
                "calibrated": default_model is not None,
                "default_layer": default,
                "layer_count": len(models),
                "reprojection_error_px": default_model.reprojection_error if default_model else None,
                "error_excessive": default_model.error_excessive if default_model else False,
            }
        return status

    # ─── 层管理 ───

    @router.get("/calibration/homography/layers")
    async def homography_layers(waypoint: str):
        """某观察位的全部标定层（层名/高度/误差/时间/是否默认）。"""
        base = _homo_base()
        models = HomographyModel.list_layers(waypoint, base)
        default = HomographyModel.default_layer_name(waypoint, base)
        return {
            "waypoint": waypoint,
            "default_layer": default,
            "layers": [
                {
                    "layer": m.layer,
                    "height": m.height,
                    "reprojection_error_px": m.reprojection_error,
                    "error_excessive": m.error_excessive,
                    "point_count": m.point_count,
                    "calibrated_at": m.calibrated_at,
                    "is_default": m.layer == default,
                }
                for m in models
            ],
        }

    @router.post("/calibration/homography/layers/default")
    async def homography_set_default(req: HomographyDefaultLayerRequest):
        """切换默认层（识别缺省用默认层），并热更新识别后端。"""
        try:
            HomographyModel.set_default_layer(req.waypoint, req.layer, _homo_base())
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _reload_backend(req.waypoint)
        gui.logger.log("calibration", "homography_default", f"默认层切换: {req.waypoint} → {req.layer}")
        return {"ok": True}

    @router.delete("/calibration/homography/layers/{waypoint}/{layer}")
    async def homography_delete_layer(waypoint: str, layer: str):
        """删除指定标定层（默认层被删时默认标记自动重指），并热更新识别后端。"""
        if not HomographyModel.delete_layer(waypoint, layer, _homo_base()):
            raise HTTPException(status_code=404, detail=f"标定层不存在: {waypoint}/{layer}")
        _reload_backend(waypoint)
        gui.logger.log("calibration", "homography_delete", f"已删除标定层: {waypoint}/{layer}")
        return {"ok": True}

    # ─── 标定会话 ───

    @router.get("/calibration/homography/session")
    async def homography_session_view():
        """当前标定会话全量状态（前端进入标定页时拉取恢复）。"""
        return _session_view()

    @router.post("/calibration/homography/start")
    async def homography_start(req: HomographyStartRequest):
        """开始标定新层。已有进行中会话时返回 409（前端弹确认后以 force=true 重试）。"""
        if _homography_session and not req.force:
            raise HTTPException(status_code=409, detail={"message": "已有进行中的标定会话", "session": _session_view()})
        wp = gui.waypoints.get(req.waypoint)
        if wp is None:
            raise HTTPException(status_code=400, detail=f"点位 {req.waypoint} 未示教，请先在点位与校核页示教")
        base_flange_z = None
        if robot:
            await robot.goto_waypoint(req.waypoint)
            pose = await robot.get_pose()
            base_flange_z = pose.z  # Z 微调限幅基准
        _homography_session.clear()
        _homography_session.update(
            {
                "waypoint": req.waypoint,
                "layer_name": req.layer_name,
                "height": req.height,
                "records": _fresh_records(),
                "point_index": 0,
                "last_pixel_xy": None,
                "base_flange_z": base_flange_z,
            }
        )
        gui.logger.log(
            "calibration",
            "homography_start",
            f"九点标定开始: {req.waypoint}/{req.layer_name}（高度 {req.height}m，共 {_total_points} 点）",
        )
        return {"ok": True, "waypoint": req.waypoint, "layer_name": req.layer_name, "total_points": _total_points}

    @router.post("/calibration/homography/collect")
    async def homography_collect(req: HomographyCollectRequest = HomographyCollectRequest()):
        """采集当前点：读取最新图像 → 检测指定颜色块 → 返回像素坐标。"""
        if not _homography_session:
            raise HTTPException(status_code=400, detail="未开始标定会话")
        import asyncio

        import cv2

        from embodied_agent.vision.opencv.detector import ColorDetector

        # 先触发 CAPTURE 获取新照片
        ctx = gui.get_context()
        try:
            image_path = await ctx.vision.capture_task_card()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"CAPTURE 失败: {exc}") from exc
        if not image_path:
            raise HTTPException(status_code=400, detail="拍照后未等到新图片，请检查冒烟服务或 VM 连接")

        detector = ColorDetector()
        image = await asyncio.to_thread(cv2.imread, image_path)
        if image is None:
            raise HTTPException(status_code=400, detail=f"无法读取图像: {image_path}")
        detections = await asyncio.to_thread(detector.detect, image, req.color)
        if not detections:
            raise HTTPException(status_code=400, detail=f"未检测到{req.color}色块，请确认色块在视野内")

        det = detections[0]
        pixel_xy = (det["center_u"], det["center_v"])
        _homography_session["last_pixel_xy"] = pixel_xy
        idx = _homography_session["point_index"]
        gui.logger.log(
            "calibration",
            "homography_collect",
            f"点 {idx + 1}/{_total_points}: 检测到{req.color} 像素=({pixel_xy[0]:.0f},{pixel_xy[1]:.0f})",
        )
        return {
            "ok": True,
            "point_index": idx,
            "pixel_xy": list(pixel_xy),
            "hint": "请用示教器将吸盘对准色块中心（可微调 Z），然后点击确认",
            "image_filename": Path(image_path).name,
            "detection": {
                "center_u": det["center_u"],
                "center_v": det["center_v"],
                "angle_deg": det["angle_deg"],
                "area": det["area"],
                "corners_px": det["corners_px"],
                "color": req.color,
            },
        }

    @router.post("/calibration/homography/nudge")
    async def homography_nudge(req: HomographyNudgeRequest):
        """Z 微调（对齐环节专用）：相对会话开始时的法兰 Z 限幅 ±50mm，超程拒绝。"""
        if not _homography_session:
            raise HTTPException(status_code=400, detail="未开始标定会话")
        if robot is None:
            raise HTTPException(status_code=503, detail="机器人服务未注入")
        pose = await robot.get_pose()
        base_z = _homography_session.get("base_flange_z")
        new_z = pose.z + req.dz
        if base_z is not None and abs(new_z - base_z) > _nudge_limit_m:
            raise HTTPException(
                status_code=400,
                detail=f"Z 微调超程：新 Z={new_z:.4f}m 超出基准 {base_z:.4f}m ±{_nudge_limit_m * 1000:.0f}mm",
            )
        await robot.move_to(_dc_replace(pose, z=new_z))
        gui.logger.log("calibration", "homography_nudge", f"Z 微调 {req.dz * 1000:+.0f}mm → Z={new_z:.4f}m")
        return {"ok": True, "z": new_z}

    @router.post("/calibration/homography/confirm")
    async def homography_confirm():
        """确认对齐：GETPOSE 记录法兰位姿 + 使用 collect 阶段的像素坐标。"""
        if not _homography_session:
            raise HTTPException(status_code=400, detail="未开始标定会话")
        pixel_xy = _homography_session.get("last_pixel_xy")
        if pixel_xy is None:
            raise HTTPException(status_code=400, detail="请先执行 collect 采集像素坐标")
        if robot:
            pose = await robot.get_pose()
            world_xy = (pose.x * 1000.0, pose.y * 1000.0)
        else:
            world_xy = (0.0, 0.0)
        idx = _homography_session["point_index"]
        if idx < _total_points:
            _homography_session["records"][idx] = {
                "status": "confirmed",
                "pixel_xy": list(pixel_xy),
                "world_xy": list(world_xy),
            }
        _homography_session["point_index"] += 1
        _homography_session["last_pixel_xy"] = None
        idx_done = _homography_session["point_index"]
        gui.logger.log(
            "calibration",
            "homography_confirm",
            f"点 {idx_done}/{_total_points} 确认: 世界=({world_xy[0]:.1f},{world_xy[1]:.1f})mm",
        )
        return {
            "ok": True,
            "collected": _homography_session["point_index"],
            "total": _total_points,
            "world_xy": list(world_xy),
        }

    @router.post("/calibration/homography/skip")
    async def homography_skip():
        """跳过当前点：递增点序号但不加入标定点对。"""
        if not _homography_session:
            raise HTTPException(status_code=400, detail="未开始标定会话")
        idx = _homography_session["point_index"]
        if idx < _total_points:
            _homography_session["records"][idx]["status"] = "skipped"
        _homography_session["point_index"] += 1
        _homography_session["last_pixel_xy"] = None
        gui.logger.log(
            "calibration",
            "homography_skip",
            f"点 {_homography_session['point_index']}/{_total_points} 已跳过",
        )
        return {"ok": True, "collected": _homography_session["point_index"], "total": _total_points}

    @router.post("/calibration/homography/finish")
    async def homography_finish():
        """求解并保存标定层：首层自动成为默认层；保存后热更新识别后端（免重启）。"""
        if not _homography_session:
            raise HTTPException(status_code=400, detail="未开始标定会话")
        waypoint = _homography_session["waypoint"]
        layer_name = _homography_session["layer_name"]
        pairs = [
            (tuple(r["pixel_xy"]), tuple(r["world_xy"]))
            for r in _homography_session["records"]
            if r["status"] == "confirmed"
        ]
        if len(pairs) < 4:
            raise HTTPException(status_code=400, detail=f"点对不足（{len(pairs)}/4 最低要求）")
        model = HomographyModel(waypoint=waypoint, layer=layer_name, height=_homography_session["height"])
        try:
            # CPU 密集求解卸载到工作线程，不阻塞事件循环
            reproj = await asyncio.to_thread(model.calibrate, pairs)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"标定失败（点对可能退化/重复）: {exc}",
            ) from exc
        # 位移补偿基准：观察位点位即工作时的基准拍照位（此前从未写入，补偿一直空转）
        wp = gui.waypoints.get(waypoint)
        if wp is not None:
            model.calibration_pose = (wp.x, wp.y)
        base = _homo_base()
        await asyncio.to_thread(lambda: model.save(base_dir=base))
        # 首层自动成为默认层；后续层不抢默认（用户在层列表显式切换）
        if HomographyModel.default_layer_name(waypoint, base) is None:
            HomographyModel.set_default_layer(waypoint, layer_name, base)
        _reload_backend(waypoint)
        _homography_session.clear()
        gui.logger.log(
            "calibration",
            "homography_finish",
            f"标定完成: {waypoint}/{layer_name}，{len(pairs)} 点，重投影误差 {reproj:.3f}px（已热更新）",
        )
        return {
            "ok": True,
            "waypoint": waypoint,
            "layer_name": layer_name,
            "reprojection_error_px": round(reproj, 3),
            "error_excessive": reproj > 3.0,
            "point_count": len(pairs),
        }

    @router.delete("/calibration/homography/{waypoint}")
    async def homography_delete(waypoint: str):
        """删除该观察位的全部标定层（整目录），并从识别后端移除。"""
        import shutil

        base = _homo_base()
        HomographyModel.migrate_legacy(base)
        path = Path(base) / waypoint
        if path.is_dir():
            shutil.rmtree(path)
        ctx = gui.get_context()
        if ctx is not None:
            ctx.vision.remove_calibration(waypoint)
        gui.logger.log("calibration", "homography_delete", f"已删除观察位全部标定: {waypoint}")
        return {"ok": True}

    # ─── 颜色标定（按观察位的 HSV 档案；检测接线见 opencv/backend.py） ───

    from embodied_agent.vision.colors import ZH_TO_EN, to_en
    from embodied_agent.vision.opencv.color_profile import ColorProfileStore, sample_color_region

    _six_colors = set(ZH_TO_EN.values())
    # 采样护栏：饱和度中位数下限（低于此值视为框错目标——白边/阴影/灰面）。
    # 阈值给 20 而非 60：暗色托盘（如暗绿 S≈48）是合法采样对象，白色背景 S≈7 才该拦
    _min_sample_saturation = 20
    # 档案健康标记：S 下限低于此值的样本标记为 low_saturation（疑似坏样本，供前端标黄）。
    # 阈值给 10 而非 30：暗色托盘样本量化下限本就二十几（含边距），S 下限≈0 才是真框错
    _low_sat_flag_threshold = 10

    def _color_backend():
        """OpenCV 后端（取共享档案存储与 detect_pixels）。Agent 未启动或非 opencv 模式返回 None。"""
        ctx = gui.get_context()
        if ctx is None:
            return None
        return ctx.vision.opencv_backend

    def _color_store() -> ColorProfileStore:
        """档案存储：优先用后端持有的共享实例（缓存一致）；无后端时临时实例直读磁盘。"""
        backend = _color_backend()
        return backend.color_profiles if backend is not None else ColorProfileStore()

    def _check_color_waypoint(waypoint: str) -> None:
        if gui.waypoints.get(waypoint) is None:
            raise HTTPException(status_code=400, detail=f"点位 {waypoint} 未示教，请先在点位与校核页示教")

    async def _read_calib_image(image_filename: str):
        """按文件名读图（仅取 basename 防路径穿越）。imread 卸载到工作线程。"""
        import cv2

        name = Path(image_filename).name
        path = Path(image_dir or "./data/images") / name
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"图像不存在: {name}")
        image = await asyncio.to_thread(cv2.imread, str(path))
        if image is None:
            raise HTTPException(status_code=400, detail=f"无法读取图像: {name}")
        return image, name

    @router.post("/calibration/color/capture")
    async def color_capture(req: ColorCaptureRequest):
        """拍照并返回全部候选色块（固定默认阈值全量检测，猜测色标注）。档案状态一并返回。"""
        _check_color_waypoint(req.waypoint)
        ctx = gui.get_context()
        backend = _color_backend()
        if ctx is None:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        if backend is None:
            raise HTTPException(status_code=400, detail="仅 OpenCV 视觉模式支持颜色标定")
        try:
            image_path = await ctx.vision.capture_task_card()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"CAPTURE 失败: {exc}") from exc
        if not image_path:
            raise HTTPException(status_code=502, detail="拍照后未等到新图片")
        image, _ = await _read_calib_image(Path(image_path).name)

        candidates = await asyncio.to_thread(backend.find_candidates, image, req.waypoint)
        store = _color_store()
        return {
            "ok": True,
            "image_filename": Path(image_path).name,
            "color_profile": "calibrated" if store.has_profile(req.waypoint) else "default",
            "candidates": candidates,
        }

    @router.post("/calibration/color/sample")
    async def color_sample(req: ColorSampleRequest):
        """提交采样：候选框四角 或 手动矩形 → HSV 范围 + 面积入库。"""
        _check_color_waypoint(req.waypoint)
        color_en = to_en(req.color)
        if color_en not in _six_colors:
            raise HTTPException(status_code=400, detail=f"未知颜色: {req.color}（六色之一）")
        image, _ = await _read_calib_image(req.image_filename)

        import numpy as np

        contour = np.array(req.corners_px, dtype=np.int32) if req.corners_px else None
        try:
            sample = await asyncio.to_thread(sample_color_region, image, contour=contour, rect=req.rect)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # 采样护栏：低饱和样本多半是框到了托盘白边/阴影/灰面（GREEN S=0 污染事件的教训），拒绝入库
        if sample.median_hsv is not None and sample.median_hsv[1] < _min_sample_saturation:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"采样区域饱和度中位数过低（S={sample.median_hsv[1]} < {_min_sample_saturation}），"
                    "可能框到了托盘白边/阴影/灰面，请重新框选彩色区域"
                ),
            )
        store = _color_store()
        store.add_sample(req.waypoint, color_en, sample)
        _reload_backend(req.waypoint)
        count = len(store.list_samples(req.waypoint, color_en))
        gui.logger.log(
            "calibration",
            "color_sample",
            f"颜色标定采样: {req.waypoint}/{color_en}，面积 {sample.area:.0f}px²（第 {count} 个样本）",
        )
        return {
            "ok": True,
            "color": color_en,
            "count": count,
            "sample": sample.to_dict(),
        }

    @router.get("/calibration/color/profile/{waypoint}")
    async def color_profile_get(waypoint: str):
        """查询观察位颜色档案：六色样本数与样本明细（含健康标记）。"""
        store = _color_store()
        colors = {}
        for color in sorted(_six_colors):
            samples = store.list_samples(waypoint, color)
            items = []
            for s in samples:
                flags = []
                if any(r["S"][0] < _low_sat_flag_threshold for r in s.ranges):
                    flags.append("low_saturation")  # 疑似框到白边/阴影的坏样本
                items.append({**s.to_dict(), "flags": flags})
            colors[color] = {"count": len(samples), "samples": items}
        return {
            "waypoint": waypoint,
            "color_profile": "calibrated" if store.has_profile(waypoint) else "default",
            "colors": colors,
        }

    @router.delete("/calibration/color/sample")
    async def color_sample_delete(req: ColorSampleDeleteRequest):
        """删除指定颜色的指定样本（误采撤销）。"""
        store = _color_store()
        if not store.delete_sample(req.waypoint, to_en(req.color), req.index):
            raise HTTPException(status_code=404, detail=f"样本不存在: {req.waypoint}/{req.color}[{req.index}]")
        _reload_backend(req.waypoint)
        return {"ok": True}

    return router
