"""Embodied Agent CLI."""

from __future__ import annotations

import asyncio
import socket
import webbrowser
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import click

from embodied_agent.health import SERVICE_LABELS, SERVICE_ORDER

if TYPE_CHECKING:
    from embodied_agent.ai.client import AIClient
    from embodied_agent.config import AppConfig
    from embodied_agent.config_committer import ConfigApplier
    from embodied_agent.robot.service import RobotService
    from embodied_agent.speech.client import SpeechClient
    from embodied_agent.vision.service import VisionService


async def _serve_with_exit_cleanup(
    server,
    cleanup: Callable[[], Awaitable[None]],
    *,
    poll_interval_s: float = 0.05,
) -> None:
    """收到 Uvicorn 退出信号后先关闭外设 I/O，再等待活动请求退出。"""
    cleanup_lock = asyncio.Lock()
    cleaned = False

    async def _cleanup_once() -> None:
        nonlocal cleaned
        async with cleanup_lock:
            if cleaned:
                return
            await cleanup()
            cleaned = True

    async def _watch_exit() -> None:
        while not server.should_exit:
            await asyncio.sleep(poll_interval_s)
        await _cleanup_once()

    watcher = asyncio.create_task(_watch_exit())
    try:
        await server.serve()
    finally:
        if server.should_exit:
            await watcher
        else:
            watcher.cancel()
            await asyncio.gather(watcher, return_exceptions=True)
        await _cleanup_once()


def register_homography_catalog_subscribers(
    catalog,
    *,
    vision,
    placement_correction,
    placement_compensation,
) -> None:
    """标定层目录「写入即通知」的生产订阅注册（issue #401）：组合根唯一注册点。

    - vision 热更新：REMOVE → remove_calibration、其余 → reload_calibration（含颜色档案
      reload；VM 后端为空实现）
    - placement_correction 刷新（生效样本重派生）
    - placement_compensation 刷新（refresh_state 重解析指纹链 + 经验重读——漏刷修复：
      此前 homography 变更不刷新补偿，重标后补偿经验静默失效，ADR 0013 失效链补齐）

    测试夹具复用本函数即锁定生产接线本身，而非复刻一份。
    """
    from embodied_agent.calibration.homography_catalog import ChangeKind

    def _reload_vision_on_catalog_change(change) -> None:
        if change.kind is ChangeKind.REMOVE:
            vision.remove_calibration(change.waypoint)
        else:
            vision.reload_calibration(change.waypoint)

    catalog.add_subscriber(_reload_vision_on_catalog_change)
    catalog.add_subscriber(lambda _change: placement_correction.refresh_current_correction())
    catalog.add_subscriber(lambda _change: placement_compensation.refresh_state())


async def _open_browser_when_ready(host: str, port: int, max_wait_s: float = 10.0) -> None:
    """服务就绪后自动打开系统默认浏览器。

    `host` 为 ``0.0.0.0`` 时，浏览器使用 ``127.0.0.1`` 访问；
    探测端口就绪最多等待 ``max_wait_s`` 秒，超时静默放弃。
    """
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    url = f"http://{probe_host}:{port}"
    attempts = int(max_wait_s / 0.2)

    for _ in range(attempts):
        try:
            with socket.create_connection((probe_host, port), timeout=0.2):
                break
        except OSError:
            await asyncio.sleep(0.2)
    else:
        return

    webbrowser.open(url)
    click.echo(f"已自动打开浏览器：{url}")


