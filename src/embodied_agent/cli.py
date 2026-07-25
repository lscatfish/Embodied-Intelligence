"""Embodied Agent CLI."""

from __future__ import annotations

import click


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


def _single_image_pool(image_name: str) -> str:
    """把指定任务卡照片放进独立目录（单文件照片池 → CAPTURE 永远返回它）。

    冒烟服务端零改动：池内只有一张图，循环取图恒为这张。
    """
    from pathlib import Path

    src = Path("data/image_pool") / f"{image_name}.jpeg"
    if not src.exists():
        raise SystemExit(f"任务卡照片不存在: {src}（先把照片复制到 data/image_pool/）")
    pool_dir = Path("data/image_pool") / f".single_{image_name}"
    pool_dir.mkdir(parents=True, exist_ok=True)
    dst = pool_dir / src.name
    if not dst.exists() or dst.stat().st_size != src.stat().st_size:
        dst.write_bytes(src.read_bytes())
    return str(pool_dir)


@cli.group()
def debug() -> None:
    """模块级调试工具（冒烟服务，离线联调）。"""


def _load_tool_module(tool_name: str):
    """importlib 加载 tools/<tool_name>/main.py（含 sys.modules 注册，dataclass 需要）。"""
    import importlib.util
    import sys
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        f"{tool_name}_main", Path(__file__).resolve().parents[2] / "tools" / tool_name / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@debug.command(name="vm")
@click.option("--region", type=click.Choice(["block", "tray"]), required=True,
              help="固定观察区域：block=物块源区，tray=托盘区（拍照不区分区域，始终可用）")
@click.option("--host", default="0.0.0.0", show_default=True, help="监听地址")
@click.option("--port", default=8000, show_default=True, type=int, help="监听端口")
@click.option("--capture-image", "capture_image",
              type=click.Choice(["taskcard1", "taskcard2"]), default=None,
              help="CAPTURE 固定返回的任务卡照片（不指定则照片池循环取图）")
@click.option("--capture-fail", is_flag=True, help="模拟拍照失败（CAPTURE 一律回 FAILED）")
def debug_vm(region: str, host: str, port: int, capture_image: str | None, capture_fail: bool) -> None:
    """启动 VisionMaster 冒烟服务端（检测 + 拍照，替代真实 VM 离线联调）。"""
    from embodied_agent.gui import host_info

    smoke = _load_tool_module("vm_smoke_server")
    image_pool = _single_image_pool(capture_image) if capture_image else "./data/image_pool"
    argv = [
        "--host", host, "--port", str(port), "--region", region,
        "--image-dir", "./data/images", "--image-pool", image_pool,
    ]
    if capture_fail:
        argv.append("--capture-fail")
    argv.append("initial")

    switch_ip = host_info.get_switch_ip()
    click.echo("接入提示：到 Web 配置页把 VISION_HOST 改为本机 IP 并保存（热更新免重启）：")
    click.echo(f"  本机有线 IP: {switch_ip or '未检测到，请手动确认'}:{port}")
    if capture_image:
        click.echo(f"拍照固定返回：{capture_image}（单文件照片池）")
    raise SystemExit(smoke.main(argv))


@debug.command(name="robot")
@click.option("--host", default="0.0.0.0", show_default=True, help="监听地址")
@click.option("--port", default=8888, show_default=True, type=int, help="监听端口")
@click.option("--pose", default=None, metavar="X,Y,Z",
              help="启动/原点 位姿（'x,y,z' 或全量 7 分量；默认 0.3,-0.2,0.15）")
@click.option("--latency", default=0.0, show_default=True, type=float,
              help="运动命令响应前 sleep 秒数（模拟机械臂运动耗时）")
@click.option("--error-cmd", default=None, metavar="CMD",
              help="ERROR 注入：指定命令（如 MOVEJ）恒回 ERROR,INJECTED")
def debug_robot(host: str, port: int, pose: str | None, latency: float, error_cmd: str | None) -> None:
    """启动 AUBO 冒烟服务端（状态化位姿，替代真实机械臂离线联调）。

    与现役 robot_tcp_server.aubo 同角色（机器人做 TCP 服务端）：MOVEJ/MOVEL
    更新内部位姿、相对命令平移、GETPOSE 回当前值，任务流程可离线跑全程。
    """
    from embodied_agent.gui import host_info

    smoke = _load_tool_module("aubo_smoke_server")
    argv = ["--host", host, "--port", str(port), "--latency", str(latency)]
    if pose:
        argv += ["--pose", pose]
    if error_cmd:
        argv += ["--error-cmd", error_cmd]

    switch_ip = host_info.get_switch_ip()
    click.echo("接入提示：Web 配置页确认 ROBOT_MODE=client，并把 ROBOT_HOST 改为本机 IP 保存（热更新免重启）：")
    click.echo(f"  本机有线 IP: {switch_ip or '未检测到，请手动确认'}:{port}")
    raise SystemExit(smoke.main(argv))


