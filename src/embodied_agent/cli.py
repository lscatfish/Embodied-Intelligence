"""Embodied Agent CLI."""

from __future__ import annotations

import asyncio
import socket
import webbrowser

import click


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


@debug.command(name="vision-error")
@click.option("--waypoint", default="source_area_obs", show_default=True, help="观察位点位名（需已示教并完成标定）")
@click.option(
    "--shape",
    "shape_name",
    default="grid3x3",
    show_default=True,
    help="网格形状（GridShape 注册名：grid3x3/ring8/cross5/grid4x4）",
)
@click.option("--step-mm", default=25.0, show_default=True, type=float, help="网格步长（mm）")
@click.option("--output-root", default=None, help="输出根目录（默认 data/vision_error）")
@click.option("--ring-bounds", default="0.333,0.667", show_default=True, help="环带内/外界（归一化半径，逗号分隔）")
@click.option("--min-samples", default=5, show_default=True, type=int, help="单色样本不足警示线")
def debug_vision_error(
    waypoint: str, shape_name: str, step_mm: float, output_root: str | None, ring_bounds: str, min_samples: int
) -> None:
    """视觉误差自一致性测量（issue #255）：网格走位拍照 + 手调补点，六色同帧采样。

    色块固定不动，臂在观察平面内 XY 平移采样；同一色块世界坐标散差即视觉链路
    误差。网格走完后进入手调补点（回车拍照、q 结束），全部原图/位姿/样本落盘。
    """
    asyncio.run(_vision_error_main(waypoint, shape_name, step_mm, output_root, ring_bounds, min_samples))


def _parse_ring_bounds(raw: str) -> tuple[float, float]:
    """解析 "内界,外界" 环界参数；格式非法显式报错。"""
    from embodied_agent.vision.error_analysis import DEFAULT_RING_BOUNDS

    try:
        inner, outer = (float(part.strip()) for part in raw.split(","))
    except ValueError:
        raise SystemExit(
            f"环界格式非法（应为 内界,外界 如 0.333,0.667）: {raw!r}，默认 {DEFAULT_RING_BOUNDS}"
        ) from None
    if not 0 < inner < outer:
        raise SystemExit(f"环界必须满足 0 < 内界 < 外界: {raw!r}")
    return (inner, outer)


def _echo_station_outcome(outcome) -> None:
    """站位结果回显（网格/手调两段共用）。"""
    if outcome.status == "rejected":
        click.echo(f"  [{outcome.label}] 已拒绝：{outcome.reject_reason}")
    else:
        click.echo(
            f"  [{outcome.label}] 检出 {len(outcome.detected_colors)} 色"
            + (f"，缺失 {','.join(outcome.missing_colors)}" if outcome.missing_colors else "")
        )


