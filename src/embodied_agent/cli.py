# SPDX-License-Identifier: Apache-2.0
"""Embodied Agent CLI."""

from __future__ import annotations

import asyncio
import webbrowser
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, NamedTuple

import click

from embodied_agent.agent.observation.sites import AREA_CANDIDATE_ROLES
from embodied_agent.health import SERVICE_LABELS
from robot_protocol.waypoint_names import SCENE_OBS, TASK_CARD_OBS

if TYPE_CHECKING:
    from embodied_agent.agent.observation.sites import ObservationSiteStore
    from embodied_agent.ai.client import AIClient
    from embodied_agent.config import AppConfig
    from embodied_agent.config_committer import ConfigApplier
    from embodied_agent.robot.service import RobotService
    from embodied_agent.runtime_config import RuntimeConfigItem
    from embodied_agent.speech.client.client import SpeechClient
from embodied_agent.vision.service import VisionService


class _CalibrationStation(NamedTuple):
    """校正/补偿会话消费的轻量站位记录（旧 v1 ``MappingStation`` 子集）。"""

    waypoint: str
    calibration_owner: str


class _SitesStationProvider:
    """ObservationSiteStore → 校正/补偿会话的站位提供者适配（v1 站位链退役）。

    v1 ``observation_stations`` 整体退役后，放置校正/补偿会话的 ``stations``
    注入系改由本适配消费 v2 观察点配置（gui.sites）：``stations(area)`` 按区角色
    （source→block_area、target→tray_area，映射单点 = ``AREA_CANDIDATE_ROLES``）
    返回轻量站位记录，``calibration_owner``
    = 该区主 site（site_id == f"{area}_main"）的 waypoint 名（子点经观察位 XY
    补偿复用主位标定层，与旧 v1 owner 语义一致），主位自身 owner = 自己 waypoint。
    会话侧鸭子型只消费 ``stations(area)``/``.waypoint``/``.calibration_owner``，
    一行不改。
    """

    def __init__(self, sites: ObservationSiteStore) -> None:
        self._sites = sites

    def stations(self, area: str) -> list[_CalibrationStation]:
        role = AREA_CANDIDATE_ROLES[area]
        # 主 site 取全量表（schema 保证存在且不可删），不受 enabled 过滤影响：
        # 即使主位被临时禁用，子点的标定属主仍然解析到它
        all_sites = self._sites.sites()
        main = next(site for site in all_sites if site.site_id == f"{area}_main")
        return [
            _CalibrationStation(waypoint=site.waypoint, calibration_owner=main.waypoint)
            for site in self._sites.sites_for(role)
        ]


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


async def _close_resources(
    logger,
    *,
    close_health_monitor: Callable[[], Awaitable[object]],
    close_announcer: Callable[[], Awaitable[object]],
    shutdown_items: tuple[tuple[str, Callable[[], Awaitable[object]]], ...],
) -> None:
    """关停收尾（issue #322/#1020）：先停看门狗与外设 I/O，再核对关闭结果。

    顺序：健康监控先关（避免设备关闭过程中又发起新探活）→ 停播报消费协程（避免
    在途播报撞上断连）→ 并发关闭设备。`shutdown_items` 为 (label, closer) 单一
    来源：label 序列与 asyncio.gather 实参均由它派生，zip(strict=True) 哨兵保证
    两端恒对齐；eai_box 走被动心跳、无设备可关，不入清单。单项关闭失败仅记
    warning、不抛出，关停收尾不被单项拖崩。
    """
    labels = ("健康监控", *(label for label, _ in shutdown_items))
    monitor_result = await asyncio.gather(close_health_monitor(), return_exceptions=True)
    await close_announcer()
    device_results = await asyncio.gather(
        *(closer() for _, closer in shutdown_items),
        return_exceptions=True,
    )
    results = (*monitor_result, *device_results)
    for label, result in zip(labels, results, strict=True):
        if isinstance(result, BaseException):
            logger.log("agent", "shutdown_error", f"关闭{label}资源失败: {result}", level="warning")


