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
    layer: str | None = None  # 标定层名（缺省 = 该作用域默认层）
    purpose: str | None = None  # 用途文件夹作用域（issue #159）：tray_floor / tray_block_top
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
    color: str = "RED"  # 扫点检测的色块颜色
    grid_step_mm: float = 40.0  # 网格步长（毫米，相邻点间距），以观察位为中心
    shape: str = "grid3x3"  # 网格形状（issue #128）：注册名见 GET /calibration/homography/shapes
    purpose: str | None = None  # 层用途（issue #132）：注册名见 GET /calibration/homography/targets
    force: bool = False  # 放弃进行中的会话强制重开


class HomographyDefaultLayerRequest(BaseModel):
    waypoint: str
    layer: str
    purpose: str | None = None  # 用途文件夹作用域（issue #159）：有用途观察位必填


class HomographySweepRequest(BaseModel):
    index: int | None = None  # 缺省扫下一个点；指定则重扫该点（失败点重扫/复核补救）


class HomographyExcludeRequest(BaseModel):
    index: int  # 复核环节剔除误识别点（置 skipped）


class HomographyFinishRequest(BaseModel):
    anchor_z: float | None = None  # 层高度手动修正（米）；缺省取 anchor 时刻法兰 Z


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
# 有用途层的观察位定义在 homography.PURPOSE_WAYPOINTS（存储契约单一来源，issue #159）：
# 这些观察位只发用途层建层入口（不发标准层入口），层按用途子文件夹隔离存储。
# 标准层入口的物理平面描述后缀（issue #159）：label = note + "（描述）"，凭标签即可确认标定对象。
STANDARD_TARGET_DESCS = {"source_area_obs": "物块上表面"}


