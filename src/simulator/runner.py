# SPDX-License-Identifier: Apache-2.0
"""仿真三件套一键启动编排（issue #408；#923/ADR 0025 渲染装配改造）。

`run_sim` 构造同一个 SimWorld 实例（`default_world(seed)`），共享注入到三件套，
在同一事件循环里拉起：

1. uvicorn Web 面板（issue #407，REST 快照/裁判操作 + 腕部相机图）
2. CAPTURE/预览两个渲染后端的 prepare（ADR 0025：对外就绪前完成初始化与预热）
3. 仿真机械臂 TCP 服务端（issue #405，全真 AUBO 协议，真时长 + 真物理）
4. 仿真视觉 TCP 服务端（issue #406，VmClient 兼容，CAPTURE 出真渲染图）

渲染装配（#923/#925/ADR 0025）：单一 `RenderState` 持有环境光档/材质/畸变唯一运行态，
CAPTURE（全分辨率）与面板预览（低分辨率）两个 `CaptureService`（深模块：快照原子
组装 → renderer 出图）共享同一状态与世界。面板预览恒 WebGL raster；CAPTURE 后端经
`select_capture_renderer`（render/selection.py）启动期选择：backend=webgl 严格用
`render.webgl.engine` 指定引擎、backend=optix 显式启用（`render.optix.profile` 选档）、
backend=auto 沿 OptiX → WebGL pathtrace → raster 分级降级（缺省即 auto，#961
最终 commit 起）。选择返回冻结 `RendererSelection`（真后端
身份 + OptiX 档位）——`OptixProfileService`（render/optix/profile_service.py，
#961）经 provider 回调晚读它，供面板「OptiX 渲染档」控制区运行时切档（backend
非 optix 时恒 unavailable）；注入替身路径无选择结果，面板档位控件同样 unavailable。
启动顺序（ADR 0025 决策 3，对外就绪前渲染必然已就绪）：面板静态服务先起（出图页由
面板托管）→ 面板预览 prepare → CAPTURE adapter 选择（probe + 构造 + prepare，失败
原样抛出不降级）→ vision/robot TCP → 物理 ticker → `on_started`。vision server 在
capture service 完成后创建（CAPTURE 出图服务是其构造依赖）。任一步失败进同一
finally，按已创建资源逆序清理（顺序反于启动）；不得用 try/fallback 选择后端。

DO_00 腕部光（#795 双光源模型）：LIGHT_ON/LIGHT_OFF 唯一写 world.toolhead.light_on
（robot_server 直接写字段）；渲染快照每帧从世界读灯态真值（#923：渲染器零状态，
无联动回调）。环境光档启动初值 = simulator.yaml `lighting.active`；面板/API 切换
只写 RenderState 运行态，不回写 yaml、不回写 light_on。

端口默认值与真机一致（robot 8888 / vision 8000，单点定义见 simulator.config.settings），
对接真机代码只需把 `.env` 的 ROBOT_HOST / VISION_HOST 改成 127.0.0.1；面板默认端口
8090（`web/app.py` PANEL_DEFAULT_PORT）。

退出语义：Ctrl+C（uvicorn 信号处理置 `should_exit`）、面板自身退出或任务取消
都走同一条 finally 清理链——按已创建资源逆序清理：停物理 ticker → 关 vision
TCP → 关 robot TCP → 关 CAPTURE capture service → 关面板预览 capture service
（close 含工作线程 join，包 `asyncio.to_thread` 下放线程池）→ 停面板（顺序反于
启动，#925 重排）。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import uvicorn

from simulator.config.mount import (
    MOUNT_CONFIG_PATH,
    ToolheadMount,
    load_lighting_config,
    load_render_config,
    migrate_legacy_knobs,
)
from simulator.config.settings import IMAGE_DIR_DEFAULT, ROBOT_PORT_DEFAULT, VISION_PORT_DEFAULT
from simulator.motion.motion_executor import MotionExecutor
from simulator.net.robot_server import SimRobotTcpServer
from simulator.net.vision_server import create_vision_server
from simulator.render.camera import VirtualCamera
from simulator.render.capture import CaptureService
from simulator.render.optix.profile_service import OptixProfileService
from simulator.render.renderer import SceneRenderer
from simulator.render.selection import RendererSelection, select_capture_renderer
from simulator.render.state import RenderState
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.store.layout_store import LAYOUT_DIR_DEFAULT, LayoutStore
from simulator.store.profile_store import DISTORTION_KEYS, PROFILE_DIR_DEFAULT, ProfileStore
from simulator.web.app import PANEL_DEFAULT_HOST, PANEL_DEFAULT_PORT, create_panel_app
from simulator.world.errors import SimulatorError
from simulator.world.layout import default_world, resolved_block_heights

_log = logging.getLogger("simulator")

# uvicorn should_exit 轮询间隔（与 cli.py _serve_with_exit_cleanup 同款节奏）
_POLL_INTERVAL_S = 0.05
# 常驻物理 tick 频率（Hz）：世界连续演进（ADR 0019）；固定 dt=0.002s 下 accumulator
# 对齐墙钟（见 physics/ticker.py），测试用 SimWorld.step() 同步驱动不受此影响
_TICK_HZ = 200.0
# 面板预览分辨率（px，3:2 与相机同构图；issue #642）：frame.jpeg 只是侧栏预览，
# 全分辨率软渲染一帧 ~430ms 会拖死面板事件循环——预览专用渲染器像素量 1/16
# （一帧 ~27ms），CAPTURE 仍走全分辨率权威渲染器
PANEL_PREVIEW_WIDTH = 768
PANEL_PREVIEW_HEIGHT = 512


@dataclass(frozen=True)
class SimEndpoints:
    """三件套实际监听地址（port=0 启动时为系统分配后的真值，供测试/调用方对接）。"""

    host: str
    robot_port: int
    vision_port: int
    panel_port: int

    @property
    def probe_host(self) -> str:
        """本机访问用地址：监听 0.0.0.0 时浏览器/客户端走 127.0.0.1。"""
        return "127.0.0.1" if self.host in ("0.0.0.0", "") else self.host

    @property
    def panel_url(self) -> str:
        return f"http://{self.probe_host}:{self.panel_port}"


async def run_sim(
    *,
    host: str = PANEL_DEFAULT_HOST,
    robot_port: int = ROBOT_PORT_DEFAULT,
    vision_port: int = VISION_PORT_DEFAULT,
    panel_port: int = PANEL_DEFAULT_PORT,
    seed: int | None = None,
    image_dir: str | Path = IMAGE_DIR_DEFAULT,
    time_scale: float = 1.0,
    capture_fail: bool = False,
    mount: ToolheadMount | None = None,
    nine_blocks: bool = False,
    layout_root: str | Path = LAYOUT_DIR_DEFAULT,
    profile_root: str | Path = PROFILE_DIR_DEFAULT,
    capture_renderer: SceneRenderer | None = None,
    panel_renderer: SceneRenderer | None = None,
    on_started: Callable[[SimEndpoints], None] | None = None,
) -> None:
    """拉起仿真三件套并运行到退出（Ctrl+C / 面板退出 / 任务取消）。

    全部件就绪（渲染预热完成 + TCP 服务监听 + 面板进入服务态）后回调 `on_started`
    （同步函数，常用于打印实际端口或打通测试等待点）；port=0 由系统分配端口，实际
    端口经 SimEndpoints 透出。mount 为工具头安装参数（ADR 0018），默认取内置值。
    nine_blocks 为总决赛九块模式（#1421）：true 时 default_world 以九块构造
    （六块 + 青/粉/棕 28mm 台面散块），默认 false 六块行为不变；启动恢复的 last
    存档块集须与九块/六块一致，不一致按「存档不可恢复 → 警告 + 回默认布局」兜底
    （apply_layout 写前块集校验，见 world.py）。

    layout_root 为布局存档根目录（issue #507）：启动时自动恢复 last 指针指向的布局
    （指针缺失/存档损坏 → 警告日志 + 回默认布局；成功才刷新指针）。缺省取仓库
    `data/sim_layouts/`，测试可注入 tmp 目录。

    profile_root 为渲染档案根目录（issue #1410）：启动时经 profile store 读激活
    档案，畸变/托盘框线线宽/材质启动初值取自该档案（active.txt 缺失自动补 default
    档案 + 警告、档案损坏抛错不静默回退）；默认档案值与 simulator.yaml 各节现行
    默认一致。缺省取仓库 `data/sim_profiles/`，测试可注入 tmp 目录。

    capture_renderer / panel_renderer 为渲染 adapter 注入缝（对外签名只增不改）：
    panel_renderer 缺省构造 WebGL raster 预览渲染器；capture_renderer 缺省经
    `select_capture_renderer`（render/selection.py，#925）按 `render` 节配置与
    真实能力探测选择（生产路径，需 playwright + 系统 Edge / OptiX wheel），
    测试注入替身（如 render_testkit.FakeJpegRenderer）= 调用方已选定 adapter
    （跳过选择，布局恢复等纯逻辑测试无浏览器环境也能跑；真实出图语义由
    tests/simulator/render/ 锁定）。adapter 一律包进 CaptureService——调用方
    （vision_server/panel frame）只碰快照出图深模块（#923）。
    """
    world = default_world(seed=seed, mount=mount, nine_blocks=nine_blocks)
    # 启动恢复 last 布局（issue #507）：世界构造后、服务拉起前应用——指针有效且存档
    # 完好 → 世界为存档布局；指针缺失/失效/存档损坏 → 警告 + 回默认布局（#507 定案
    # 语义，非兜底）。apply 内部成功才 write_last，损坏不污染指针。
    layout_store = LayoutStore(Path(layout_root))
    last = layout_store.read_last()
    if last is not None:
        try:
            layout_store.apply(world, last)
            _log.info("已恢复布局存档: %s", last)
        except SimulatorError as exc:
            _log.warning("布局存档恢复失败（%s），回默认布局", exc)

    # 渲染配置与共享渲染状态（#923/#925/ADR 0025）：RenderState 是环境光档/材质/畸变
    # 唯一运行态（CAPTURE 与面板预览两个出图链路共享）；render 节 backend 交给
    # select_capture_renderer 消费（webgl 严格 / optix 显式 / auto 分级降级）。
    # 畸变/托盘框线线宽/材质/相机视场角启动初值来自渲染档案（issue #1410：
    # store/profile_store 读激活档案——active.txt 缺失自动补 default 档案 + 警告、
    # 档案损坏抛错不静默回退，对齐 runtime_config 口径）；默认档案值与
    # simulator.yaml 各节现行默认一致故行为不变；simulator.yaml 遗留旧键
    # （camera.k1..k3 / tray_print 节）经上方 migrate_legacy_knobs 搬迁进档案
    # （issue #1412）。启动段与 layout_store 恢复/load_render_config 同风格：
    # 同步直接调用（首个 await 之前，不折腾事件循环）。
    # 任务卡像素契约服务（#960）单实例同时注入 RenderState（渲染解码）与
    # create_panel_app（上传校验）——两处共享同一缓存，不各建。
    render_config = load_render_config()
    lighting_config = load_lighting_config()
    from simulator.render.card_texture import CardTextureService
    from simulator.render.materials import load_material_catalog

    profile_store = ProfileStore(Path(profile_root))
    # 旧旋钮键搬迁（issue #1412）：simulator.yaml 仍含 camera.k1..k3 /
    # tray_print.ring_line_width 时，在 load_active 读初值**之前**把旧键值写入激活
    # 档案并从 yaml 删除旧键（迁移函数幂等：无旧键返回 [] 且零 I/O）；仅记日志
    migrated = migrate_legacy_knobs(path=MOUNT_CONFIG_PATH, store=profile_store)
    if migrated:
        _log.info("已把 simulator.yaml 旧旋钮键迁移到激活渲染档案: %s", "、".join(migrated))
    profile = profile_store.load_active()
    camera_distortion = profile.camera["distortion"]
    # 逐块高度（issue #1422/#1816）：profile 物块参数节（{color: {height}}）覆盖世界块
    # 默认等高高度（缺节/缺色 = 默认 30mm，经 resolved_block_heights 单源解析）
    # ——高度是设备参数、经 SimWorld.apply_block_heights（实体 + 引擎重建）进入
    # 世界；这里在布局恢复之后应用（两者都会沉降落定，顺序无关：布局先回位、
    # 高度重建再按新几何沉降）。
    world.apply_block_heights(resolved_block_heights(profile.blocks, (block.color for block in world.blocks)))
    card_textures = CardTextureService()
    render_state = RenderState(
        lighting=lighting_config.definition,
        materials=load_material_catalog(),
        active_lighting=lighting_config.active,
        active_materials=dict(profile.materials),
        distortion=tuple(camera_distortion[key] for key in DISTORTION_KEYS),
        tray_line_width=profile.tray_print["ring_line_width"],
        camera_fov_deg=profile.camera["horizontal_fov_deg"],
        exposure=profile.camera["exposure"],
        grain=profile.camera["grain"],
        card_textures=card_textures,
    )

    # headless 出图页 URL 依赖面板端口 → page_url 懒求值回调（面板服务起来后
    # endpoints 才有真值，prepare 时浏览器才 start，见 WebGLRenderer docstring）
    endpoints: SimEndpoints | None = None

    def panel_url() -> str:
        if endpoints is None:
            raise SimulatorError("面板服务未就绪，WebGL 出图页无法访问")
        # 出图页由面板静态托管：page_url 须返回 capture.html 完整 URL（goto 面板根
        # 会加载面板页 index.html、不置 window.__ready，导致浏览器启动超时）
        return f"http://{endpoints.probe_host}:{endpoints.panel_port}/capture.html"

    # CAPTURE 选择结果绑定槽（#961）：panel app 组合根构造在 CAPTURE 选择完成之前
    # （ADR 0025 决策 3 启动顺序），OptixProfileService 经 provider 回调晚读到
    # 真实 selection/capture——None = 启动未完成/注入替身路径，面板档位控件不可用
    capture_binding: list[tuple[RendererSelection, CaptureService] | None] = [None]
    profile_service = OptixProfileService(
        lambda: capture_binding[0][1] if capture_binding[0] else None,
        lambda: capture_binding[0][0] if capture_binding[0] else None,
    )

    # 渲染 adapter 注入缝（缺省生产路径，测试注入替身）。面板预览恒 WebGL raster
    # （issue #642 低分辨率交互轮询路径，不吃路径追踪/OptiX 耗时）；CAPTURE 缺省经
    # select_capture_renderer 启动期选择（#925），注入 capture_renderer = 调用方已
    # 选定 adapter（布局恢复等纯逻辑测试无浏览器环境可跑）
    if panel_renderer is None:
        panel_renderer = WebGLRenderer(page_url=panel_url, engine="raster")
    capture_camera = VirtualCamera()
    preview_service = CaptureService(
        world,
        render_state,
        VirtualCamera(width=PANEL_PREVIEW_WIDTH, height=PANEL_PREVIEW_HEIGHT),
        panel_renderer,
    )

    # 运动执行器显式构造并注入 net/robot_server（issue #481：#457 面板机械臂按钮复用
    # 同一实例，保证 TCP 与面板共享同一运动语义/串行锁/STOP）；create_robot_server
    # 仍保留内部自建执行器的兼容路径（既有测试零改动）
    executor = MotionExecutor(world, time_scale)
    robot_server = SimRobotTcpServer(world, host, robot_port, time_scale, motion_executor=executor)
    # vision server 在 capture service 完成后创建（CAPTURE 出图服务是其构造依赖，
    # #925 生命周期重排：避免面板先行持有未就绪引用）
    vision_server = None
    panel = uvicorn.Server(
        uvicorn.Config(
            # 同一执行器实例注入面板（issue #457）；同一 LayoutStore 实例注入（issue #507）；
            # 同一 RenderState 注入（#923：面板渲染路由与两个出图链路共享唯一运行态）；
            # 同一 CardTextureService 实例注入（#960：上传校验与渲染解码共享缓存，
            # 不能各建）；OptiX 档位服务（#961：provider 晚读 CAPTURE 选择结果，
            # backend 非 optix 时面板恒 unavailable）；预览专用低分辨率出图服务
            # （issue #642），CAPTURE 服务不进面板；一次一采图失败注入控制器
            # （issue #1403）经工厂晚绑定——panel app 构造早于 vision server 创建
            create_panel_app(
                world,
                preview_service,
                executor=executor,
                layout_store=layout_store,
                profile_store=profile_store,
                render_state=render_state,
                card_textures=card_textures,
                optix_profiles=profile_service,
                fail_next_capture=lambda: vision_server,
            ),
            host=host,
            port=panel_port,
            log_level="warning",  # 压低防刷屏：面板轮询高频，access 日志无调试价值
        )
    )
    # capture 出图服务：面板/预览 prepare 之后才装配（adapter 选择见下方）
    capture_service = None

    # 面板静态服务先起（headless 出图页由面板托管，探测与 prepare 都需要它可达）
    serve_task = asyncio.create_task(panel.serve())
    try:
        # 等面板进入服务态；serve 先完成 = 启动失败（端口被占等），原样抛出
        while not panel.started:
            if serve_task.done():
                serve_task.result()
                raise RuntimeError(f"仿真面板未进入服务态即退出（{host}:{panel_port}）")
            await asyncio.sleep(_POLL_INTERVAL_S)

        actual_panel_port = panel_port
        if panel_port == 0 and panel.servers:
            actual_panel_port = panel.servers[0].sockets[0].getsockname()[1]
        # prepare 阶段只需要面板地址（出图页 URL）；robot/vision 尚未监听，端口
        # 先取构造参数（port=0 时的系统分配真值在下方 start 后回填）
        endpoints = SimEndpoints(
            host=host,
            robot_port=robot_port,
            vision_port=vision_port,
            panel_port=actual_panel_port,
        )

        # 面板预览先预热（ADR 0025 决策 3）：出图页由面板托管，预览 raster 就绪后
        # 才做 CAPTURE 后端选择（探测的临时页面同样依赖面板服务）
        await asyncio.to_thread(preview_service.prepare)

        # CAPTURE 渲染后端启动期选择（#925/#961/ADR 0025）：初始快照喂 probe 判可用
        # 后的构造 + prepare（返回冻结选择结果——真后端身份与 OptiX 档位供面板
        # 档位服务晚读；严格模式 unavailable / 后端故障均原样抛出，不用 try/fallback
        # 选后端）。注入 capture_renderer = 调用方已选定，走 CaptureService.prepare
        # 同一预热语义（无选择结果，面板档位服务保持 unavailable）。
        capture_prepared = False
        if capture_renderer is None:
            initial_snapshot = render_state.snapshot(world, capture_camera)
            selection = await asyncio.to_thread(select_capture_renderer, render_config, panel_url, initial_snapshot)
            capture_renderer = selection.renderer
            capture_prepared = True
        capture_service = CaptureService(world, render_state, capture_camera, capture_renderer)
        if capture_prepared:
            capture_binding[0] = (
                selection,
                capture_service,
            )  # 选择走本函数时才有档位服务身份（#961：provider 晚读生效）
        else:
            await asyncio.to_thread(capture_service.prepare)  # 注入替身 = 调用方已选定，同一预热语义

        # CAPTURE 出图服务就绪后才创建 vision server（其 CAPTURE 命令依赖注入）
        vision_server = create_vision_server(capture_service, image_dir, host, vision_port, capture_fail)
        await robot_server.start()
        await vision_server.start()
        # port=0 时回填系统分配真值（on_started 前就绪，供测试/调用方对接）
        endpoints = SimEndpoints(
            host=host,
            robot_port=robot_server.port,
            vision_port=vision_server.port,
            panel_port=actual_panel_port,
        )
        # 世界连续演进：常驻物理 tick 接管（04/05 票在此之上叠加抓放引擎化）
        world.ticker.start(_TICK_HZ)
        _log.info(
            "仿真三件套就绪：机械臂 %s:%s，视觉 %s:%s，面板 %s",
            endpoints.probe_host,
            endpoints.robot_port,
            endpoints.probe_host,
            endpoints.vision_port,
            endpoints.panel_url,
        )
        if on_started is not None:
            on_started(endpoints)

        # 主等待：Ctrl+C 经 uvicorn 信号处理置 should_exit；面板异常退出原样抛出
        while not panel.should_exit:
            if serve_task.done():
                serve_task.result()
                raise RuntimeError("仿真面板服务异常退出")
            await asyncio.sleep(_POLL_INTERVAL_S)
    finally:
        # 按已创建资源逆序清理（顺序反于启动，#925 重排）：停物理 ticker → 关
        # vision TCP → 关 robot TCP → 关 CAPTURE capture service → 关面板预览
        # capture service → 停面板。capture service close 委托 renderer.close
        # （含工作线程 join，阻塞清理）——包 to_thread 下放线程池，不在事件循环
        # 线程阻塞（禁事件循环阻塞 I/O）。
        # 取消路径同样走到这里。serve_task 的异常已在上方 result() 处原样抛出过，
        # 清理阶段不再重复传播
        world.ticker.stop()
        if vision_server is not None:
            await vision_server.close()
        await robot_server.close()
        if capture_service is not None:
            await asyncio.to_thread(capture_service.close)
        await asyncio.to_thread(preview_service.close)
        panel.should_exit = True
        await asyncio.gather(serve_task, return_exceptions=True)
        _log.info("仿真三件套已全部关闭")