def register_camera_model_subscribers(
    store,
    *,
    vision,
    placement_correction,
    placement_compensation,
) -> None:
    """全局相机模型 store「写入即通知」的生产订阅注册（issue #401/#590）：组合根唯一注册点。

    - vision 热更新：REMOVE → remove_camera_model、其余 → reload_camera_model
      （VM 后端为空实现）
    - placement_correction 刷新（生效样本重派生）
    - placement_compensation 刷新（refresh_state 重解析指纹链 + 经验重读——漏刷修复：
      此前标定变更不刷新补偿，重标后补偿经验静默失效，ADR 0013 失效链补齐）

    测试夹具复用本函数即锁定生产接线本身，而非复刻一份。
    """
    from embodied_agent.camera.store import ChangeKind

    def _reload_vision_on_model_change(change) -> None:
        if change.kind is ChangeKind.REMOVE:
            vision.remove_camera_model()
        else:
            vision.reload_camera_model()

    store.add_subscriber(_reload_vision_on_model_change)
    store.add_subscriber(lambda _change: placement_correction.refresh_current_correction())
    store.add_subscriber(lambda _change: placement_compensation.refresh_state())


async def _open_browser_when_ready(host: str, port: int, max_wait_s: float = 10.0) -> None:
    """服务就绪后自动打开系统默认浏览器。

    `host` 为 ``0.0.0.0`` 时，浏览器使用 ``127.0.0.1`` 访问；
    探测端口就绪最多等待 ``max_wait_s`` 秒，超时静默放弃。
    """
    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    url = f"http://{probe_host}:{port}"

    loop = asyncio.get_running_loop()
    deadline = loop.time() + max_wait_s
    while loop.time() < deadline:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(probe_host, port), timeout=0.2)
            writer.close()
            break
        except OSError:
            await asyncio.sleep(0.2)
    else:
        return

    # webbrowser.open 同步派生子进程（Windows 走 ShellExecuteW），须下放工作线程
    await asyncio.to_thread(webbrowser.open, url)
    click.echo(f"已自动打开浏览器：{url}")