async def _vision_error_main(
    waypoint: str, shape_name: str, step_mm: float, output_root: str | None, ring_bounds: str, min_samples: int
) -> None:
    from embodied_agent.config import AppConfig
    from embodied_agent.motion.configuration import LegacyMotionProfiles, MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.client import RobotClient
    from embodied_agent.robot.service import RobotService
    from embodied_agent.robot.waypoint import WaypointManager
    from embodied_agent.runtime_config import prepare_runtime_config
    from embodied_agent.transform.coordinate import CoordinateTransform
    from embodied_agent.vision.error_session import (
        DEFAULT_OUTPUT_ROOT,
        VisionErrorSessionError,
        VisionErrorSessionService,
    )
    from embodied_agent.vision.opencv.backend import CalibrationNotReadyError, OpenCVDetectBackend
    from embodied_agent.vision.opencv.detection_service import DetectionService
    from embodied_agent.vision.protocol import create_protocol
    from embodied_agent.vision.vm_client import VmClient

    config = AppConfig()

    # 零兜底：机械臂/VM 连接失败显式报错退出（现场快速排查）
    robot_client = RobotClient(host=config.robot_host, port=config.robot_port)
    if not await robot_client.establish():
        raise SystemExit(f"无法连接机械臂 {config.robot_host}:{config.robot_port}")
    vm_client = VmClient(
        host=config.vision_host,
        port=config.vision_port,
        timeout=config.vision_timeout,
        image_dir=config.image_dir,
        protocol=create_protocol(config.vm_protocol),
        capture_cmd=config.vision_capture_cmd,
    )
    if not await vm_client.connect():
        raise SystemExit(f"无法连接 VisionMaster {config.vision_host}:{config.vision_port}")

    # 测量口径与生产一致：DetectionService 单例 + OpenCV 后端全量加载标定层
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
    robot = RobotService(robot_client, WaypointManager(config.waypoint_file), config, CoordinateTransform(config))
    backend = OpenCVDetectBackend.load_all(
        image_dir=config.image_dir, vm_client=vm_client, detection=DetectionService()
    )
    # 走位必须跨运动边界（MotionManager → HomographyMotion），与九点标定扫点同语义
    motion = await MotionManager(
        MotionConfigurationRepository(runtime_paths.motion_assignments), robot
    ).start_homography()
    session = VisionErrorSessionService(
        robot=robot,
        backend=backend,
        motion=motion,
        waypoint=waypoint,
        shape_name=shape_name,
        step_mm=step_mm,
        output_root=output_root or DEFAULT_OUTPUT_ROOT,
        ring_bounds=_parse_ring_bounds(ring_bounds),
        min_samples=min_samples,
    )
    try:
        info = await session.start()
    except (VisionErrorSessionError, CalibrationNotReadyError) as exc:
        raise SystemExit(str(exc)) from exc

    click.echo(f"输出目录: {info['output_dir']}")
    click.echo(f"开始网格走位：{info['shape']} {info['grid_points']} 点，步长 {info['step_mm']:.0f}mm")
    await motion.return_to_observation(waypoint)  # 先回观察位，网格偏移以观察位为基准
    for outcome in await session.run_grid():
        _echo_station_outcome(outcome)

    click.echo("网格完成。手调补点：jog 到位后回车拍照，输入 q 结束。")
    while True:
        answer = await asyncio.to_thread(input, "回车拍照 / q 结束: ")
        if answer.strip().lower() == "q":
            break
        _echo_station_outcome(await session.capture_manual())

    report_path = await session.finalize()
    click.echo(f"\n报告已生成: {report_path}")
    click.echo(report_path.read_text(encoding="utf-8"))
    await vm_client.disconnect()
    await robot_client.disconnect()


@debug.command(name="vision-error-recompute")
@click.argument("session_dir", type=click.Path(exists=True, file_okay=False))
@click.option(
    "--algorithm",
    "algorithm_names",
    multiple=True,
    default=["minarect"],
    show_default=True,
    help="解算算法（可多次指定做 A/B；当前注册：minarect=生产 minAreaRect）",
)
@click.option("--ring-bounds", default="0.333,0.667", show_default=True, help="环带内/外界（归一化半径，逗号分隔）")
@click.option("--min-samples", default=5, show_default=True, type=int, help="单色样本不足警示线")
def debug_vision_error_recompute(
    session_dir: str, algorithm_names: tuple[str, ...], ring_bounds: str, min_samples: int
) -> None:
    """视觉误差离线重算（issue #255）：对存盘会话用注入算法重新解算并出对比报告。

    用完全相同的输入（原图 + 站位位姿 + 标定层）做算法 A/B，无需二次现场测量。
    """
    asyncio.run(_vision_error_recompute_main(session_dir, algorithm_names, ring_bounds, min_samples))


