"""仿真三件套一键启动编排（issue #408）。

`run_sim` 构造同一个 SimWorld 实例（`default_world(seed)`），共享注入到三件套，
在同一事件循环里拉起：

1. 仿真机械臂 TCP 服务端（issue #405，全真 AUBO 协议，真时长 + 真物理）
2. 仿真视觉 TCP 服务端（issue #406，VmClient 兼容，CAPTURE 出真渲染图）
3. uvicorn Web 面板（issue #407，REST 快照/裁判操作 + 腕部相机图）

端口默认值与真机一致（robot 8888 / vision 8000，单点定义见 simulator.config.settings），
对接真机代码只需把 `.env` 的 ROBOT_HOST / VISION_HOST 改成 127.0.0.1；面板默认端口
8090（`web/app.py` PANEL_DEFAULT_PORT）。

退出语义：Ctrl+C（uvicorn 信号处理置 `should_exit`）、面板自身退出或任务取消
都走同一条 finally 清理链——先停面板（不再接受写世界状态的 HTTP 请求），再关
两个 TCP 服务端（断开全部客户端连接），清理顺序反于启动顺序。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import uvicorn

from simulator.config.mount import (
    ToolheadMount,
    load_camera_distortion,
    load_lighting_preset,
    load_materials,
)
from simulator.config.settings import IMAGE_DIR_DEFAULT, ROBOT_PORT_DEFAULT, VISION_PORT_DEFAULT
from simulator.motion.motion_executor import MotionExecutor
from simulator.net.robot_server import SimRobotTcpServer
from simulator.net.vision_server import create_vision_server
from simulator.render.camera import VirtualCamera
from simulator.render.renderer import SceneRenderer
from simulator.render.webgl.renderer import WebGLRenderer
from simulator.store.layout_store import LAYOUT_DIR_DEFAULT, LayoutStore
from simulator.web.app import PANEL_DEFAULT_HOST, PANEL_DEFAULT_PORT, create_panel_app
from simulator.world.errors import SimulatorError
from simulator.world.layout import default_world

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

# DO_00 联动的两档映射（issue #763）：LIGHT_ON → default、LIGHT_OFF → lights_off。
# dim 档无协议对应物，协议联动只在两档间切换，不碰 dim。
_LIGHT_ON_PRESET = "default"
_LIGHT_OFF_PRESET = "lights_off"


def align_lighting_with_light_on(preset: str, light_on: bool) -> str:
    """启动时把 yaml 光影初值与协议灯态一次性对齐（issue #763 裁决：协议为源）。

    - light_on=False → 强制 "lights_off"（忽略 yaml `lighting` 节）；
    - light_on=True 且 yaml 初值为 "lights_off"（与灯开矛盾）→ 强制 "default"；
    - 其余尊重 yaml 初值（default/dim 均保留——dim 是「开机前现场遮光」假设的
      唯一持久化入口）。

    此后运行期：LIGHT_ON → default、LIGHT_OFF → lights_off（经 robot_server 的
    on_light_change 回调联动）；面板/API 手动切档不回写 light_on（反向不打通）。
    """
    if not light_on:
        return _LIGHT_OFF_PRESET
    if preset == _LIGHT_OFF_PRESET:
        return _LIGHT_ON_PRESET
    return preset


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
    layout_root: str | Path = LAYOUT_DIR_DEFAULT,
    capture_renderer: SceneRenderer | None = None,
    panel_renderer: SceneRenderer | None = None,
    on_started: Callable[[SimEndpoints], None] | None = None,
) -> None:
    """拉起仿真三件套并运行到退出（Ctrl+C / 面板退出 / 任务取消）。

    全部件就绪（面板进入服务态）后回调 `on_started`（同步函数，常用于打印实际
    端口或打通测试等待点）；port=0 由系统分配端口，实际端口经 SimEndpoints 透出。
    mount 为工具头安装参数（ADR 0018），默认取内置值。

    layout_root 为布局存档根目录（issue #507）：启动时自动恢复 last 指针指向的布局
    （指针缺失/存档损坏 → 警告日志 + 回默认布局；成功才刷新指针）。缺省取仓库
    `data/sim_layouts/`，测试可注入 tmp 目录。

    capture_renderer / panel_renderer 为渲染器注入缝（对外签名只增不改）：缺省
    构造 WebGLRenderer（生产路径，需 playwright + 系统 Edge）；测试注入替身
    （如 render_testkit.FakeJpegRenderer）后布局恢复等纯逻辑测试在无浏览器环境
    也能跑（CAPTURE/frame.jpeg 出替身图，真实 WebGL 出图语义由
    tests/simulator/render/webgl/ 锁定）。

    DO_00 光影联动（issue #763）：启动时按 world.toolhead.light_on 对 yaml 光影
    初值做一次性对齐（灯关 → lights_off、矛盾态 → default、dim 保留）；运行期
    LIGHT_ON/LIGHT_OFF 协议命令经回调对两个渲染器同步切 default/lights_off，
    面板/API 手动切档不回写 light_on（反向不打通）。
    """
    world = default_world(seed=seed, mount=mount)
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
    # 渲染器缺省实现 = WebGLRenderer（WebGL 渲染统一，issue #752）：经 headless
    # Edge 向面板托管的出图页（capture.html）要图；投影数学单一来源在 render/camera.py。
    # headless 出图页 URL 依赖面板端口 → page_url 懒求值回调（面板服务起来后
    # endpoints 才有真值，首次 render 时浏览器才 start()，见 WebGLRenderer docstring）。
    # 相机带 simulator.yaml 镜头畸变系数（issue #504，默认全 0 无畸变；非零畸变
    # WebGL 首版不支持，WebGLRenderer 构造抛 SimulatorError，不静默降级）
    endpoints: SimEndpoints | None = None

    def panel_url() -> str:
        if endpoints is None:
            raise SimulatorError("面板服务未就绪，WebGL 出图页无法访问")
        # 出图页由面板静态托管：page_url 须返回 capture.html 完整 URL（goto 面板根
        # 会加载面板页 index.html、不置 window.__ready，导致浏览器启动超时）
        return f"http://{endpoints.probe_host}:{endpoints.panel_port}/capture.html"

    # 渲染器注入缝（评审修复）：缺省构造 WebGLRenderer（生产路径，见 docstring），
    # 测试注入替身后纯逻辑测试（布局恢复/三件套起停清理）不再被浏览器环境门控。
    # 光影模式预设（#752 PR-2）：两个渲染器（CAPTURE 全分辨率 + 面板预览）共用
    # 同一启动初值 = simulator.yaml `lighting` 节（load_lighting_preset，缺省
    # "default"）；运行期经面板 API /api/render/lighting 对两个渲染器同步切换
    # （preset 表唯一数据源在 JS 侧 lights.js）。
    # 表面材质（#752 PR-3）：同模式——启动初值 = simulator.yaml `materials` 节
    # （load_materials，缺省 table=painted_steel/tray_board=tray_default）；运行期经
    # 面板 API /api/materials/activate 同步切换（档案唯一数据源 simulator_materials/）。
    # DO_00 启动一次性对齐（issue #763 裁决「协议为源」）：构造渲染器前按
    # world.toolhead.light_on 校正 yaml 初值——灯关 → 强制 lights_off；灯开且
    # yaml 给 lights_off（矛盾态）→ 强制 default；其余尊重 yaml（dim 保留）。
    lighting_preset = align_lighting_with_light_on(load_lighting_preset(), world.toolhead.light_on)
    materials_preset = load_materials()
    if capture_renderer is None:
        capture_renderer = WebGLRenderer(
            camera=VirtualCamera(distortion=load_camera_distortion()),
            page_url=panel_url,
            lighting=lighting_preset,
            materials=materials_preset,
        )
    if panel_renderer is None:
        # 面板预览专用低分辨率渲染器（issue #642）：与 CAPTURE 渲染器同 HFOV/同畸变、
        # 仅分辨率不同（像素量 1/16）——frame.jpeg 不再以全分辨率渲染拖死面板事件循环
        panel_renderer = WebGLRenderer(
            camera=VirtualCamera(
                distortion=load_camera_distortion(),
                width=PANEL_PREVIEW_WIDTH,
                height=PANEL_PREVIEW_HEIGHT,
            ),
            page_url=panel_url,
            lighting=lighting_preset,
            materials=dict(materials_preset),
        )
    # 运动执行器显式构造并注入 net/robot_server（issue #481：#457 面板机械臂按钮复用
    # 同一实例，保证 TCP 与面板共享同一运动语义/串行锁/STOP）；create_robot_server
    # 仍保留内部自建执行器的兼容路径（既有测试零改动）
    executor = MotionExecutor(world, time_scale)

    # DO_00 联动（issue #763「协议为源、渲染为果」）：LIGHT_ON/LIGHT_OFF 经
    # robot_server 回调对 CAPTURE + 面板预览两个渲染器同步切光影预设。闭包引用
    # 最终生效的两个渲染器实例（注入或缺省构造均可联动）；注入替身未覆盖
    # set_lighting 时走 SceneRenderer 基类空操作。反向不打通：面板/API 切档
    # 不回写 light_on（dim 档无协议对应物）。
    def on_light_change(light_on: bool) -> None:
        preset = _LIGHT_ON_PRESET if light_on else _LIGHT_OFF_PRESET
        capture_renderer.set_lighting(preset)
        panel_renderer.set_lighting(preset)

    robot_server = SimRobotTcpServer(
        world,
        host,
        robot_port,
        time_scale,
        motion_executor=executor,
        on_light_change=on_light_change,
    )
    vision_server = create_vision_server(world, capture_renderer, image_dir, host, vision_port, capture_fail)
    panel = uvicorn.Server(
        uvicorn.Config(
            # 同一执行器实例注入面板（issue #457）：机械臂按钮端点与 TCP 通道共用
            # 同一运动语义/串行锁/STOP；同一 LayoutStore 实例注入（issue #507）：
            # 面板布局端点与启动恢复读写同一个 root，自定义 layout_root 时布局互通；
            # 预览专用低分辨率渲染器（issue #642），CAPTURE 渲染器不进面板。
            # CAPTURE 渲染器额外注入面板（#752 PR-2）：/api/render/lighting 切换
            # 光影模式需对两个渲染器（CAPTURE + 面板预览）同步 set_lighting
            create_panel_app(
                world,
                panel_renderer,
                executor=executor,
                layout_store=layout_store,
                capture_renderer=capture_renderer,
            ),
            host=host,
            port=panel_port,
            log_level="warning",  # 压低防刷屏：面板轮询高频，access 日志无调试价值
        )
    )

    await robot_server.start()
    await vision_server.start()
    # 世界连续演进：常驻物理 tick 接管（04/05 票在此之上叠加抓放引擎化）
    world.ticker.start(_TICK_HZ)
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
        endpoints = SimEndpoints(
            host=host,
            robot_port=robot_server.port,
            vision_port=vision_server.port,
            panel_port=actual_panel_port,
        )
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
        # 清理顺序反于启动：先停面板（uvicorn 优雅关闭，等活动请求退出），
        # 再关两个 TCP 服务端（断全部客户端连接），然后关 WebGL 渲染器的
        # headless 浏览器（issue #752：停面板→关 TCP→关浏览器→停 tick），
        # 最后停常驻物理 tick。
        # 取消路径同样走到这里。serve_task 的异常已在上方 result() 处原样抛出过，
        # 清理阶段不再重复传播
        panel.should_exit = True
        await asyncio.gather(serve_task, return_exceptions=True)
        await robot_server.close()
        await vision_server.close()
        # 渲染器 close 含工作线程 join（阻塞清理）——包 to_thread 下放线程池，
        # 不在事件循环线程阻塞（评审修复：禁事件循环阻塞 I/O）
        await asyncio.to_thread(capture_renderer.close)
        await asyncio.to_thread(panel_renderer.close)
        world.ticker.stop()
        _log.info("仿真三件套已全部关闭")