def _build_config_appliers(
    *,
    ai: AIClient,
    speech_client: SpeechClient,
    vision_service: VisionService,
    robot_service: RobotService,
) -> dict[str, ConfigApplier]:
    """装配配置事务的热应用表（issue #398 接线锁定提为模块级）。

    键集合即热应用目标全集；tests/embodied_agent/agent/test_config_committer.py 锁定其与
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


def runtime_config_items() -> tuple[RuntimeConfigItem, ...]:
    """现场配置项描述符装配（组合根唯一注册点，#813）。

    每个 owner 模块导出自己的配置项描述符（规范 §4 注册表），本函数装配条目表；
    ``prepare_runtime_config`` 只认契约不认领域。测试夹具复用本函数即锁定生产接线
    （register_camera_model_subscribers 同款先例），而非复刻一份。
    """
    from embodied_agent.agent.height.profile import MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM
    from embodied_agent.agent.observation import OBSERVATION_SITES_CONFIG_ITEM
    from embodied_agent.agent.tray_profile import TRAY_PROFILE_CONFIG_ITEM
    from embodied_agent.calibration.placement.correction import PLACEMENT_CORRECTION_CONFIG_ITEM
    from embodied_agent.camera.store import CAMERA_MODEL_CONFIG_ITEM
    from embodied_agent.motion.configuration import MOTION_ASSIGNMENTS_CONFIG_ITEM
    from embodied_agent.robot.waypoint import WAYPOINTS_CONFIG_ITEM
    from embodied_agent.vision.opencv.color_profile import COLORS_CONFIG_ITEM

    # observation_sites（v2）为观察点配置唯一注册（v1 observation_stations 已随
    # #1333 W3b-B3 退役删除，见 sites.py v1→v2 迁移保留项）；tray_profile 缺失
    # 合法（未建档 = NOT_READY，不补默认）
    return (
        WAYPOINTS_CONFIG_ITEM,
        OBSERVATION_SITES_CONFIG_ITEM,
        MOTION_ASSIGNMENTS_CONFIG_ITEM,
        COLORS_CONFIG_ITEM,
        CAMERA_MODEL_CONFIG_ITEM,
        PLACEMENT_CORRECTION_CONFIG_ITEM,
        MANUAL_BLOCK_HEIGHTS_CONFIG_ITEM,
        TRAY_PROFILE_CONFIG_ITEM,
    )


@click.group()
def cli() -> None:
    """Embodied Intelligence Agent CLI."""


@cli.group()
def speech() -> None:
    """Speech subsystem commands."""


@speech.command(name="pc")
def run_pc() -> None:
    """Run the PC speech service."""
    from embodied_agent.speech.pc.pc_service import run_pc_service

    run_pc_service()


@speech.command(name="eai-bridge")
def run_bridge() -> None:
    """Run the EAI_BOX audio bridge."""
    from embodied_agent.speech.eai_bridge import run_eai_bridge

    run_eai_bridge()


# ─── debug：模块级调试工具（冒烟服务，离线联调，issue #21） ───


_CAPTURE_SCENE_MAP = {
    "taskcard1": SCENE_OBS,
    "taskcard2": TASK_CARD_OBS,
}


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
def debug_vm(
    host: str,
    port: int,
    capture_image: str | None,
    capture_fail: bool,
) -> None:
    """启动 VisionMaster 冒烟服务端（采图链路：CAPTURE + PING，替代真实 VM 离线联调）。"""
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.ops import host_info

    config = AppConfig()
    smoke = _load_tool_module("vm_smoke_server")
    argv = [
        "--host",
        host,
        "--port",
        str(port),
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

    switch_ip = host_info.get_switch_ip()
    click.echo("接入提示：到 Web 配置页把 VISION_HOST 改为本机 IP 并保存（热更新免重启）：")
    click.echo(f"  本机有线 IP: {switch_ip or '未检测到，请手动确认'}:{port}")
    if capture_image:
        click.echo(f"初始场景：{_CAPTURE_SCENE_MAP[capture_image]}（CAPTURE 从该场景图像池循环取图）")
    raise SystemExit(smoke.main(argv))


@cli.command()
def serve() -> None:
    """启动 Agent 主控 + Web GUI（串联所有模块）。"""
    from pathlib import Path

    import socketio
    import uvicorn
    from fastapi import FastAPI

    from embodied_agent.agent.context import AgentContext
    from embodied_agent.agent.evidence import EvidenceStore
    from embodied_agent.agent.orchestrator import AgentOrchestrator
    from embodied_agent.ai.client import AIClient
    from embodied_agent.config import AppConfig
    from embodied_agent.gui.api.eai import ssh as _eai_ssh
    from embodied_agent.gui.api.speech import box_health as _speech_box_health
    from embodied_agent.gui.routes import create_router
    from embodied_agent.gui.server import GuiServer
    from embodied_agent.motion.configuration import MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.client import RobotClient
    from embodied_agent.robot.service import RobotService
    from embodied_agent.runtime_config import prepare_runtime_config
    from embodied_agent.speech.client.announcer import Announcer
    from embodied_agent.speech.client.client import SpeechClient
    from embodied_agent.vision.capture import create_frame_source
    from embodied_agent.vision.multiview import MultiViewHeightMeasurement
    from embodied_agent.vision.service import VisionService
    from embodied_agent.vision.vm.client import VmClient
    from embodied_agent.vision.vm.protocol import create_protocol

    config = AppConfig()
    runtime_paths = prepare_runtime_config(items=runtime_config_items())
    config.waypoint_file = str(runtime_paths.waypoints)
    config.observation_sites_file = str(runtime_paths.observation_sites)
    gui = GuiServer(config)

    # 组合根注入进程默认日志 sink：未显式注入 logger 的模块也经 AgentLogger 记录
    from embodied_agent.logging_utils import set_default_sink

    set_default_sink(gui.logger)

    # 底层客户端（asyncio 原生）。VM 客户端只在 VM 采图时创建（检测后端唯一
    # = OpenCV，VM 颜色检测已随 issue #1333 退役）
    vm_client = None
    if config.vision_capture_backend == "vm":
        vm_client = VmClient(
            host=config.vision_host,
            port=config.vision_port,
            timeout=config.vision_timeout,
            image_dir=config.image_dir,
            protocol=create_protocol(config.vm_protocol),
            capture_cmd=config.vision_capture_cmd,
            logger=gui.logger,
        )

    try:
        frame_source = create_frame_source(config, vm_client=vm_client)
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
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

    # 全局相机模型 store：进程内唯一生产实例（issue #401 实例归一，#590）。vision
    # 后端启动快照、放置校正/补偿服务与 GUI 路由全部共享此实例；「写入即通知」的
    # 订阅注册见下文组合根。
    from embodied_agent.camera.store import CameraModelStore

    camera_model_store = CameraModelStore()

    # 检测后端唯一 = OpenCVDetectBackend（组合根唯一构造点；VM 检测已随 #1333 退役）
    from embodied_agent.vision.opencv.backend import OpenCVDetectBackend

    # 加载全局相机模型快照（缺失 = 未标定，检测时显式报错）；
    # 标定完成后的热更新走 VisionService.reload_camera_model，免重启。
    # distortion_apply（issue #670 期 1）：运行时畸变开关，仅 .env 重启生效
    # （构造期捕获，不进 GUI 白名单）
    backend = OpenCVDetectBackend.load_all(
        camera_model_store,
        image_dir=config.image_dir,
        frame_source=frame_source,
        detection=detection,
        distortion_apply=config.camera_distortion_apply,
    )
    if backend.has_model:
        gui.logger.log("vision", "opencv_init", "OpenCV 后端已加载全局相机模型")

    vision_service = VisionService(
        vm_client,
        backend,
        logger=gui.logger,
        image_presentation=gui.task_images,
        frame_source=frame_source,
    )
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
    from embodied_agent.calibration.placement.correction import PlacementCorrectionStore
    from embodied_agent.calibration.placement.session import PlacementCorrectionService
    from embodied_agent.calibration.tool.math import ToolCalibrationStore
    from embodied_agent.calibration.verticality.math import VerticalityStore

    # 垂直度校正存储先于各服务创建：指纹并入两层指纹链（issue #268 失效链）
    verticality_store = VerticalityStore()
    # 杯尖偏心工具标定存储（issue #735）：失效链第三键 cup_eccentricity，
    # 同样先于各服务创建（放置校正/补偿/迁移的指纹解析都要消费它）
    tool_calibration_store = ToolCalibrationStore()

    placement_store = PlacementCorrectionStore()
    placement_correction = PlacementCorrectionService(
        robot=robot_service,
        vision=vision_service,
        # 逐实例多目高度测量（issue #1332）：教学轮块定位+高度唯一来源
        multiview=MultiViewHeightMeasurement(
            robot=robot_service,
            vision=vision_service,
            log=lambda action, message: gui.logger.log("placement", action, message) if gui.logger else None,
        ),
        stations=_SitesStationProvider(gui.sites),
        camera_model_store=camera_model_store,
        store=placement_store,
        config=config,
        motion=motion_manager,
        is_task_busy=lambda: gui.get_state() != "idle",
        motion_hub=gui.motion_hub,
        verticality_store=verticality_store,
        tool_calibration_store=tool_calibration_store,
        logger=gui.logger,
    )

    # 放置自动补偿校正：独立 yaw 与共享工具推压经验只读注入放置热路径（issue #265/#328）。
    from embodied_agent.calibration.compensation.session import PlacementCompensationService
    from embodied_agent.calibration.compensation.store import PlacementCompensationStore
    from embodied_agent.motion.optical_centering import CenteredMeasurement
    from embodied_agent.vision.multiview import MultiViewHeightMeasurement

    compensation_store = PlacementCompensationStore()
    compensation_multiview = MultiViewHeightMeasurement(
        robot=robot_service,
        vision=vision_service,
        log=lambda action, message: gui.logger.log("placement_compensation", action, message) if gui.logger else None,
    )
    placement_compensation = PlacementCompensationService(
        robot=robot_service,
        camera_model_store=camera_model_store,
        store=compensation_store,
        config=config,
        motion=motion_manager,
        is_task_busy=lambda: gui.get_state() != "idle",
        vision=vision_service,
        motion_hub=gui.motion_hub,
        mean_correction_reader=placement_correction.current_correction,
        verticality_store=verticality_store,
        tool_calibration_store=tool_calibration_store,
        logger=gui.logger,
        # 归中双拍（issue #673）：槽侧测量（找槽/复检）统一入口，开关热读
        measurement=CenteredMeasurement(
            robot=robot_service,
            vision=vision_service,
            config=config,
            log=lambda action, message: gui.logger.log("placement_compensation", action, message),
        ),
        # 逐实例多目高度测量（issue #1332）：块定位+高度唯一来源
        multiview=compensation_multiview,
        stations=_SitesStationProvider(gui.sites),
    )

    # 写入即通知（issue #401/#590）：全局相机模型变更的订阅注册全部在组合根，
    # 实现集中在模块级 register_camera_model_subscribers（测试夹具复用同函数锁定接线）
    register_camera_model_subscribers(
        camera_model_store,
        vision=vision_service,
        placement_correction=placement_correction,
        placement_compensation=placement_compensation,
    )

    # ΔT_mean 折算迁移（issue #331 切片 1，ADR 0013）：启动时一次性把存量人工六自由度
    # 折算进垂直度/共享 yaw/工具推压/高度偏移四个 owner。必须在垂直度服务构建之前
    # （其构造函数缓存 ΔR），迁移后刷新两个校正服务的快照。
    from embodied_agent.calibration.placement.migration import run_placement_migration

    migration_audit = run_placement_migration(
        placement_store=placement_store,
        verticality_store=verticality_store,
        compensation_store=compensation_store,
        camera_model_store=camera_model_store,
        tool_calibration_store=tool_calibration_store,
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
    from embodied_agent.calibration.verticality.session import VerticalityCalibrationService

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
        motion_hub=gui.motion_hub,
        on_change=_on_verticality_change,
        logger=gui.logger,
    )

    # 杯尖偏心工具标定（issue #735，从相机标定序列拆出的独立工具标定会话）：
    # 确认/置零/删除后触发失效链——放置校正样本与补偿经验按指纹第三键作废；
    # w 的内存快照同闭包刷新（校正栈提供者是事件循环内同步调用，不能现读盘）
    from embodied_agent.calibration.tool.session import ToolCalibrationService

    _cup_eccentricity_holder: dict[str, tuple[float, float] | None] = {"value": tool_calibration_store.load()}

    def _on_tool_change() -> None:
        _cup_eccentricity_holder["value"] = tool_calibration_store.load()
        placement_correction.refresh_current_correction()
        placement_compensation.refresh_state()

    tool_calibration = ToolCalibrationService(
        robot=robot_service,
        waypoints=gui.waypoints,
        store=tool_calibration_store,
        config=config,
        motion=motion_manager,
        is_task_busy=lambda: gui.get_state() != "idle",
        verticality_correction_provider=verticality.current_correction,
        on_change=_on_tool_change,
        logger=gui.logger,
    )

    # 三类服务均构建完成后一次性绑定完整校正栈，避免 RobotService 暴露部分注入中间态。
    from embodied_agent.robot.placement.composition import PlacementCorrectionStack
    from robot_protocol.compensation_math import RigidCorrection

    def _placement_correction_stack(tray_key: str | None) -> PlacementCorrectionStack:
        snapshot = placement_compensation.correction_snapshot(tray_key)
        return PlacementCorrectionStack(
            verticality_correction=verticality.current_correction() or RigidCorrection(),
            place_height_offset_m=placement_correction.place_height_offset(),
            learned_yaw_deg=snapshot.learned_yaw_deg,
            board_yaw_deg=snapshot.board_yaw_deg,
            tool_push_correction=snapshot.tool_push_correction,
            grip_eccentricity_xy=_cup_eccentricity_holder["value"] or (0.0, 0.0),
        )

    robot_service.set_placement_correction_stack_provider(_placement_correction_stack)

    # 高度域组合根收敛（#1364 唯一组合点）：唯一 ManualHeightProfileStore /
    # BlockHeightService / BlockHeightCatalogBuilder + 共享观察域 explorer，正式任务二
    # （registry 工厂）、GUI API、Orchestrator 三处共享同一实例，禁止各自读盘缓存。
    # 观察域 explorer 本局一 session 隐式重置（新 session_id 即清空会话状态），
    # 单实例跨局安全；motion flow 生命周期绑定单局任务，builder 运动端口经
    # multiview_motion_factory 适配（与 registry 旧工厂同口径，area="source"）
    from embodied_agent.agent.context import CancellationGuard
    from embodied_agent.agent.height.builder import BlockHeightCatalogBuilder
    from embodied_agent.agent.height.profile import (
        CONFIG_RELATIVE_PATH,
        ManualHeightProfileStore,
    )
    from embodied_agent.agent.height.service import BlockHeightService
    from embodied_agent.agent.observation.explorer import ObservationExplorer
    from embodied_agent.agent.tray_profile import TrayProfileStore
    from embodied_agent.agent.tray_profile.store import CONFIG_RELATIVE_DIR
    from embodied_agent.vision.multiview import TaskMotionMultiviewAdapter

    cancel = CancellationGuard()
    height_multiview = MultiViewHeightMeasurement(
        robot=robot_service,
        vision=vision_service,
        log=lambda action, message: gui.logger.log("agent", action, message) if gui.logger else None,
    )
    # 静态托盘构型档案唯一 store（#1339 W1 / issue #1376）：组合根注入 ctx 与
    # explorer（bootstrap_tray 消费），禁止任务侧自建读盘实例；目录名 = 配置项
    # key 同源单点 CONFIG_RELATIVE_DIR（高度 store 接线同款）
    tray_profile_store = TrayProfileStore(runtime_paths.root / CONFIG_RELATIVE_DIR)
    # GUI 受控建档会话（issue #1401，sub #1383）：builder+store 组合根唯一实例，
    # 路由层不自建；仅调试阶段（任务运行中拒绝），commit 产生新 revision 不覆盖旧档案
    from embodied_agent.agent.tray_profile.build_session import TrayProfileBuildService
    from embodied_agent.agent.tray_profile.builder import TrayProfileBuilder

    tray_profile_builder = TrayProfileBuilder(
        tray_profile_store, log=lambda module, action, data: gui.logger.log(module, action, data)
    )
    tray_profile = TrayProfileBuildService(
        builder=tray_profile_builder,
        store=tray_profile_store,
        robot=robot_service,
        vision=vision_service,
        motion=motion_manager,
        waypoints=gui.waypoints,
        is_task_busy=lambda: gui.get_state() != "idle",
        log=lambda module, action, data: gui.logger.log(module, action, data),
    )
    height_explorer = ObservationExplorer(
        robot=robot_service,
        vision=vision_service,
        workspace=workspace,
        sites=gui.sites,
        log=gui.logger.log,
        cancel=cancel,
        tray_profile_store=tray_profile_store,
    )
    height_store = ManualHeightProfileStore(runtime_paths.root / CONFIG_RELATIVE_PATH)
    heights = BlockHeightService(height_store, log=gui.logger.log)
    height_builder = BlockHeightCatalogBuilder(
        explorer=height_explorer,
        multiview=height_multiview,
        heights=heights,
        vision=vision_service,
        sites=gui.sites,
        cancel=cancel,
        log=gui.logger.log,
        multiview_motion_factory=lambda motion: TaskMotionMultiviewAdapter(motion, robot_service, area="source"),
    )

    # 上下文 + 主控（issue #429：板位姿跟随/反应式视觉搜索不再后注入 ctx，
    # 由 registry 任务工厂经 ctx 核心服务显式装配后传入 Runner）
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
        sites=gui.sites,
        multiview=height_multiview,
        gui=gui,
        logger=gui.logger,
        cancel=cancel,
        heights=heights,
        height_builder=height_builder,
        explorer=height_explorer,
        tray_profiles=tray_profile_store,
    )
    orchestrator = AgentOrchestrator(ctx, height_service=heights)

    async def _cancel_external_operation() -> None:
        if placement_compensation.is_active():
            await placement_compensation.cancel()
        elif verticality.is_active():
            await verticality.cancel()
        elif tool_calibration.is_active():
            await tool_calibration.cancel()
        else:
            await placement_correction.cancel()

    orchestrator.set_external_operation_guard(
        is_busy=lambda: (
            placement_correction.is_active()
            or placement_compensation.is_active()
            or verticality.is_active()
            or tool_calibration.is_active()
        ),
        cancel=_cancel_external_operation,
    )
    gui.set_orchestrator(orchestrator)
    gui.set_placement_correction(placement_correction)
    # agent 模块僵持自动释放判据（issue #667 期 4c）：任务级持有期间编排器状态
    # 非 idle（任务收尾先回 IDLE 再经 done_callback 释放，短暂 probe=False 窗口
    # 由 hub 宽限覆盖，不会误放）
    gui.motion_hub.register_liveness("agent", lambda: gui.get_state() != "idle")

    # 构建 FastAPI + Socket.IO ASGI 应用
    app = FastAPI(title="Embodied Agent GUI")
    app.include_router(
        create_router(
            gui,
            config,
            camera_model_store=camera_model_store,
            robot=robot_service,
            motion=motion_manager,
            image_dir=config.image_dir,
            detection=detection,
            placement_correction=placement_correction,
            placement_compensation=placement_compensation,
            verticality=verticality,
            tool_calibration=tool_calibration,
            # 人工高度档案 store：与 BlockHeightService 共享同一组合根实例
            # （#1364 组合根收敛，GUI API 不各自读盘缓存）
            height_store=height_store,
            # 静态托盘构型档案受控建档服务（#1401）：builder+store 组合根唯一实例
            tray_profile=tray_profile,
            # I/O callable 组合根装配（issue #789）：盒子 /health 探测与远端 SSH
            # 执行显式注入生产默认实现，测试经 create_router 覆写隔离网络
            box_health=_speech_box_health,
            ssh=_eai_ssh,
        )
    )
    from embodied_agent.debug.router import create_debug_router

    # Debug 页路由（/api/debug/*，issue #21/#67）：窄参数组合根注入（issue #679，
    # debug 不再 import gui/穿透 `gui._orchestrator` 私有成员）——orchestrator
    # 已由上方构建并注入 gui，此处闭包直引其 ctx（服务对象同一实例）
    app.include_router(
        create_debug_router(
            config,
            motion_hub=gui.motion_hub,
            waypoints=gui.waypoints,
            commit_config=gui.commit_config,
            context_provider=(lambda: orchestrator.ctx),
        )
    )

    # 静态前端（构建后的 dist/）；产物固定文件名，缓存破坏靠 no-cache 头
    frontend_dist = Path(__file__).parent / "gui" / "frontend" / "dist"
    if frontend_dist.exists():
        from embodied_agent.gui.static_files import NoCacheStaticFiles

        app.mount("/", NoCacheStaticFiles(directory=str(frontend_dist), html=True), name="frontend")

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

        # 视觉按当前采图后端探活：VM 做协议往返，MVS 确认 SDK 相机连接。
        if await vision_service.probe():
            gui.logger.log("vision", "connect", f"视觉采图后端已连接：{config.vision_capture_backend}")
        else:
            gui.logger.log("vision", "connect_fail", f"视觉采图后端未连接：{config.vision_capture_backend}")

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
        from embodied_agent.gui.logs.ingest import LogIngestServer
        from embodied_agent.gui.logs.tail import FileLogTail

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
            # 可关设备收尾清单（label, closer）单一来源：新增/删除只改这一组条目；
            # eai_box 走被动心跳、无设备可关，不入清单（issue #1020）。
            await _close_resources(
                gui.logger,
                close_health_monitor=gui.close_health_monitor,
                close_announcer=announcer.close,
                shutdown_items=(
                    (SERVICE_LABELS["robot"], robot_service.close),
                    (SERVICE_LABELS["vision"], vision_service.close),
                    (SERVICE_LABELS["speech"], speech_client.disconnect),
                    (SERVICE_LABELS["ai"], ai.close),
                ),
            )

        try:
            await _serve_with_exit_cleanup(server, _close_runtime)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run(main())


if __name__ == "__main__":
    cli()