def _build_config_appliers(
    *,
    ai: AIClient,
    speech_client: SpeechClient,
    vision_service: VisionService,
    robot_service: RobotService,
) -> dict[str, ConfigApplier]:
    """装配配置事务的热应用表（issue #398 接线锁定提为模块级）。

    键集合即热应用目标全集；tests/agent/test_config_committer.py 锁定其与
    config_committer._APPLY_ORDER 一致——少接/多接一个目标测试即红。
    """

    async def _apply_ai(candidate: AppConfig) -> None:
        ai.apply_config(
            base_url=candidate.ai_base_url,
            model=candidate.ai_model,
            max_tokens=candidate.ai_max_tokens,
            temperature=candidate.ai_temperature,
            timeout_s=candidate.ai_timeout_s,
            api_key=candidate.ai_api_key,
        )

    async def _apply_speech(candidate: AppConfig) -> None:
        await speech_client.apply_config(candidate.speech_url)

    async def _apply_vision(candidate: AppConfig) -> None:
        await vision_service.apply_config(
            host=candidate.vision_host,
            port=candidate.vision_port,
            timeout=candidate.vision_timeout,
            image_dir=candidate.image_dir,
        )

    async def _apply_robot(candidate: AppConfig) -> None:
        await robot_service.apply_config(host=candidate.robot_host, port=candidate.robot_port)

    return {"ai": _apply_ai, "speech": _apply_speech, "vision": _apply_vision, "robot": _apply_robot}


@click.group()
def cli() -> None:
    """Embodied Intelligence Agent CLI."""


@cli.group()
def speech() -> None:
    """Speech subsystem commands."""


@speech.command(name="pc")
def run_pc() -> None:
    """Run the PC speech service."""
    from embodied_agent.speech.pc_service import run_pc_service

    run_pc_service()


@speech.command(name="eai-bridge")
def run_bridge() -> None:
    """Run the EAI_BOX audio bridge."""
    from embodied_agent.speech.eai_bridge import run_eai_bridge

    run_eai_bridge()


# ─── debug：模块级调试工具（冒烟服务，离线联调，issue #21） ───


_CAPTURE_SCENE_MAP = {
    "taskcard1": "scene_obs",
    "taskcard2": "task_card_obs",
}


def _convert_moves(moves: tuple[str, ...]) -> list[str]:
    """`--move 块:盘` 规范化：中文转英文大写 + 格式校验。

    语义校验（六色/块≠盘/一盘不占两块）由冒烟服务端 parse_moves 负责。
    """
    from embodied_agent.vision.colors import to_en

    converted = []
    for spec in moves:
        parts = spec.split(":")
        if len(parts) != 2 or not all(p.strip() for p in parts):
            raise SystemExit(f"--move 格式错误：{spec!r}（应为 块:盘，如 黄:红 或 YELLOW:RED）")
        converted.append(f"{to_en(parts[0])}:{to_en(parts[1])}")
    return converted


@cli.group()
def debug() -> None:
    """模块级调试工具（冒烟服务，离线联调）。"""