def create_router(
    gui: GuiServer,
    config: AppConfig,
    calibration=None,
    *,
    homography_dir: str | None = None,
    robot=None,
    image_dir: str | None = None,
    detection=None,
) -> APIRouter:
    """创建 REST API 路由。calibration：CalibrationService（固定偏移校核）。

    detection：DetectionService（色块检测统一入口，含颜色档案存储）。生产由
    组合根注入全局单例（与 OpenCV 后端共享颜色档案缓存，issue #94）；
    未注入时现场创建（测试/独立用法）。

    路由实例每次调用新建（不用模块级共享实例）：否则重复调用会残留旧
    gui/config 闭包，先注册的处理器遮蔽后注册的（测试间顺序污染的根因）。
    """
    router = APIRouter(prefix="/api")

    if detection is None:
        from embodied_agent.vision.opencv.detection_service import DetectionService

        detection = DetectionService()

    @router.get("/config")
    async def get_config():
        return config.to_groups()

    @router.post("/config")
    async def update_config(req: ConfigUpdateRequest):
        changed = {k for k, v in req.data.items() if str(getattr(config, k, None)) != str(v)}
        config.update(req.data)
        config.save()
        restart_required = await gui.apply_config(changed)
        return {"ok": True, "restart_required": restart_required}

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

    @router.post("/color-recognition/session/reset")
    async def color_recognition_session_reset():
        """复位 ready 态调试会话（issue #131）：清空会话数据，回到可重新创建的初始态。"""
        if not gui.agent_running:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        try:
            return await gui.reset_color_recognition_debug_session()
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
        # 排除 "_" 前缀的内部文件（如移动面板的 _preview 预览图，不属于业务图像）；jpeg/jpg 都收
        files = sorted(
            (p for pattern in ("*.jpeg", "*.jpg") for p in img_dir.glob(pattern) if not p.name.startswith("_")),
            key=lambda p: p.name,
            reverse=True,
        )
        return [f.name for f in files[:20]]

    @router.post("/camera/snapshot")
    async def camera_snapshot():
        """纯预览拍照（不触发标定流程）：拍一张覆盖写为固定名 _preview.jpeg/_preview.jpg。

        供各标定页移动面板"拍照确认视野"用（issue #107）。返回固定文件名，
        经 /images/{filename} 的 ETag 语义保证覆写同名文件后前端正确刷新。
        """
        ctx = gui.get_context()
        if ctx is None:
            raise HTTPException(status_code=503, detail="Agent 未启动")
        try:
            path = await ctx.vision.capture_preview(config.image_dir)
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"CAPTURE 失败: {exc}") from exc
        if not path:
            raise HTTPException(status_code=502, detail="拍照后未等到新图片")
        return {"ok": True, "image_filename": Path(path).name}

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
                        purpose=req.purpose,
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
                objs = await ctx.vision.detect_trays(req.color, pose, waypoint=waypoint, layer=req.layer, purpose=req.purpose)
            else:
                objs = await ctx.vision.detect_blocks(req.color, pose, waypoint=waypoint, layer=req.layer)
        except CalibrationNotReadyError as exc:
            # 错误三分（无标定/层不存在），前端据此渲染跳九点标定页的引导
            raise HTTPException(
                status_code=400,
                detail={"reason": exc.reason, "waypoint": exc.waypoint, "layer": exc.layer, "purpose": exc.purpose, "message": str(exc)},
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
        """检查 systemd 服务状态。

        bridge 是 PC 语音服务的硬外设、无重连循环：PC 服务不在就崩溃循环，
        is-active 永远拿不到 active。非 active 时区分「等待 PC 语音服务」与
        真异常，避免把依赖缺失误报成桥接故障（issue #122）。
        """
        cmd = f"XDG_RUNTIME_DIR=/run/user/$(id -u) systemctl --user is-active {SERVICE_NAME}"
        try:
            ok, out = await _ssh(req.ip, req.user, req.password, cmd, timeout=10)
            running = out.strip() == "active"
            if running:
                return {"ok": True, "msg": "运行中", "detail": out}
            # 端口探测是同步阻塞调用，卸载到工作线程
            speech_running = await asyncio.to_thread(gui.speech_service.is_running)
            if not speech_running:
                return {
                    "ok": False,
                    "waiting_pc_speech": True,
                    "msg": f"桥接等待 PC 语音服务（未启动），systemd: {out.strip()}",
                    "detail": out,
                }
            return {"ok": False, "msg": f"未运行({out.strip()})", "detail": out}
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

    from embodied_agent.calibration.homography_sweep import HomographySessionError, HomographySweepService
    from embodied_agent.vision.opencv.homography import (
        CALIB_DIR,
        PURPOSE_LABELS,
        PURPOSE_WAYPOINTS,
        PURPOSES,
        HomographyModel,
    )

    def _homo_base() -> str:
        return homography_dir or str(CALIB_DIR)

    # 扫点会话服务对象（issue #127）：会话状态 + 网格/合成/检测编排全部在服务对象内，
    # 路由只做参数校验 + 转发；HomographySessionError 统一转 HTTP（保持 API 契约）。
    sweep_service = HomographySweepService(
        robot=robot,
        waypoints=gui.waypoints,
        get_context=gui.get_context,
        detection=detection,
        config=config,
        logger=gui.logger,
        homography_dir=homography_dir,
    )

    def _reload_backend(waypoint: str) -> None:
        """标定写盘后热更新识别后端（免重启）。VM 模式下 VisionService 静默跳过。"""
        ctx = gui.get_context()
        if ctx is not None:
            ctx.vision.reload_calibration(waypoint)

    @router.get("/calibration/homography/status")
    async def homography_status():
        """四个拍照区的标定概况（默认层 + 层数 + 误差警示）。

        有用途观察位（issue #159）按用途文件夹分别汇报（purposes 字段），
        calibrated = 全部用途文件夹均有可用层。
        """
        base = _homo_base()

        def _scope_status(waypoint: str, purpose: str | None) -> dict:
            models = HomographyModel.list_layers(waypoint, base, purpose=purpose)
            default = HomographyModel.default_layer_name(waypoint, base, purpose=purpose)
            default_model = next((m for m in models if m.layer == default), None)
            return {
                "calibrated": default_model is not None,
                "default_layer": default,
                "layer_count": len(models),
                "reprojection_error_px": default_model.reprojection_error if default_model else None,
                "error_excessive": default_model.error_excessive if default_model else False,
            }

        status = {}
        for key in ZONE_KEYS:
            if key in PURPOSE_WAYPOINTS:
                purposes = {p: _scope_status(key, p) for p in PURPOSES}
                status[key] = {
                    "calibrated": all(s["calibrated"] for s in purposes.values()),
                    "purposes": purposes,
                }
            else:
                status[key] = _scope_status(key, None)
        return status

    # ─── 层管理 ───

    @router.get("/calibration/homography/layers")
    async def homography_layers(waypoint: str):
        """某观察位的标定层，按作用域分组（issue #159：用途 = 子文件夹）。

        有用途观察位返回每个用途文件夹一组；无用途观察位返回单个平铺组（purpose=None）。
        每组含默认层标记与层列表（层名/高度/误差/时间/是否默认）。
        """
        base = _homo_base()

        def _group(purpose: str | None) -> dict:
            models = HomographyModel.list_layers(waypoint, base, purpose=purpose)
            default = HomographyModel.default_layer_name(waypoint, base, purpose=purpose)
            return {
                "purpose": purpose,
                "purpose_label": PURPOSE_LABELS.get(purpose) if purpose else None,
                "default_layer": default,
                "layers": [
                    {
                        "layer": m.layer,
                        "anchor_z": m.anchor_z,
                        "reprojection_error_px": m.reprojection_error,
                        "error_excessive": m.error_excessive,
                        "point_count": m.point_count,
                        "calibrated_at": m.calibrated_at,
                        "is_default": m.layer == default,
                    }
                    for m in models
                ],
            }

        if waypoint in PURPOSE_WAYPOINTS:
            groups = [_group(p) for p in PURPOSES]
        else:
            groups = [_group(None)]
        return {"waypoint": waypoint, "groups": groups}

    @router.get("/calibration/homography/targets")
    async def homography_targets():
        """建层标定目标下拉（issue #159）：无用途观察位一个标准层入口（带物理平面描述），
        有用途观察位只发用途层入口（不再发标准层入口——目标区只能标托盘底板层/槽内物块层）。

        选项由后端下发（同 #128 shapes 模式）：新增用途 = PURPOSES 加枚举 +
        PURPOSE_WAYPOINTS 配置，前端零改动。key 带用途时为 "{waypoint}:{purpose}"，
        前端原样回传 waypoint + purpose 两个字段。
        """
        all_wp = gui.waypoints.list_all()

        def _label(key: str) -> str:
            return (all_wp.get(key) or {}).get("note") or key

        targets = []
        for key in ZONE_KEYS:
            if key in CALIB_ZONE_KEYS and key not in PURPOSE_WAYPOINTS:
                desc = STANDARD_TARGET_DESCS.get(key)
                label = _label(key) + (f"（{desc}）" if desc else "")
                targets.append({"key": key, "waypoint": key, "purpose": None, "label": label})
        for key in ZONE_KEYS:
            if key in PURPOSE_WAYPOINTS:
                for purpose in PURPOSES:
                    targets.append(
                        {
                            "key": f"{key}:{purpose}",
                            "waypoint": key,
                            "purpose": purpose,
                            "label": f"{_label(key)}·{PURPOSE_LABELS[purpose]}",
                        }
                    )
        return {"targets": targets}

    @router.post("/calibration/homography/layers/default")
    async def homography_set_default(req: HomographyDefaultLayerRequest):
        """切换指定作用域的默认层（识别缺省用默认层），并热更新识别后端。"""
        try:
            HomographyModel.set_default_layer(req.waypoint, req.layer, _homo_base(), purpose=req.purpose)
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        _reload_backend(req.waypoint)
        scope = f"{req.waypoint}/{req.purpose}" if req.purpose else req.waypoint
        gui.logger.log("calibration", "homography_default", f"默认层切换: {scope} → {req.layer}")
        return {"ok": True}

    @router.delete("/calibration/homography/layers/{waypoint}/{layer}")
    async def homography_delete_layer(waypoint: str, layer: str, purpose: str | None = None):
        """删除指定作用域的标定层（默认层被删时默认标记自动重指），并热更新识别后端。"""
        if not HomographyModel.delete_layer(waypoint, layer, _homo_base(), purpose=purpose):
            scope = f"{waypoint}/{purpose}" if purpose else waypoint
            raise HTTPException(status_code=404, detail=f"标定层不存在: {scope}/{layer}")
        _reload_backend(waypoint)
        scope = f"{waypoint}/{purpose}" if purpose else waypoint
        gui.logger.log("calibration", "homography_delete", f"已删除标定层: {scope}/{layer}")
        return {"ok": True}

    # ─── 标定会话 ───

    @router.get("/calibration/homography/session")
    async def homography_session_view():
        """当前标定会话全量状态（前端进入标定页时拉取恢复）。"""
        return sweep_service.session_view()

    @router.post("/calibration/homography/start")
    async def homography_start(req: HomographyStartRequest):
        """开始标定新层。不移动机器人——用户已用示教器把吸盘对准物块（anchor 预备位）。

        已有进行中会话时返回 409（前端弹确认后以 force=true 重试）。
        """
        try:
            return sweep_service.start(
                waypoint=req.waypoint,
                layer_name=req.layer_name,
                color=req.color,
                grid_step_mm=req.grid_step_mm,
                force=req.force,
                shape_name=req.shape,
                purpose=req.purpose,
            )
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.get("/calibration/homography/shapes")
    async def homography_shapes():
        """全部已注册网格形状（前端建层表单下拉：名称/中文标签/点数，issue #128）。"""
        from embodied_agent.calibration.grid_shapes import shapes_info

        return {"shapes": shapes_info()}

    @router.post("/calibration/homography/anchor")
    async def homography_anchor():
        """anchor 对齐确认：GETPOSE 记录物块世界坐标 F，臂自动回观察位进入扫点。

        物块全程不动，F 的 xy 复用于全部点对；F 的 z 即该层 anchor_z（≈物块顶面）。
        """
        try:
            return await sweep_service.anchor()
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/sweep")
    async def homography_sweep(req: HomographySweepRequest = HomographySweepRequest()):
        """扫一个点：臂移到网格位姿 → 拍照 → DetectionService 检测 → 合成点对。

        合成依据相机纯平移恒等式：像素(臂在Pᵢ拍固定块) ≡ 像素(观察位拍「块+(P_obs−Pᵢ)」)，
        故 world = F + (P_obs − Pᵢ)，Pᵢ 取移动后实测位姿。检测失败不报错——自动跳过该点
        （前端可指定 index 重扫）；缺省按游标顺序扫，全部点扫完进入 review 阶段。

        检测统一走 DetectionService（与颜色标定/业务识别同一管线，策略=仅档案，无档案回退
        默认阈值，issue #94 语义）；档案空检时 UNION 两级降级兜底并标 fallback（issue #129），
        档案状态随响应与日志带出。编排在 HomographySweepService（issue #127）。
        """
        try:
            return await sweep_service.sweep(req.index)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/exclude")
    async def homography_exclude(req: HomographyExcludeRequest):
        """复核环节剔除误识别点：状态置 skipped + excluded 标记（finish 只取 confirmed 点对）。"""
        try:
            return sweep_service.exclude(req.index)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

    @router.post("/calibration/homography/finish")
    async def homography_finish(req: HomographyFinishRequest = HomographyFinishRequest()):
        """求解并保存标定层：首层自动成为默认层；保存后热更新识别后端（免重启）。

        anchor_z 缺省取 anchor 时刻法兰 Z，可用请求参数手动修正（前端 finish 前可改）。
        """
        try:
            return await sweep_service.finish(req.anchor_z)
        except HomographySessionError as exc:
            raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc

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
    # 低饱和警告线：S 中位数低于此值的样本照常入库但响应带 warning（issue #141）。
    # 阈值给 20 而非 60：暗色托盘（如暗绿 S≈48）是合法采样对象，白色背景 S≈7 才该提示
    _min_sample_saturation = 20
    # 档案健康标记：S 下限低于此值的样本标记为 low_saturation（疑似坏样本，供前端标黄）。
    # 阈值给 10 而非 30：暗色托盘样本量化下限本就二十几（含边距），S 下限≈0 才是真框错
    _low_sat_flag_threshold = 10

    def _color_backend():
        """富证据后端（取共享档案存储与 detect_pixels）。Agent 未启动或非 OpenCV 模式返回 None。"""
        ctx = gui.get_context()
        if ctx is None:
            return None
        return ctx.vision.evidence_backend

    def _color_store() -> ColorProfileStore:
        """档案存储：优先用后端持有的共享实例（生产中与 detection 是同一实例）；无后端时用检测服务的。"""
        backend = _color_backend()
        return backend.color_profiles if backend is not None else detection.color_profiles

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
        # 低饱和样本（多半是框到白边/阴影）不再拒绝入库，降级为警告（issue #141：
        # gamma 洗白现场的绿托盘 S=17 是合法采样对象，强制拦截会把用户卡死在标定页）。
        # 防呆交给后续机制：响应 warning 前端提示 + 档案 low_saturation 标黄 + 样本可删除。
        warning = None
        if sample.median_hsv is not None and sample.median_hsv[1] < _min_sample_saturation:
            warning = (
                f"采样区域饱和度中位数偏低（S={sample.median_hsv[1]} < {_min_sample_saturation}），"
                "可能框到了白边/阴影/灰面；样本已保存，如检测异常请删除后重新框选彩色区域"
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
            "warning": warning,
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