async def _vision_error_recompute_main(
    session_dir: str, algorithm_names: tuple[str, ...], ring_bounds: str, min_samples: int
) -> None:
    from embodied_agent.vision.error_recompute import ErrorRecomputeService, RecomputeError, resolve_algorithm

    try:
        algorithms = [resolve_algorithm(name) for name in algorithm_names]
        result = await ErrorRecomputeService().recompute(
            session_dir, algorithms, ring_bounds=_parse_ring_bounds(ring_bounds), min_samples=min_samples
        )
    except RecomputeError as exc:
        raise SystemExit(str(exc)) from exc
    click.echo(f"对比报告: {result.compare_path}")
    click.echo(result.compare_path.read_text(encoding="utf-8"))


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
    from embodied_agent.speech.client import SpeechClient
    from embodied_agent.transform.coordinate import CoordinateTransform
    from embodied_agent.vision.protocol import create_protocol
    from embodied_agent.vision.service import VisionService, WorldState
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

    # 服务对象（高阶方法封装）
    transform = CoordinateTransform(config)
    world = WorldState()

    # 色块检测服务：全局单例（不依赖 Agent 生命周期），OpenCV 后端与 GUI 路由
    # 共用同一实例 → 颜色档案存储随之单例，标定写盘与检测读取缓存天然一致（issue #94）
    from embodied_agent.vision.opencv.detection_service import DetectionService

    detection = DetectionService()

    # 检测后端（vision_backend 切换；两适配器都输出绝对坐标米）
    if config.vision_backend == "opencv":
        from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

        # 扫描新标定目录加载全部观察位的全部标定层（旧格式拒绝读取）；
        # 标定完成后的热更新走 VisionService.reload_calibration，免重启
        backend = OpenCVDetectBackend.load_all(image_dir=config.image_dir, vm_client=vm_client, detection=detection)
        loaded = backend.loaded_layer_count
        if loaded:
            gui.logger.log("vision", "opencv_init", f"OpenCV 后端已加载 {loaded} 个标定层")
    else:
        from embodied_agent.vision.vm_adapter import VmDetectAdapter

        # VM 适配器与 RobotService 共享同一 transform：前者解算绝对坐标，后者合成位姿
        backend = VmDetectAdapter(vm_client, transform)

    vision_service = VisionService(vm_client, backend, world, logger=gui.logger)
    robot_service = RobotService(robot_client, gui.waypoints, config, transform, logger=gui.logger)
    motion_manager = MotionManager(
        MotionConfigurationRepository(runtime_paths.motion_assignments),
        robot_service,
        logger=gui.logger,
    )

    # 放置专用六自由度校正：全局结果始终由当前基础标定下的生效样本派生。
    from embodied_agent.calibration.homography_catalog import HomographyCatalog
    from embodied_agent.calibration.placement import PlacementCorrectionStore
    from embodied_agent.calibration.placement_session import PlacementCorrectionService

    placement_store = PlacementCorrectionStore()
    placement_correction = PlacementCorrectionService(
        robot=robot_service,
        vision=vision_service,
        catalog=HomographyCatalog(),
        store=placement_store,
        config=config,
        motion=motion_manager,
        is_task_busy=lambda: gui.get_state() != "idle",
        operation_gate=gui.robot_operation_gate,
        logger=gui.logger,
    )
    robot_service.set_placement_correction_provider(placement_correction.current_correction)

    # 上下文 + 主控
    ctx = AgentContext(
        config=config,
        speech=speech_client,
        vision=vision_service,
        robot=robot_service,
        motion=motion_manager,
        ai=ai,
        world=world,
        evidence=EvidenceStore(),
        gui=gui,
        logger=gui.logger,
    )
    orchestrator = AgentOrchestrator(ctx)
    orchestrator.set_external_operation_guard(
        is_busy=placement_correction.is_active,
        cancel=placement_correction.cancel,
    )
    gui.set_orchestrator(orchestrator)
    gui.set_placement_correction(placement_correction)

    # 构建 FastAPI + Socket.IO ASGI 应用
    app = FastAPI(title="Embodied Agent GUI")
    app.include_router(
        create_router(
            gui,
            config,
            robot=robot_service,
            motion=motion_manager,
            image_dir=config.image_dir,
            detection=detection,
            placement_correction=placement_correction,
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
        # 机器人连接：PC 主动连机械臂（机器人做服务端）；首连失败不阻塞启动
        # （与视觉/语音一致的软失败，使用时惰性重连）
        robot_connected = await robot_client.establish()
        if robot_connected:
            gui.logger.log("robot", "connect", f"已连接 AUBO {config.robot_host}:{config.robot_port}")
        else:
            gui.logger.log(
                "robot", "connect_fail", f"AUBO 未连接 {config.robot_host}:{config.robot_port}（使用时自动重连）"
            )

        # 连接视觉
        if await vm_client.connect():
            gui.logger.log("vision", "connect", f"VisionMaster 已连接 {config.vision_host}:{config.vision_port}")
        else:
            gui.logger.log("vision", "connect_fail", "VisionMaster 未连接（可稍后重试）")

        # 连接语音服务（可选，连不上不影响 Agent 启动，文字指令仍可用）
        if await speech_client.connect():
            gui.logger.log("speech", "connect", f"语音服务已连接 {config.speech_url}")
        else:
            gui.logger.log("speech", "connect_fail", f"语音服务未连接 {config.speech_url}（文字指令仍可用）")
        gui.logger.log("agent", "start", "Agent 主控启动")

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

        await server.serve()

        tasks = [agent_task, ingest_task, tail_task]
        if browser_task is not None:
            tasks.append(browser_task)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(main())


if __name__ == "__main__":
    cli()