def _load_tool_module(tool_name: str):
    """importlib 加载 tools/<tool_name>/main.py（先注册包，支持相对 import）。"""
    import importlib.util
    import sys
    from pathlib import Path

    tool_dir = Path(__file__).resolve().parents[2] / "tools" / tool_name

    # 先注册包（__init__.py），使 main.py 中的相对 import 生效
    if tool_name not in sys.modules:
        pkg_init = tool_dir / "__init__.py"
        pkg_spec = importlib.util.spec_from_file_location(
            tool_name, pkg_init, submodule_search_locations=[str(tool_dir)]
        )
        pkg = importlib.util.module_from_spec(pkg_spec)
        sys.modules[tool_name] = pkg
        pkg_spec.loader.exec_module(pkg)

    spec = importlib.util.spec_from_file_location(f"{tool_name}.main", tool_dir / "main.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@debug.command(name="vm")
@click.option(
    "--region",
    type=click.Choice(["block", "tray"]),
    default="block",
    help="VM 模式固定观察区域（默认 block）；OpenCV 模式通过 HTTP 控制页动态切换",
)
@click.option(
    "--backend",
    type=click.Choice(["vm", "opencv"]),
    default="vm",
    help="后端模式：vm=完整协议（默认），opencv=仅 CAPTURE",
)
@click.option("--host", default="0.0.0.0", show_default=True, help="监听地址")
@click.option("--port", default=8000, show_default=True, type=int, help="监听端口")
@click.option(
    "--capture-image",
    "capture_image",
    type=click.Choice(["taskcard1", "taskcard2"]),
    default=None,
    help="CAPTURE 固定返回的任务卡照片（不指定则照片池循环取图）",
)
@click.option("--capture-fail", is_flag=True, help="模拟拍照失败（CAPTURE 一律回 FAILED）")
@click.option(
    "--move",
    "moves",
    multiple=True,
    metavar="块:盘",
    help="已完成的移动（可多次，如 --move 黄:红 --move 绿:蓝；中英文颜色均可）",
)
def debug_vm(
    region: str,
    backend: str,
    host: str,
    port: int,
    capture_image: str | None,
    capture_fail: bool,
    moves: tuple[str, ...],
) -> None:
    """启动 VisionMaster 冒烟服务端（检测 + 拍照，替代真实 VM 离线联调）。"""
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.ops import host_info

    config = AppConfig()
    smoke = _load_tool_module("vm_smoke_server")
    argv = [
        "--host",
        host,
        "--port",
        str(port),
        "--region",
        region,
        "--backend",
        backend,
        "--image-dir",
        config.image_dir,
    ]
    if capture_image:
        scene_name = _CAPTURE_SCENE_MAP.get(capture_image)
        if scene_name is None:
            raise SystemExit(f"未知任务卡：{capture_image!r}（可选：{', '.join(_CAPTURE_SCENE_MAP)}）")
        argv += ["--initial-scene", scene_name]
    if capture_fail:
        argv.append("--capture-fail")
    if moves:
        argv += ["moved", *_convert_moves(moves)]
    else:
        argv.append("initial")

    switch_ip = host_info.get_switch_ip()
    click.echo("接入提示：到 Web 配置页把 VISION_HOST 改为本机 IP 并保存（热更新免重启）：")
    click.echo(f"  本机有线 IP: {switch_ip or '未检测到，请手动确认'}:{port}")
    if capture_image:
        click.echo(f"初始场景：{_CAPTURE_SCENE_MAP[capture_image]}（CAPTURE 从该场景图像池循环取图）")
    if moves:
        click.echo(f"已移动物块：{', '.join(moves)}")
    raise SystemExit(smoke.main(argv))


@debug.command(name="robot")
@click.option("--host", default="0.0.0.0", show_default=True, help="监听地址")
@click.option("--port", default=8888, show_default=True, type=int, help="监听端口")
@click.option(
    "--pose", default=None, metavar="X,Y,Z", help="启动/原点 位姿（'x,y,z' 或全量 7 分量；默认 0.3,-0.2,0.15）"
)
@click.option(
    "--latency", default=0.0, show_default=True, type=float, help="运动命令响应前 sleep 秒数（模拟机械臂运动耗时）"
)
@click.option("--error-cmd", default=None, metavar="CMD", help="ERROR 注入：指定命令（如 MOVEJ）恒回 ERROR,INJECTED")
@click.option("--http-port", default=9091, show_default=True, type=int, help="HTTP 控制页端口")
@click.option("--presets", default=None, metavar="PATH", help="预设位姿 JSON 文件路径（默认使用包内 presets.json）")
def debug_robot(
    host: str, port: int, pose: str | None, latency: float, error_cmd: str | None, http_port: int, presets: str | None
) -> None:
    """启动 AUBO 冒烟服务端（asyncio TCP + Web 控制页，替代真实机械臂离线联调）。

    与现役 robot_tcp_server.aubo 同角色（机器人做 TCP 服务端）：完整实现 13 条命令，
    含四元数旋转和 IK 越界检查。Web 控制页可实时调位姿、切预设、注入故障。
    """
    from embodied_agent.gui.ops import host_info

    smoke = _load_tool_module("aubo_smoke_server")
    argv = ["--host", host, "--port", str(port), "--latency", str(latency), "--http-port", str(http_port)]
    if pose:
        argv += ["--pose", pose]
    if error_cmd:
        argv += ["--error-cmd", error_cmd]
    if presets:
        argv += ["--presets", presets]

    switch_ip = host_info.get_switch_ip()
    click.echo("接入提示：Web 配置页确认 ROBOT_MODE=client，并把 ROBOT_HOST 改为本机 IP 保存（热更新免重启）：")
    click.echo(f"  本机有线 IP: {switch_ip or '未检测到，请手动确认'}:{port}")
    click.echo(f"  Web 控制页: http://{switch_ip or '127.0.0.1'}:{http_port}")
    raise SystemExit(smoke.main(argv))


@cli.command()
def serve() -> None:
    """启动 Agent 主控 + Web GUI（串联所有模块）。"""
    from pathlib import Path

    import socketio
    import uvicorn
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles

    from embodied_agent.agent.context import AgentContext
    from embodied_agent.agent.evidence import EvidenceStore
    from embodied_agent.agent.orchestrator import AgentOrchestrator
    from embodied_agent.ai.client import AIClient
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.routes import create_router
    from embodied_agent.gui.server import GuiServer
    from embodied_agent.motion.configuration import LegacyMotionProfiles, MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.client import RobotClient
    from embodied_agent.robot.service import RobotService
    from embodied_agent.runtime_config import prepare_runtime_config
    from embodied_agent.speech.announcer import Announcer
    from embodied_agent.speech.client import SpeechClient
    from embodied_agent.vision.protocol import create_protocol
    from embodied_agent.vision.service import VisionService
    from embodied_agent.vision.vm_client import VmClient

    config = AppConfig()
    runtime_paths = prepare_runtime_config(
        legacy_motion=LegacyMotionProfiles(
            hover=config.speed_gear_hover,
            descend=config.speed_gear_descend,
            ascend=config.speed_gear_ascend,
            travel=config.speed_gear_travel,
            calibration=config.speed_gear_calibration,
        )
    )
    config.waypoint_file = str(runtime_paths.waypoints)
    gui = GuiServer(config)

    # 组合根注入进程默认日志 sink：未显式注入 logger 的模块也经 AgentLogger 记录
    from embodied_agent.logging_utils import set_default_sink

    set_default_sink(gui.logger)

    # 底层客户端（asyncio 原生）
    vm_client = VmClient(
        host=config.vision_host,
        port=config.vision_port,
        timeout=config.vision_timeout,
        image_dir=config.image_dir,
        protocol=create_protocol(config.vm_protocol),
        capture_cmd=config.vision_capture_cmd,
        logger=gui.logger,
    )
    robot_client = RobotClient(host=config.robot_host, port=config.robot_port, logger=gui.logger)
    ai = AIClient(
        base_url=config.ai_base_url,
        model=config.ai_model,
        max_tokens=config.ai_max_tokens,
        temperature=config.ai_temperature,
        timeout_s=config.ai_timeout_s,
        api_key=config.ai_api_key,
        logger=gui.logger,
    )
    speech_client = SpeechClient(base_url=config.speech_url, assets_dir=config.speech_assets_dir, logger=gui.logger)
    # 播报唯一入口（issue #340）：业务播报全部经 Announcer 串行发出；client 只保留输入侧
    announcer = Announcer(speech_client)

    # 色块检测服务：全局单例（不依赖 Agent 生命周期），OpenCV 后端与 GUI 路由
    # 共用同一实例 → 颜色档案存储随之单例，标定写盘与检测读取缓存天然一致（issue #94）
    from embodied_agent.vision.opencv.detection_service import DetectionService

    detection = DetectionService()

    # 标定层目录：进程内唯一生产实例（issue #401 实例归一）。vision 后端启动快照、
    # 放置校正/补偿服务与 GUI 路由全部共享此实例；「写入即通知」的订阅注册见下文组合根。
    from embodied_agent.calibration.homography_catalog import HomographyCatalog

    homography_catalog = HomographyCatalog()

    # 检测后端（vision_backend 切换；两适配器都输出绝对坐标米）
    if config.vision_backend == "opencv":
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

        # 扫描新标定目录加载全部观察位的全部标定层（旧格式拒绝读取）；
        # 标定完成后的热更新走 VisionService.reload_calibration，免重启
        backend = OpenCVDetectBackend.load_all(
            homography_catalog, image_dir=config.image_dir, vm_client=vm_client, detection=detection
        )
        loaded = backend.loaded_layer_count
        if loaded:
            gui.logger.log("vision", "opencv_init", f"OpenCV 后端已加载 {loaded} 个标定层")
    else:
        from embodied_agent.vision.vm_adapter import VmDetectAdapter

        # VM 适配器按拍照位姿 + 偏移 + 相机→吸盘平移直接解算绝对坐标（issue #424 内联）
        backend = VmDetectAdapter(vm_client, config)

    vision_service = VisionService(vm_client, backend, logger=gui.logger, image_presentation=gui.task_images)
    if config.vision_backend == "opencv":
        backend.set_capture_observer(vision_service.on_image_captured)
    robot_service = RobotService(robot_client, gui.waypoints, config, logger=gui.logger)

    # 配置事务管家（issue #309）：设置页/语音切换/debug 软限位共享同一提交语义
    from embodied_agent.config_committer import ConfigCommitter

    gui.set_config_committer(
        ConfigCommitter(
            config,
            appliers=_build_config_appliers(
                ai=ai, speech_client=speech_client, vision_service=vision_service, robot_service=robot_service
            ),
            logger=gui.logger,
        )
    )
    motion_manager = MotionManager(
        MotionConfigurationRepository(runtime_paths.motion_assignments),
        robot_service,
        logger=gui.logger,
    )

    # 放置专用六自由度校正：全局结果始终由当前基础标定下的生效样本派生。
    from embodied_agent.calibration.placement import PlacementCorrectionStore
    from embodied_agent.calibration.placement_session import PlacementCorrectionService
    from embodied_agent.calibration.verticality import VerticalityStore

    # 垂直度校正存储先于各服务创建：指纹并入两层指纹链（issue #268 失效链）
    verticality_store = VerticalityStore()

    placement_store = PlacementCorrectionStore()
    placement_correction = PlacementCorrectionService(
        robot=robot_service,
        vision=vision_service,
        catalog=homography_catalog,
        store=placement_store,
        config=config,
        motion=motion_manager,
        is_task_busy=lambda: gui.get_state() != "idle",
        operation_gate=gui.robot_operation_gate,
        verticality_store=verticality_store,
        logger=gui.logger,
    )

    # 放置自动补偿校正：独立 yaw 与共享工具推压经验只读注入放置热路径（issue #265/#328）。
    from embodied_agent.calibration.compensation_session import PlacementCompensationService
    from embodied_agent.calibration.compensation_store import PlacementCompensationStore

    compensation_store = PlacementCompensationStore()
    placement_compensation = PlacementCompensationService(
        robot=robot_service,
        catalog=homography_catalog,
        store=compensation_store,
        config=config,
        motion=motion_manager,
        is_task_busy=lambda: gui.get_state() != "idle",
        vision=vision_service,
        operation_gate=gui.robot_operation_gate,
        mean_correction_reader=placement_correction.current_correction,
        verticality_store=verticality_store,
        logger=gui.logger,
    )

    # 写入即通知（issue #401）：标定层目录变更的订阅注册全部在组合根，
    # 实现集中在模块级 register_homography_catalog_subscribers（测试夹具复用同函数锁定接线）
    register_homography_catalog_subscribers(
        homography_catalog,
        vision=vision_service,
        placement_correction=placement_correction,
        placement_compensation=placement_compensation,
    )

    # ΔT_mean 折算迁移（issue #331 切片 1，ADR 0013）：启动时一次性把存量人工六自由度
    # 折算进垂直度/共享 yaw/工具推压/高度偏移四个 owner。必须在垂直度服务构建之前
    # （其构造函数缓存 ΔR），迁移后刷新两个校正服务的快照。
    from embodied_agent.calibration.placement_migration import run_placement_migration

    migration_audit = run_placement_migration(
        placement_store=placement_store,
        verticality_store=verticality_store,
        compensation_store=compensation_store,
        catalog=homography_catalog,
    )
    if migration_audit is not None:
        gui.logger.log(
            "placement_migration",
            "migration_applied",
            f"ΔT_mean 已折算迁移（ADR 0013）：{migration_audit['plan']}",
        )
        placement_correction.refresh_current_correction()
        placement_compensation.refresh_state()

    # 任务二工作区 aggregate(issue #311):台面模型的唯一 owner——建图先验、占用/已放、
    # 候选排除、板跟随裁决与「补偿持久化成功后才发布新先验」的提交顺序
    from embodied_agent.agent.workspace import AssemblyWorkspace

    workspace = AssemblyWorkspace(placement_compensation, log=gui.logger.log)

    # 吸盘垂直度标定（issue #268/#254）：确认后触发失效链——ΔT_mean 与补偿经验作废
    from embodied_agent.calibration.verticality_session import VerticalityCalibrationService

    def _on_verticality_change() -> None:
        placement_correction.refresh_current_correction()
        placement_compensation.refresh_state()

    verticality = VerticalityCalibrationService(
        robot=robot_service,
        waypoints=gui.waypoints,
        store=verticality_store,
        config=config,
        motion=motion_manager,
        is_task_busy=lambda: gui.get_state() != "idle",
        operation_gate=gui.robot_operation_gate,
        on_change=_on_verticality_change,
        logger=gui.logger,
    )

    # 三类服务均构建完成后一次性绑定完整校正栈，避免 RobotService 暴露部分注入中间态。
    from embodied_agent.calibration.placement import RigidCorrection
    from embodied_agent.robot.placement_composition import PlacementCorrectionStack

    def _placement_correction_stack(tray_key: str | None) -> PlacementCorrectionStack:
        snapshot = placement_compensation.correction_snapshot(tray_key)
        return PlacementCorrectionStack(
            verticality_correction=verticality.current_correction() or RigidCorrection(),
            place_height_offset_m=placement_correction.place_height_offset(),
            learned_yaw_deg=snapshot.learned_yaw_deg,
            board_yaw_deg=snapshot.board_yaw_deg,
            tool_push_correction=snapshot.tool_push_correction,
            tool_tip=verticality.current_tool_tip(),
        )

    robot_service.set_placement_correction_stack_provider(_placement_correction_stack)

    # 上下文 + 主控
    ctx = AgentContext(
        config=config,
        speech=speech_client,
        announcer=announcer,
        vision=vision_service,
        robot=robot_service,
        motion=motion_manager,
        ai=ai,
        workspace=workspace,
        evidence=EvidenceStore(),
        gui=gui,
        logger=gui.logger,
    )
    # 板位姿跟随（issue #273/#311，ADR 0011）：全板观测 I/O 编排;裁决与提交归 workspace
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower

    ctx.board_follow = BoardPoseFollower(ctx)
    # 反应式视觉搜索（issue #341，ADR 0014）：现拍失败时遍历本区站位恢复观测
    from embodied_agent.agent.tasks.visual_search import VisualSearcher

    ctx.visual_search = VisualSearcher(ctx)
    orchestrator = AgentOrchestrator(ctx)

    async def _cancel_external_operation() -> None:
        if placement_compensation.is_active():
            await placement_compensation.cancel()
        elif verticality.is_active():
            await verticality.cancel()
        else:
            await placement_correction.cancel()

    orchestrator.set_external_operation_guard(
        is_busy=lambda: (
            placement_correction.is_active() or placement_compensation.is_active() or verticality.is_active()
        ),
        cancel=_cancel_external_operation,
    )
    gui.set_orchestrator(orchestrator)
    gui.set_placement_correction(placement_correction)

    # 构建 FastAPI + Socket.IO ASGI 应用
    app = FastAPI(title="Embodied Agent GUI")
    app.include_router(
        create_router(
            gui,
            config,
            catalog=homography_catalog,
            robot=robot_service,
            motion=motion_manager,
            image_dir=config.image_dir,
            detection=detection,
            placement_correction=placement_correction,
            placement_compensation=placement_compensation,
            verticality=verticality,
        )
    )
    from embodied_agent.debug.router import create_debug_router

    app.include_router(create_debug_router(gui, config))  # Debug 页路由（/api/debug/*，issue #21/#67）

    # 静态前端（构建后的 dist/）
    frontend_dist = Path(__file__).parent / "gui" / "frontend" / "dist"
    if frontend_dist.exists():
        app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")

    gui._register_events()
    asgi_app = socketio.ASGIApp(gui.sio, other_asgi_app=app)

    async def main() -> None:
        # 启动日志以协议往返为准：纯 TCP 握手不能冒充设备业务就绪。
        # 首次探活失败不阻塞启动，后续命令仍可锁内惰性重连。
        robot_connected = await robot_service.probe()
        if robot_connected:
            gui.logger.log("robot", "connect", f"已连接 AUBO {config.robot_host}:{config.robot_port}")
        else:
            gui.logger.log(
                "robot", "connect_fail", f"AUBO 未连接 {config.robot_host}:{config.robot_port}（使用时自动重连）"
            )

        # 视觉同样以 PING 非空回执确认业务链路，而非只看 TCP 握手。
        if await vision_service.probe():
            gui.logger.log("vision", "connect", f"VisionMaster 已连接 {config.vision_host}:{config.vision_port}")
        else:
            gui.logger.log("vision", "connect_fail", "VisionMaster 未连接（可稍后重试）")

        # 连接语音服务（可选，连不上不影响 Agent 启动，文字指令仍可用）
        if await speech_client.connect():
            gui.logger.log("speech", "connect", f"语音服务已连接 {config.speech_url}")
        else:
            gui.logger.log("speech", "connect_fail", f"语音服务未连接 {config.speech_url}（文字指令仍可用）")
        gui.logger.log("agent", "start", "Agent 主控启动")

        # 健康监控生命周期归组合根（issue #322）：启动即拉起看门狗，
        # 不再等首个 GUI 请求惰性启动；首个 GUI 请求处仍保留幂等兜底。
        await gui.start_health_monitor()

        # 启动 Agent 事件循环（后台任务）
        agent_task = asyncio.create_task(orchestrator.run())

        # 启动日志采集：EAI_BOX 推送接收（专用端口）+ PC 语音文件 tail
        # 任务必须持有引用：asyncio 对 task 只持弱引用，裸 create_task 会被 GC 提前
        # 回收（"Task was destroyed but it is pending"，日志采集无声死掉的根因）
        from embodied_agent.gui.log_ingest import LogIngestServer
        from embodied_agent.gui.log_tail import FileLogTail

        ingest_task = asyncio.create_task(
            LogIngestServer(gui, port=config.log_ingest_port, log_dir=config.log_dir).start()
        )
        tail_task = asyncio.create_task(FileLogTail(gui, Path(config.log_dir), "speech_", "speech").run())
        gui.logger.log("log", "ingest_start", f"日志采集启动（ingest 端口 {config.log_ingest_port}）")

        # 启动 Web 服务
        server_config = uvicorn.Config(asgi_app, host=config.web_host, port=config.web_port, log_level="info")
        server = uvicorn.Server(server_config)

        browser_task: asyncio.Task | None = None
        if config.web_open:
            browser_task = asyncio.create_task(_open_browser_when_ready(config.web_host, config.web_port))

        tasks = [agent_task, ingest_task, tail_task]
        if browser_task is not None:
            tasks.append(browser_task)

        async def _close_runtime() -> None:
            # 先停看门狗，避免设备关闭过程中又发起新探活。
            monitor_result = await asyncio.gather(gui.close_health_monitor(), return_exceptions=True)
            # 先停播报消费协程，再断语音连接（避免在途播报撞上断连）
            await announcer.close()
            labels = ("健康监控", *(SERVICE_LABELS[service_id] for service_id in SERVICE_ORDER))
            device_results = await asyncio.gather(
                robot_service.close(),
                vision_service.close(),
                speech_client.disconnect(),
                ai.close(),
                return_exceptions=True,
            )
            results = (*monitor_result, *device_results)
            for label, result in zip(labels, results, strict=True):
                if isinstance(result, BaseException):
                    gui.logger.log("agent", "shutdown_error", f"关闭{label}资源失败: {result}", level="warning")

        try:
            await _serve_with_exit_cleanup(server, _close_runtime)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(main())


# ─── sim：全量仿真三件套一键启动（issue #408，sim 长线分支） ───


@cli.command()
@click.option("--host", default="0.0.0.0", show_default=True, help="三件套监听地址")
@click.option("--robot-port", default=None, type=int, help="仿真机械臂 TCP 端口（默认取 AppConfig.robot_port=8888）")
@click.option("--vision-port", default=None, type=int, help="仿真视觉 TCP 端口（默认取 AppConfig.vision_port=8000）")
@click.option("--panel-port", default=None, type=int, help="Web 面板端口（默认取 PANEL_DEFAULT_PORT=8090）")
@click.option("--seed", default=None, type=int, help="世界布局/渲染噪声种子（不传为真随机；同种子完全复现）")
@click.option("--image-dir", default=None, metavar="PATH", help="CAPTURE 拍照图保存目录（默认取 AppConfig.image_dir）")
@click.option("--time-scale", default=1.0, show_default=True, type=float, help="运动时间加速因子（1.0 = 真机速度）")
@click.option("--capture-fail", is_flag=True, help="故障注入：CAPTURE 一律回 FAILED 不写图")
def sim(
    host: str,
    robot_port: int | None,
    vision_port: int | None,
    panel_port: int | None,
    seed: int | None,
    image_dir: str | None,
    time_scale: float,
    capture_fail: bool,
) -> None:
    """一键启动全量仿真三件套：仿真机械臂 TCP + 仿真视觉 TCP + Web 面板。

    三件套共享同一个 SimWorld：机械臂 TCP 全真 AUBO 协议（真运动时长 + 真物理），
    视觉 TCP 兼容 VmClient（CAPTURE 按当前法兰位姿出真渲染图），Web 面板供观察与
    裁判操作。端口默认值同真机，.env 只需把 ROBOT_HOST/VISION_HOST 改为 127.0.0.1
    即完成对接。
    """
    import logging
    import sys

    from loguru import logger as loguru_logger

    from embodied_agent.config import AppConfig
    from embodied_agent.logging_utils import LoguruSink, set_default_sink
    from simulator.runner import run_sim
    from simulator.web import PANEL_DEFAULT_PORT

    config = AppConfig()
    robot_port = robot_port if robot_port is not None else config.robot_port
    vision_port = vision_port if vision_port is not None else config.vision_port
    panel_port = panel_port if panel_port is not None else PANEL_DEFAULT_PORT
    image_dir = image_dir if image_dir is not None else config.image_dir

    # 日志：TCP 服务走 stdlib logging；runner 结构化记录经 logging_utils 默认 sink
    # （对齐语音进程组合根的 LoguruSink 接法）
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    loguru_logger.remove()
    loguru_logger.add(sys.stderr, level=config.log_level, format="{level} {message}")
    set_default_sink(LoguruSink(loguru_logger))

    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    click.echo("仿真三件套启动中（Ctrl+C 退出）：")
    click.echo(f"  仿真机械臂 TCP : {probe_host}:{robot_port}（time_scale={time_scale}）")
    click.echo(f"  仿真视觉 TCP   : {probe_host}:{vision_port}（image_dir={image_dir}）")
    click.echo(f"  Web 面板       : http://{probe_host}:{panel_port}")
    click.echo("对接指引：.env 把 ROBOT_HOST / VISION_HOST 改为 127.0.0.1 即完成对接（端口同真机默认）。")

    asyncio.run(
        run_sim(
            host=host,
            robot_port=robot_port,
            vision_port=vision_port,
            panel_port=panel_port,
            seed=seed,
            image_dir=image_dir,
            time_scale=time_scale,
            capture_fail=capture_fail,
        )
    )
    click.echo("仿真三件套已退出。")


if __name__ == "__main__":
    cli()