@cli.command()
def serve() -> None:
    """启动 Agent 主控 + Web GUI（串联所有模块）。"""
    import asyncio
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
    from embodied_agent.robot.client import RobotClient
    from embodied_agent.robot.service import RobotService
    from embodied_agent.speech.client import SpeechClient
    from embodied_agent.transform.coordinate import CoordinateTransform
    from embodied_agent.vision.protocol import create_protocol
    from embodied_agent.vision.service import VisionService, WorldState
    from embodied_agent.vision.vm_client import VmClient

    config = AppConfig()
    gui = GuiServer(config)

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
    robot_bind_host = "0.0.0.0" if config.robot_mode == "server" else config.robot_host
    robot_client = RobotClient(host=robot_bind_host, port=config.robot_port, mode=config.robot_mode,
                               logger=gui.logger)
    ai = AIClient(
        base_url=config.ai_base_url,
        model=config.ai_model,
        max_tokens=config.ai_max_tokens,
        temperature=config.ai_temperature,
        timeout_s=config.ai_timeout_s,
        api_key=config.ai_api_key,
        logger=gui.logger,
    )
    speech_client = SpeechClient(base_url=config.speech_url, assets_dir=config.speech_assets_dir,
                                 logger=gui.logger)

    # 服务对象（高阶方法封装）
    transform = CoordinateTransform(config)
    world = WorldState()
    vision_service = VisionService(vm_client, transform, world, logger=gui.logger)
    robot_service = RobotService(robot_client, gui.waypoints, config, logger=gui.logger)

    # 固定偏移校核：offset.json 存在时优先于 .env 的手动补偿值
    from embodied_agent.calibration.offset import CalibrationService, CalibrationStore

    calib_store = CalibrationStore()
    saved_offset = calib_store.load_offset()
    if saved_offset is not None:
        transform.set_offset(**saved_offset)
    calibration = CalibrationService(robot_service, vision_service, transform, calib_store,
                                     logger=gui.logger)

    # 上下文 + 主控
    ctx = AgentContext(
        config=config,
        speech=speech_client,
        vision=vision_service,
        robot=robot_service,
        ai=ai,
        world=world,
        evidence=EvidenceStore(),
        transform=transform,
        gui=gui,
        logger=gui.logger,
    )
    orchestrator = AgentOrchestrator(ctx)
    gui.set_orchestrator(orchestrator)

    # 构建 FastAPI + Socket.IO ASGI 应用
    app = FastAPI(title="Embodied Agent GUI")
    app.include_router(create_router(gui, config, calibration=calibration))
    from embodied_agent.gui.debug_routes import create_debug_router

    app.include_router(create_debug_router(gui))  # Debug 页路由（/api/debug/*，issue #21）

    # 静态前端（构建后的 dist/）
    frontend_dist = Path(__file__).parent / "gui" / "frontend" / "dist"
    if frontend_dist.exists():
        app.mount("/", StaticFiles(directory=str(frontend_dist), html=True), name="frontend")

    gui._register_events()
    asgi_app = socketio.ASGIApp(gui.sio, other_asgi_app=app)

    async def main() -> None:
        # 机器人连接：server 模式启动 accept 循环（后台常驻，Lua 断线自动重等）
        await robot_client.establish()
        if config.robot_mode == "server":
            gui.logger.log("robot", "listen", f"等待 AUBO 连接 (端口 {config.robot_port})")
        else:
            gui.logger.log("robot", "connect", f"主动连接 AUBO {config.robot_host}:{config.robot_port}")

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
        from embodied_agent.gui.log_ingest import LogIngestServer
        from embodied_agent.gui.log_tail import FileLogTail

        asyncio.create_task(LogIngestServer(gui, port=config.log_ingest_port, log_dir=config.log_dir).start())
        asyncio.create_task(FileLogTail(gui, Path(config.log_dir), "speech_", "speech").run())
        gui.logger.log("log", "ingest_start", f"日志采集启动（ingest 端口 {config.log_ingest_port}）")

        # 启动 Web 服务
        server_config = uvicorn.Config(asgi_app, host=config.web_host, port=config.web_port, log_level="info")
        server = uvicorn.Server(server_config)
        await server.serve()

        agent_task.cancel()
        await asyncio.gather(agent_task, return_exceptions=True)

    asyncio.run(main())


if __name__ == "__main__":
    cli()
