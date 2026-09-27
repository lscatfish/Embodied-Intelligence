# SPDX-License-Identifier: Apache-2.0
"""仿真三件套一键启动测试（issue #408）。

runner 集成测试：三件套起在临时端口（port=0），用**真实 RobotClient + VmClient**
（src 侧客户端不改一行）探活通过，CAPTURE 出图落盘（渲染器注入 FakeJpegRenderer
替身，只伪造浏览器 I/O——本文件测三件套编排/清理链与布局恢复纯逻辑，无浏览器
环境也能跑；真实 WebGL 出图语义由 tests/simulator/render/webgl/ 锁定），
面板 /api/snapshot 200；Ctrl+C 路径用任务取消模拟，验证资源清理后三个端口全部
释放（可重新绑定）。单测试 <5s（time_scale 加速 + uvicorn 优雅关闭）。

CLI 解析测试：CliRunner 验证独立入口 `embodied-sim`（simulator.cli）的参数解析/帮助
文本/默认值取自 SimSettings（.env 实时加载、CLI 显式参数优先）。不真启动长跑服务——
把 runner 入口 mock 成立即返回的协程（只伪造进程边界，不改业务逻辑）。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest
from click.testing import CliRunner
from render_testkit import FakeJpegRenderer

import simulator.cli as cli_module
from embodied_agent.robot.client import RobotClient
from embodied_agent.vision.vm.client import VmClient
from simulator.cli import main as sim_cli_main
from simulator.config.mount import load_toolhead_mount
from simulator.render.selection import RendererSelection
from simulator.runner import SimEndpoints, run_sim
from simulator.store.layout_store import LayoutStore
from simulator.web.app import PANEL_DEFAULT_PORT
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, FLANGE_HOME_Z, default_world

# ---------- runner 集成 ----------


@pytest.fixture(autouse=True)
def _profile_root_isolated_with_no_texture_synthesis(monkeypatch, tmp_path):
    """编排测试不写真实 data/sim_profiles 且不吃程序纹理首算（#991 / issue #1410）。

    run_sim 启动读激活渲染档案（issue #1410）——本文件全是编排测试：默认档案根
    指向仓库 data/sim_profiles，测试不得写真实 data/；且真实默认材质带纹理声明，
    首次 snapshot 会对激活材质现算程序纹理（默认 painted_steel + tray_default
    在慢机上数秒，超过 5s 就绪窗口）。本 fixture 把 runner 的 ProfileStore 重定向
    到 tmp 档案根并写入无纹理材质档案（reflective 无纹理声明，load_materials 注入
    缝的档案化形态）——只伪造 I/O 边界（目录重定向），档案读写仍走真实 ProfileStore
    全路径（名单/校验/指针）。需要自定义档案值的测试再 monkeypatch 覆盖。

    #1412 旧旋钮迁移同样重定向：runner 启动段会读/写 MOUNT_CONFIG_PATH 指向的
    yaml（迁移会删除旧键）——tmp 空路径（不存在 → 迁移零 I/O），不得触碰真实
    仓库 simulator.yaml。
    """
    from dataclasses import replace

    import simulator.runner as runner_module
    from simulator.store.profile_store import ProfileStore, default_profile

    root = tmp_path / "sim_profiles"
    store = ProfileStore(root)
    store.save("default", replace(default_profile(), materials={"table": "reflective"}))
    store.write_active("default")
    monkeypatch.setattr(runner_module, "ProfileStore", lambda _root: store)
    monkeypatch.setattr(runner_module, "MOUNT_CONFIG_PATH", tmp_path / "simulator.yaml")


async def _run_sim_with_fake_renderers(**kwargs):
    """run_sim 包装：注入 FakeJpegRenderer 替身（渲染器注入缝，评审修复）。

    不注入则 run_sim 内部构造 WebGLRenderer（需 playwright + 系统 Edge），布局
    恢复等纯逻辑测试会被浏览器环境整体门控——替身只伪造浏览器 I/O，三件套
    编排/清理链断言不受影响。
    """
    return await run_sim(
        capture_renderer=FakeJpegRenderer(),
        panel_renderer=FakeJpegRenderer(width=768, height=512),
        **kwargs,
    )


@pytest.mark.asyncio
async def test_run_sim_full_stack_and_graceful_shutdown(tmp_path, wait_until):
    """三件套同一世界起在临时端口：双 TCP 客户端探活 + CAPTURE 落盘 + 面板 200；
    取消任务（模拟 Ctrl+C）后全部资源清理、端口释放（可重新绑定）。"""
    image_dir = tmp_path / "images"
    started: list[SimEndpoints] = []

    task = asyncio.create_task(
        _run_sim_with_fake_renderers(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=42,
            image_dir=image_dir,
            time_scale=100.0,
            on_started=started.append,
        )
    )
    await wait_until(lambda: started, timeout=5.0)  # 最多等 5s 面板进入服务态
    assert started, "仿真三件套未在超时内就绪"
    endpoints = started[0]
    assert endpoints.panel_url.startswith("http://127.0.0.1:")

    # 机械臂：真实 RobotClient 探活 + GETPOSE（默认布局悬停位）
    robot = RobotClient("127.0.0.1", endpoints.robot_port)
    assert await robot.probe()
    pose = await robot.get_pose()
    assert pose.z == pytest.approx(FLANGE_HOME_Z)

    # 视觉：真实 VmClient 探活 + CAPTURE 出真渲染图落盘（真机 00_*.jpeg 命名）
    vm = VmClient("127.0.0.1", endpoints.vision_port, timeout=5.0, image_dir=str(image_dir))
    assert await vm.probe()
    captured = await vm.capture_task_card()
    assert Path(captured).name.startswith("00_") and Path(captured).exists()

    # 面板：/api/snapshot 200，快照即共享世界（trust_env=False 防环境代理拖慢回环请求）
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.get(f"{endpoints.panel_url}/api/snapshot")
    assert response.status_code == 200
    assert len(response.json()["blocks"]) == 6

    # Ctrl+C 路径：任务取消 → finally 清理链（先停面板再关两个 TCP 服务端）
    await robot.close()
    await vm.close()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    # 资源清理验证：三个端口全部释放（可重新绑定；仍被占用时 start_server 抛 OSError）。
    # Windows 上对刚关闭端口发起 connect 有约 2s 的拒绝延迟，重绑定判定既快又更强。
    for port in (endpoints.robot_port, endpoints.vision_port, endpoints.panel_port):
        probe_server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", port)
        probe_server.close()
        await probe_server.wait_closed()


def test_run_sim_render_config_and_prepare_wiring(monkeypatch, tmp_path, wait_until):
    """runner 渲染装配接线（#923/#925/ADR 0025）：CAPTURE adapter 经
    select_capture_renderer（选择吃 render 节配置、返回已 prepare 的 adapter）、
    面板预览恒 raster 且直接构造；两个出图服务对外就绪前各完成一次 prepare
    （on_started 回调时渲染必然已预热）；RenderState 启动初值 = lighting 节。

    monkeypatch WebGLRenderer 为记录构造参数的替身（只伪造浏览器 I/O）+
    select_capture_renderer 记录替身——注入缝既有模式；选择矩阵本体由
    tests/simulator/render/test_selection.py 锁定。
    """
    import httpx

    import simulator.runner as runner_module
    from simulator.config.mount import DEFAULT_LIGHTING, LightingConfig, RenderConfig, WebGLRenderConfig

    constructed = []

    class SpyingRenderer(FakeJpegRenderer):
        """记录构造参数的替身（渲染/prepare 记录仍走 FakeJpegRenderer）。"""

        def __init__(self, page_url=None, engine=None, pt_samples=None, capture_timeout_ms=None):
            super().__init__()
            self.engine = engine
            self.pt_samples = pt_samples
            constructed.append(self)

    monkeypatch.setattr(runner_module, "WebGLRenderer", SpyingRenderer)
    # lighting 节启动初值 = dim（RenderState 收 load_lighting_config 结果）
    monkeypatch.setattr(runner_module, "load_lighting_config", lambda: LightingConfig(DEFAULT_LIGHTING, "dim"))
    # render 节：webgl 后端 + pathtrace + 8 采样（选择与预览共同消费）
    monkeypatch.setattr(
        runner_module,
        "load_render_config",
        lambda: RenderConfig(backend="webgl", webgl=WebGLRenderConfig(engine="pathtrace", pt_samples=8)),
    )
    # CAPTURE 后端选择替身：记录 (config, page_url, snapshot)，按配置返回已 prepare
    # 的替身 adapter（生产语义 = probe 后构造 + prepare，见 selection.py）
    select_calls: list = []

    def fake_select(config, page_url, initial_snapshot):
        select_calls.append((config, page_url, initial_snapshot))
        capture = SpyingRenderer(engine=config.webgl.engine, pt_samples=config.webgl.pt_samples)
        capture.prepare(initial_snapshot)
        return RendererSelection("webgl", capture, None)

    monkeypatch.setattr(runner_module, "select_capture_renderer", fake_select)

    started: list[SimEndpoints] = []

    async def _run() -> None:
        task = asyncio.create_task(
            run_sim(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                time_scale=100.0,
                layout_root=tmp_path / "layouts",
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            # 预览恒 raster（runner 直接构造）；CAPTURE 由选择替身按配置构造
            assert len(constructed) == 2
            assert constructed[0].engine == "raster"
            assert constructed[1].engine == "pathtrace"
            assert constructed[1].pt_samples == 8
            assert len(select_calls) == 1
            config, page_url, _snapshot = select_calls[0]
            assert config.backend == "webgl"
            assert config.webgl.engine == "pathtrace"
            assert config.webgl.pt_samples == 8
            assert "/capture.html" in page_url()  # 选择收到的出图页回调可用（面板已起）
            # 选择返回的 CAPTURE adapter 已 prepare；预览在 on_started 前各预热一次
            assert [renderer.prepare_calls for renderer in constructed] == [1, 1]
            # RenderState 启动初值 = lighting.active（面板与 CAPTURE 同一状态源）
            async with httpx.AsyncClient(trust_env=False) as http:
                assert (await http.get(f"{endpoints.panel_url}/api/render/lighting")).json() == {"preset": "dim"}
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_run_sim_lifecycle_panel_first_then_selection(monkeypatch, tmp_path, wait_until):
    """#925 启动顺序：面板先起（选择的 page_url 回调已可用）→ 预览 prepare →
    CAPTURE 选择（probe→构造→prepare）→ on_started——严格次序、无跳步。"""

    import simulator.runner as runner_module

    events: list[str] = []

    class OrderRenderer(FakeJpegRenderer):
        def __init__(self, tag: str, width: int = 3072, height: int = 2048) -> None:
            super().__init__(width=width, height=height)
            self.tag = tag

        def prepare(self, snapshot) -> None:  # noqa: ANN001
            events.append(f"{self.tag}.prepare")
            super().prepare(snapshot)

    def fake_select(config, page_url, initial_snapshot):
        events.append("select")
        assert "/capture.html" in page_url()  # 面板未就绪时回调抛错——这里必须已可用
        renderer = OrderRenderer("capture")
        renderer.prepare(initial_snapshot)
        return RendererSelection("webgl", renderer, None)

    monkeypatch.setattr(runner_module, "select_capture_renderer", fake_select)

    def on_started(_endpoints: SimEndpoints) -> None:
        events.append("on_started")

    async def _run() -> None:
        task = asyncio.create_task(
            run_sim(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                layout_root=tmp_path / "layouts",
                panel_renderer=OrderRenderer("preview", width=768, height=512),
                on_started=on_started,
            )
        )
        try:
            await wait_until(lambda: "on_started" in events, timeout=5.0)
            assert events == ["preview.prepare", "select", "capture.prepare", "on_started"]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_run_sim_selection_failure_cleans_up_in_reverse(monkeypatch, tmp_path):
    """#925 失败清理：CAPTURE 选择失败原样抛出，单一 finally 按已创建资源逆序清理
    ——预览 adapter close、robot/vision 未监听、面板端口释放（可重新绑定）。"""
    import socket

    import simulator.runner as runner_module
    from simulator.world.errors import SimulatorError

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    panel_port = probe.getsockname()[1]
    probe.close()

    def failing_select(config, page_url, initial_snapshot):
        raise SimulatorError("无可用 CAPTURE 渲染后端（probe 全档不可用）")

    monkeypatch.setattr(runner_module, "select_capture_renderer", failing_select)
    preview = FakeJpegRenderer(width=768, height=512)
    with pytest.raises(SimulatorError, match="无可用 CAPTURE 渲染后端"):
        asyncio.run(
            run_sim(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=panel_port,
                image_dir=tmp_path / "images",
                layout_root=tmp_path / "layouts",
                panel_renderer=preview,
            )
        )
    assert preview.prepare_calls == 1  # 选择失败前预览已完成预热
    assert preview.close_calls == 1  # 逆序清理关掉了已创建的预览 adapter

    async def _rebind() -> None:
        server = await asyncio.start_server(lambda r, w: None, "127.0.0.1", panel_port)
        server.close()
        await server.wait_closed()

    asyncio.run(_rebind())  # 面板端口已释放


def test_run_sim_explicit_optix_backend_wiring(monkeypatch, tmp_path, wait_until):
    """#925 显式启用：backend=optix + render.optix.profile → 选择吃配置，optix 工厂
    收到命名档（真实 select_capture_renderer + 注入 probes/factories，工单注入面）；
    #961 档位服务：选择结果（RendererSelection）经 provider 晚读——面板 GET 档位
    状态 available=True 且 active=启动档。"""
    import httpx

    import simulator.runner as runner_module
    from simulator.config.mount import RenderConfig
    from simulator.render.availability import Availability

    real_select = runner_module.select_capture_renderer
    profiles: list[str] = []
    capture_prepare: list[int] = []

    class RecordingOptix(FakeJpegRenderer):
        def prepare(self, snapshot) -> None:  # noqa: ANN001
            super().prepare(snapshot)
            capture_prepare.append(1)

    def recording_select(config, page_url, initial_snapshot):
        return real_select(
            config,
            page_url,
            initial_snapshot,
            probes={
                "optix": lambda: Availability.ok(),
                "webgl": lambda engine: Availability.unavailable("webgl2_missing", "替身：webgl 不可用"),
            },
            factories={
                "optix": lambda profile: (profiles.append(profile), RecordingOptix())[1],
                "webgl": lambda *args: pytest.fail("backend=optix 不应构造 webgl adapter"),
            },
        )

    monkeypatch.setattr(runner_module, "select_capture_renderer", recording_select)
    monkeypatch.setattr(
        runner_module, "load_render_config", lambda: RenderConfig(backend="optix", optix_profile="balanced")
    )

    started: list[SimEndpoints] = []

    async def _run() -> None:
        task = asyncio.create_task(
            run_sim(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                layout_root=tmp_path / "layouts",
                panel_renderer=FakeJpegRenderer(
                    width=768, height=512
                ),  # CI 无 Edge：预览替身，本测试只锁 CAPTURE 侧接线
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            assert started, "backend=optix 装配未在超时内就绪"
            assert profiles == ["balanced"]  # render.optix.profile 传到 optix 工厂
            assert capture_prepare == [1]  # on_started 前 CAPTURE 已 prepare（ADR 0025）
            # #961 档位服务接线：backend=optix → available + active=启动档
            async with httpx.AsyncClient(trust_env=False) as http:
                view = (await http.get(f"{started[0].panel_url}/api/render/optix-profile")).json()
            assert view["available"] is True
            assert view["active"] == "balanced"
            assert view["profiles"] == ["performance", "balanced", "quality", "full_resolution"]
            # 显式后端接通视觉链路：CAPTURE 经 vision server 出图（替身渲染）
            from embodied_agent.vision.vm.client import VmClient as _Vm

            vm = _Vm("127.0.0.1", started[0].vision_port, timeout=5.0, image_dir=str(tmp_path / "images"))
            captured = await vm.capture_task_card()
            assert Path(captured).exists()
            await vm.close()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_run_sim_injected_renderer_keeps_profile_service_unavailable(tmp_path, wait_until):
    """#961 注入替身路径：capture_renderer 直接注入 = 无选择结果——面板档位服务
    恒 unavailable（select/按钮禁用语义的 GET 侧锁定；POST 409 由
    test_panel_optix_profile.py 锁定），WebGL/替身路径不散落 None 分支。"""
    import httpx

    started: list[SimEndpoints] = []

    async def _run() -> None:
        task = asyncio.create_task(
            _run_sim_with_fake_renderers(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                layout_root=tmp_path / "layouts",
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            async with httpx.AsyncClient(trust_env=False) as http:
                view = (await http.get(f"{started[0].panel_url}/api/render/optix-profile")).json()
            assert view["available"] is False
            assert view["active"] is None
            assert view["profiles"] == ["performance", "balanced", "quality", "full_resolution"]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_run_sim_shares_single_card_texture_service(monkeypatch, tmp_path, wait_until):
    """runner 单实例 CardTextureService 接线（#960）：create_panel_app 收到的
    card_textures 与 RenderState 持有的是同一实例——上传校验（panel app）与渲染
    解码（RenderState.snapshot）共享同一缓存，不能各建（spec 硬约束，评审 M1
    防回归锁）。

    接线断言走公开面：monkeypatch runner 的 create_panel_app 为记录 kwargs 的
    wrapper（只伪造装配边界、真身照跑，render_state.card_textures 为公开只读
    属性），run_sim 起来后核对两处注入为同一对象。
    """
    import simulator.runner as runner_module

    panel_kwargs: dict = {}
    real_create = runner_module.create_panel_app

    def recording_create(*args, **kwargs):
        panel_kwargs.update(kwargs)
        return real_create(*args, **kwargs)

    monkeypatch.setattr(runner_module, "create_panel_app", recording_create)

    started: list[SimEndpoints] = []

    async def _run() -> None:
        task = asyncio.create_task(
            _run_sim_with_fake_renderers(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                time_scale=100.0,
                layout_root=tmp_path / "layouts",
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            assert started, "仿真三件套未在超时内就绪"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())
    render_state = panel_kwargs["render_state"]
    assert "card_textures" in panel_kwargs, "runner 未把 CardTextureService 注入面板（M1 回归）"
    assert panel_kwargs["card_textures"] is render_state.card_textures, (
        "panel 与 RenderState 各建 CardTextureService 实例（上传校验与渲染解码缓存分裂，违反 #960 单实例约束）"
    )


def test_run_sim_render_state_receives_materials(monkeypatch, tmp_path, wait_until):
    """runner 渲染状态接线（#923 + issue #1410）：RenderState 收激活档案 materials
    节的启动初值（原 load_materials 注入缝随档案化迁移为 ProfileStore 注入，本测试
    覆盖该缝的档案形态），面板 /api/materials/activate 写共享状态（CAPTURE 与面板
    预览同一 RenderState，下次出图同步生效）、GET /api/materials 清单来自
    MaterialCatalog 目录扫描。"""
    from dataclasses import replace

    import httpx

    import simulator.runner as runner_module
    from simulator.store.profile_store import ProfileStore, default_profile

    root = tmp_path / "profiles"
    store = ProfileStore(root)
    store.save("default", replace(default_profile(), materials={"table": "white_paper", "tray_board": "tray_default"}))
    store.write_active("default")
    monkeypatch.setattr(runner_module, "ProfileStore", lambda _root: store)
    # 真实档案带 paper 纹理声明，run_sim 首次 snapshot 会现算——xdist 满载下
    # 现算挤不进 5s 就绪窗口，先经生产公开 API 预热进程级缓存（#991）
    from simulator.render.textures import generate_surface_texture

    generate_surface_texture("paper")

    started: list[SimEndpoints] = []

    async def _run() -> None:
        task = asyncio.create_task(
            _run_sim_with_fake_renderers(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                time_scale=100.0,
                layout_root=tmp_path / "layouts",
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            async with httpx.AsyncClient(trust_env=False) as http:
                # GET 清单：available 扫描仓库档案目录（不硬编码清单），active = 启动初值
                listed = (await http.get(f"{endpoints.panel_url}/api/materials")).json()
                assert listed["surfaces"]["table"]["active"] == "white_paper"
                assert "painted_steel" in listed["surfaces"]["table"]["available"]
                assert listed["profiles"]["table"]["white_paper"]["surface"] == "table"
                # 激活切换写共享 RenderState（GET 跟随）
                response = await http.post(
                    f"{endpoints.panel_url}/api/materials/activate",
                    json={"surface": "table", "material": "reflective"},
                )
                assert response.status_code == 200
                listed = (await http.get(f"{endpoints.panel_url}/api/materials")).json()
                assert listed["surfaces"]["table"]["active"] == "reflective"
                # 未知 surface / 未知档案 422（不兜底）
                for bad in ({"surface": "slot", "material": "reflective"}, {"surface": "table", "material": "no_such"}):
                    assert (
                        await http.post(f"{endpoints.panel_url}/api/materials/activate", json=bad)
                    ).status_code == 422
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_run_sim_render_state_receives_profile_values(monkeypatch, tmp_path, wait_until):
    """runner 渲染状态接线（issue #1410/#1413）：RenderState 初值来自激活档案——
    畸变/托盘框线线宽/相机视场角/材质四节都取 data/sim_profiles 激活档案（替换原先
    直接 load_camera_distortion/load_tray_print_line_width/load_materials 的装配），
    面板对应 GET 端点回显档案值（默认档案值与 simulator.yaml 现行默认一致，
    其余既有测试均走 fixture 默认档案）。"""
    from dataclasses import replace

    import httpx

    import simulator.runner as runner_module
    from simulator.render.textures import generate_surface_texture
    from simulator.store.profile_store import ProfileStore, default_profile

    root = tmp_path / "profiles"
    store = ProfileStore(root)
    base = default_profile()
    store.save(
        "比赛档",
        replace(
            base,
            camera={
                "focal": {},
                "distortion": {"k1": 0.1, "k2": -0.02, "p1": 0.0, "p2": 0.0, "k3": 0.03},
                "exposure": 1.0,
                "grain": 0.012,
                "horizontal_fov_deg": 47.0,
            },
            tray_print={"ring_line_width": 0.00035},
            materials={"table": "white_paper", "tray_board": "tray_default"},
        ),
    )
    store.write_active("比赛档")
    monkeypatch.setattr(runner_module, "ProfileStore", lambda _root: store)
    generate_surface_texture("paper")  # white_paper 带纹理声明，预热进程级缓存（#991）

    started: list[SimEndpoints] = []

    async def _run() -> None:
        task = asyncio.create_task(
            _run_sim_with_fake_renderers(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                time_scale=100.0,
                layout_root=tmp_path / "layouts",
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            async with httpx.AsyncClient(trust_env=False) as http:
                assert (await http.get(f"{endpoints.panel_url}/api/camera/distortion")).json() == {
                    "k1": 0.1,
                    "k2": -0.02,
                    "p1": 0.0,
                    "p2": 0.0,
                    "k3": 0.03,
                }
                assert (await http.get(f"{endpoints.panel_url}/api/tray-print/line-width")).json() == {
                    "ring_line_width": 0.00035
                }
                assert (await http.get(f"{endpoints.panel_url}/api/camera/fov")).json() == {"horizontal_fov_deg": 47.0}
                listed = (await http.get(f"{endpoints.panel_url}/api/materials")).json()
                assert listed["surfaces"]["table"]["active"] == "white_paper"
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_run_sim_applies_profile_block_heights(monkeypatch, tmp_path, wait_until):
    """runner 接线（issue #1422）：启动装配把激活档案 blocks 节（经 resolved_block_heights
    ——缺色 = 默认等高 16mm）应用到世界块；面板 GET /api/blocks/height 回显生效值。"""
    from dataclasses import replace

    import httpx

    import simulator.runner as runner_module
    from simulator.store.profile_store import ProfileStore, default_profile

    root = tmp_path / "profiles"
    store = ProfileStore(root)
    store.save("比赛档", replace(default_profile(), blocks={"red": {"height": 0.045}}))
    store.write_active("比赛档")
    monkeypatch.setattr(runner_module, "ProfileStore", lambda _root: store)

    started: list[SimEndpoints] = []

    async def _run() -> None:
        task = asyncio.create_task(
            _run_sim_with_fake_renderers(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                time_scale=100.0,
                layout_root=tmp_path / "layouts",
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            async with httpx.AsyncClient(trust_env=False) as http:
                data = (await http.get(f"{endpoints.panel_url}/api/blocks/height")).json()
                assert data["heights"]["red"] == pytest.approx(0.045)  # 档案覆盖生效
                assert data["heights"]["blue"] == pytest.approx(DEFAULT_BLOCK_HEIGHT)  # 未覆盖 = 默认布局高度
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_run_sim_migrates_legacy_knobs_before_profile_load(monkeypatch, tmp_path, wait_until):
    """runner 启动早期接线（issue #1412）：migrate_legacy_knobs 在 load_active 读
    初值**之前**执行——simulator.yaml 含旧键 → 启动完成后激活档案携带旧键值
    （面板两个回显端点回显的是迁移后的档案值，且 yaml 旧键被清除、安装键保留）。

    迁移顺序是本测试的断言对象：若迁移放在 load_active 之后，RenderState 初值
    会取迁移前的默认档案（全零），面板 GET 即回显零 —— 测序失败。
    """
    from dataclasses import replace

    import httpx

    import simulator.runner as runner_module
    from simulator.store.profile_store import ProfileStore, default_profile

    yaml_path = tmp_path / "simulator.yaml"
    yaml_path.write_text(
        "camera:\n  dx: 0.08\n  k1: -0.2\n  k2: 0.05\n  p1: 0.001\n  p2: -0.002\n  k3: 0.01\n"
        "tray_print:\n  ring_line_width: 0.00035\n",
        encoding="utf-8",
    )
    store = ProfileStore(tmp_path / "profiles")
    store.save("default", replace(default_profile(), materials={"table": "reflective"}))
    store.write_active("default")
    monkeypatch.setattr(runner_module, "ProfileStore", lambda _root: store)
    monkeypatch.setattr(runner_module, "MOUNT_CONFIG_PATH", yaml_path)

    started: list[SimEndpoints] = []

    async def _run() -> None:
        task = asyncio.create_task(
            _run_sim_with_fake_renderers(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                time_scale=100.0,
                layout_root=tmp_path / "layouts",
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            # 迁移后的激活档案 = 旧键值；面板回显端点消费同一 RenderState 初值
            profile = store.load_active()
            assert profile.camera["distortion"]["k1"] == pytest.approx(-0.2)
            assert profile.camera["distortion"]["k3"] == pytest.approx(0.01)
            assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
            async with httpx.AsyncClient(trust_env=False) as http:
                assert (await http.get(f"{endpoints.panel_url}/api/camera/distortion")).json() == {
                    "k1": -0.2,
                    "k2": 0.05,
                    "p1": 0.001,
                    "p2": -0.002,
                    "k3": 0.01,
                }
                assert (await http.get(f"{endpoints.panel_url}/api/tray-print/line-width")).json() == {
                    "ring_line_width": 0.00035
                }
            # yaml 旧键被清除（安装键 dx 保留）
            text = yaml_path.read_text(encoding="utf-8")
            assert "k1" not in text and "ring_line_width" not in text
            assert "dx: 0.08" in text
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_default_world_light_on_initial_state():
    """默认世界灯开（issue #763 裁决「light_on 初值 = true（默认）」）——腕部光
    开关真值的根基：默认观感保持灯开（「好识别默认场景」红线）。"""
    assert default_world(seed=42).toolhead.light_on is True


def test_run_sim_do00_light_commands_update_world_and_view(tmp_path, wait_until):
    """DO_00 协议命令写腕部光开关真值（#923「协议为源」：LIGHT_ON/LIGHT_OFF 唯一写
    world.toolhead.light_on，渲染器零状态——每次出图快照读真值）；面板视图载荷
    wrist_light 跟随世界真值、环境档正交不动。反向不打通（面板 API 切环境档不回写
    light_on）由 test_panel_lighting 锁定。"""

    started: list[SimEndpoints] = []

    async def _run() -> None:
        import httpx

        task = asyncio.create_task(
            _run_sim_with_fake_renderers(
                host="127.0.0.1",
                robot_port=0,
                vision_port=0,
                panel_port=0,
                seed=42,
                image_dir=tmp_path / "images",
                time_scale=100.0,
                layout_root=tmp_path / "layouts",
                on_started=started.append,
            )
        )
        try:
            await wait_until(lambda: started, timeout=5.0)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            async with httpx.AsyncClient(trust_env=False) as http:
                assert (await http.get(f"{endpoints.panel_url}/api/panel/view")).json()["wrist_light"] is True
                # 经真实 TCP 发 DO_00 命令：LIGHT_OFF → 世界灯态翻转，视图跟随
                robot = RobotClient("127.0.0.1", endpoints.robot_port, timeout=10.0)
                assert await robot.establish()
                try:
                    assert await robot.light_off()
                    view = (await http.get(f"{endpoints.panel_url}/api/panel/view")).json()
                    assert view["wrist_light"] is False
                    assert view["lighting"]["active"] == "default"  # 环境档正交不动
                    assert await robot.light_on()
                    assert (await http.get(f"{endpoints.panel_url}/api/panel/view")).json()["wrist_light"] is True
                finally:
                    await robot.close()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


# ---------- 启动恢复 last 布局（issue #507） ----------

# 假 PNG 图片字节（魔数 + 载荷）：带图存档的卡片图片文件落盘用
_FAKE_PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(32))


def _make_archive(root: Path, name: str, block_pos: tuple[float, float]) -> None:
    """用 LayoutStore 对 default_world 存档一份布局：把红块挪到独特位置后保存。"""
    world = default_world(seed=42)
    red = next(b for b in world.blocks if b.color.value == "red")
    world.set_block_pose(red, block_pos[0], block_pos[1], 0.7)
    LayoutStore(root).save(world, name)


@pytest.mark.asyncio
async def test_run_sim_restores_last_layout(tmp_path, wait_until):
    """run_sim 启动恢复 last 布局：面板 snapshot 为存档布局（红块在存档独特位置）。"""
    root = tmp_path / "layouts"
    _make_archive(root, "存档A", (-0.25, 0.12))
    started: list[SimEndpoints] = []

    task = asyncio.create_task(
        _run_sim_with_fake_renderers(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=7,
            image_dir=tmp_path / "images",
            time_scale=100.0,
            layout_root=root,
            on_started=started.append,
        )
    )
    await wait_until(lambda: started, timeout=5.0)  # 最多等 5s 面板进入服务态
    assert started, "仿真三件套未在超时内就绪"
    endpoints = started[0]
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.get(f"{endpoints.panel_url}/api/snapshot")
    assert response.status_code == 200
    red = next(b for b in response.json()["blocks"] if b["color"] == "red")
    assert red["x"] == pytest.approx(-0.25, abs=1e-3)
    assert red["y"] == pytest.approx(0.12, abs=1e-3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_run_sim_empty_layout_root_default_layout(tmp_path, wait_until):
    """layout_root 无 last 指针（空目录）→ 起来后为默认布局（不随机）。"""
    root = tmp_path / "layouts"
    root.mkdir()
    started: list[SimEndpoints] = []

    task = asyncio.create_task(
        _run_sim_with_fake_renderers(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=7,
            image_dir=tmp_path / "images",
            time_scale=100.0,
            layout_root=root,
            on_started=started.append,
        )
    )
    await wait_until(lambda: started, timeout=5.0)  # 最多等 5s 面板进入服务态
    assert started, "仿真三件套未在超时内就绪"
    endpoints = started[0]
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.get(f"{endpoints.panel_url}/api/snapshot")
    assert response.status_code == 200
    red = next(b for b in response.json()["blocks"] if b["color"] == "red")
    # 默认布局红块位（layout.py _DEFAULT_BLOCKS 首项）；不随机 → 与 default_world 一致
    assert red["x"] == pytest.approx(-0.20, abs=1e-3)
    assert red["y"] == pytest.approx(-0.10, abs=1e-3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _make_nine_archive(root: Path, name: str) -> None:
    """用 LayoutStore 对 default_world(nine_blocks=True) 存档一份九块布局（last 随 save 刷新）。"""
    LayoutStore(root).save(default_world(nine_blocks=True, seed=42), name)


@pytest.mark.asyncio
async def test_run_sim_nine_blocks_enables_nine_block_layout(tmp_path, wait_until):
    """run_sim 九块接线（#1421 评审 Spec P1）：nine_blocks=True → 世界九块（六色 +
    青/粉/棕三色全在）；默认 False 六块行为不变（既有用例覆盖）。"""
    root = tmp_path / "layouts"
    root.mkdir()  # 无 last 指针 → 默认九块布局
    started: list[SimEndpoints] = []

    task = asyncio.create_task(
        _run_sim_with_fake_renderers(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=7,
            image_dir=tmp_path / "images",
            time_scale=100.0,
            layout_root=root,
            nine_blocks=True,
            on_started=started.append,
        )
    )
    await wait_until(lambda: started, timeout=5.0)  # 最多等 5s 面板进入服务态
    assert started, "仿真三件套未在超时内就绪"
    endpoints = started[0]
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.get(f"{endpoints.panel_url}/api/snapshot")
    assert response.status_code == 200
    blocks = response.json()["blocks"]
    assert len(blocks) == 9
    assert {b["color"] for b in blocks} == {
        "red",
        "orange",
        "yellow",
        "green",
        "blue",
        "purple",
        "cyan",
        "pink",
        "brown",
    }
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_run_sim_nine_blocks_archive_on_six_block_world_falls_back(tmp_path, wait_until):
    """块集错配启动恢复兜底（#1421 评审 P1）：last 指向九块存档、六块启动（默认）→
    apply_layout 写前块集校验拒绝 → 既有「存档不可恢复 → 警告 + 回默认布局」兜住，
    起来为六块默认布局（红块默认位——拒绝非静默部分应用/半应用）。"""
    root = tmp_path / "layouts"
    _make_nine_archive(root, "九块")
    started: list[SimEndpoints] = []

    task = asyncio.create_task(
        _run_sim_with_fake_renderers(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=7,
            image_dir=tmp_path / "images",
            time_scale=100.0,
            layout_root=root,
            on_started=started.append,
        )
    )
    await wait_until(lambda: started, timeout=5.0)  # 最多等 5s 面板进入服务态
    assert started, "仿真三件套未在超时内就绪"
    endpoints = started[0]
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.get(f"{endpoints.panel_url}/api/snapshot")
    assert response.status_code == 200
    blocks = response.json()["blocks"]
    assert len(blocks) == 6  # 回退默认六块（九块存档未被部分应用）
    red = next(b for b in blocks if b["color"] == "red")
    assert red["x"] == pytest.approx(-0.20, abs=1e-3)
    assert red["y"] == pytest.approx(-0.10, abs=1e-3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_run_sim_corrupt_last_layout_falls_back_to_default(tmp_path, wait_until):
    """last 指针指向损坏存档（截断 yaml）→ 启动不阻塞，警告 + 回默认布局（用户故事 11）。"""
    root = tmp_path / "layouts"
    _make_archive(root, "存档A", (-0.25, 0.12))
    # 截断 layout.yaml 使存档损坏（last 指针仍指向「存档A」）
    (root / "存档A" / "layout.yaml").write_text("version: 1\nworkbench: {x: 0.1", encoding="utf-8")
    started: list[SimEndpoints] = []

    task = asyncio.create_task(
        _run_sim_with_fake_renderers(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=7,
            image_dir=tmp_path / "images",
            time_scale=100.0,
            layout_root=root,
            on_started=started.append,
        )
    )
    await wait_until(lambda: started, timeout=5.0)  # 最多等 5s 面板进入服务态
    assert started, "仿真三件套未在超时内就绪"
    endpoints = started[0]
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.get(f"{endpoints.panel_url}/api/snapshot")
    assert response.status_code == 200
    red = next(b for b in response.json()["blocks"] if b["color"] == "red")
    # 损坏档未恢复：回默认布局（红块默认位）
    assert red["x"] == pytest.approx(-0.20, abs=1e-3)
    assert red["y"] == pytest.approx(-0.10, abs=1e-3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_run_sim_unreadable_card_image_falls_back_to_default(tmp_path, wait_until, monkeypatch):
    """last 指向存档的卡片图片存在但读不出（权限/占用）→ 启动不阻塞，警告 + 回默认布局（#1102）。

    与截断 YAML 同属「存档不可恢复」族：OSError 在唯一 I/O 层收敛为 SimulatorError 后，
    被 runner 既有捕获兜住回默认布局——修复前该路径的 OSError 会直接击溃 run_sim 启动。
    """
    root = tmp_path / "layouts"
    world = default_world(seed=42)
    red = next(b for b in world.blocks if b.color.value == "red")
    world.set_block_pose(red, -0.25, 0.12, 0.7)
    world.task_cards[0].image = _FAKE_PNG
    LayoutStore(root).save(world, "存档A")
    card_path = next(iter((root / "存档A").glob("card*")))
    orig_read_bytes = Path.read_bytes

    def _blocked(self: Path, *args, **kwargs):  # noqa: ANN002, ANN003
        if self == card_path:
            raise PermissionError("模拟文件被占用")
        return orig_read_bytes(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_bytes", _blocked)
    started: list[SimEndpoints] = []

    task = asyncio.create_task(
        _run_sim_with_fake_renderers(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=7,
            image_dir=tmp_path / "images",
            time_scale=100.0,
            layout_root=root,
            on_started=started.append,
        )
    )
    await wait_until(lambda: started, timeout=5.0)  # 最多等 5s 面板进入服务态
    assert started, "仿真三件套未在超时内就绪"
    endpoints = started[0]
    async with httpx.AsyncClient(trust_env=False) as http:
        response = await http.get(f"{endpoints.panel_url}/api/snapshot")
    assert response.status_code == 200
    red = next(b for b in response.json()["blocks"] if b["color"] == "red")
    # 图片读不出的存档未恢复：回默认布局（红块默认位，与损坏 YAML 同语义）
    assert red["x"] == pytest.approx(-0.20, abs=1e-3)
    assert red["y"] == pytest.approx(-0.10, abs=1e-3)
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


# ---------- CLI 解析（独立入口 embodied-sim） ----------


def _invoke_sim(monkeypatch, args: list[str]):
    """mock run_sim 为立即返回的协程后调独立入口，返回 (result, 收到的参数)。"""
    captured: dict = {}

    async def fake(**kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(cli_module, "run_sim", fake)
    result = CliRunner().invoke(sim_cli_main, args)
    return result, captured


def test_sim_help_lists_all_options():
    result = CliRunner().invoke(sim_cli_main, ["--help"])
    assert result.exit_code == 0
    for option in (
        "--host",
        "--robot-port",
        "--vision-port",
        "--panel-port",
        "--seed",
        "--image-dir",
        "--time-scale",
        "--capture-fail",
        "--nine-blocks",
    ):
        assert option in result.output


def test_sim_forwards_options(monkeypatch, tmp_path):
    """显式参数原样转发给 run_sim，启动横幅打印三件套地址与对接指引。"""
    result, captured = _invoke_sim(
        monkeypatch,
        [
            "--host",
            "127.0.0.1",
            "--robot-port",
            "18888",
            "--vision-port",
            "18000",
            "--panel-port",
            "18090",
            "--seed",
            "7",
            "--image-dir",
            str(tmp_path / "imgs"),
            "--time-scale",
            "5",
            "--capture-fail",
        ],
    )
    assert result.exit_code == 0
    assert captured == {
        "host": "127.0.0.1",
        "robot_port": 18888,
        "vision_port": 18000,
        "panel_port": 18090,
        "seed": 7,
        "image_dir": str(tmp_path / "imgs"),
        "time_scale": 5.0,
        "capture_fail": True,
        "nine_blocks": False,
        # 工具头安装参数（ADR 0018）：CLI 启动时从 simulator.yaml 加载（同 CWD 口径）
        "mount": load_toolhead_mount(),
    }
    assert "127.0.0.1:18888" in result.output
    assert "ROBOT_HOST" in result.output and "VISION_HOST" in result.output


def test_sim_nine_blocks_flag(monkeypatch):
    """--nine-blocks 开关转发给 run_sim（#1421 运行态启用入口）；不传默认 False。"""
    result, captured = _invoke_sim(monkeypatch, ["--nine-blocks"])
    assert result.exit_code == 0
    assert captured["nine_blocks"] is True
    assert "九块模式" in result.output  # 启动横幅标注九块（六块默认不标注）


def test_sim_defaults_from_env(monkeypatch, tmp_path):
    """不传参时 robot/vision 端口与 image_dir 取 SimSettings（.env 实时加载），面板端口取 PANEL_DEFAULT_PORT。"""
    monkeypatch.setenv("ROBOT_PORT", "18888")
    monkeypatch.setenv("VISION_PORT", "18000")
    monkeypatch.setenv("IMAGE_DIR", str(tmp_path / "env_imgs"))
    result, captured = _invoke_sim(monkeypatch, [])
    assert result.exit_code == 0
    assert captured["robot_port"] == 18888
    assert captured["vision_port"] == 18000
    assert captured["image_dir"] == str(tmp_path / "env_imgs")
    assert captured["panel_port"] == PANEL_DEFAULT_PORT
    assert captured["seed"] is None
    assert captured["time_scale"] == 1.0
    assert captured["capture_fail"] is False


def test_sim_explicit_overrides_env(monkeypatch):
    """CLI 显式参数优先于 .env/环境变量。"""
    monkeypatch.setenv("ROBOT_PORT", "18888")
    result, captured = _invoke_sim(monkeypatch, ["--robot-port", "19999"])
    assert result.exit_code == 0
    assert captured["robot_port"] == 19999
