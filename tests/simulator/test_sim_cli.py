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
from simulator.runner import SimEndpoints, run_sim
from simulator.store.layout_store import LayoutStore
from simulator.web.app import PANEL_DEFAULT_PORT
from simulator.world.layout import FLANGE_HOME_Z, default_world

# ---------- runner 集成 ----------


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
async def test_run_sim_full_stack_and_graceful_shutdown(tmp_path):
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
    for _ in range(250):  # 最多等 5s 面板进入服务态
        if started:
            break
        await asyncio.sleep(0.02)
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


def test_run_sim_webgl_renderers_receive_lighting_preset(monkeypatch, tmp_path):
    """runner 缺省构造的两个 WebGLRenderer 收到 lighting=load_lighting_preset() +
    wrist_light=world.toolhead.light_on（#795 双光源模型），且面板
    /api/render/lighting 能对两个渲染器（CAPTURE + 面板预览）同步切换环境档、
    不动腕部光层（#752 PR-2 接线先例演进）。

    monkeypatch WebGLRenderer 为记录构造参数的替身（不拉浏览器）+ monkeypatch
    load_lighting_preset 返回特定预设——注入缝既有模式（替身只伪造浏览器 I/O，
    布局恢复/编排断言不受浏览器环境门控）。
    """
    import httpx

    import simulator.runner as runner_module

    constructed = []

    class SpyingRenderer(FakeJpegRenderer):
        """记录构造参数与 set_lighting/set_wrist_light/set_materials 切换的替身（渲染仍走 FakeJpegRenderer）。"""

        def __init__(
            self,
            camera=None,
            page_url=None,
            lighting=None,
            wrist_light=None,
            materials=None,
            engine=None,
            pt_samples=None,
            width=3072,
            height=2048,
        ):
            super().__init__(width=width, height=height)
            self.camera = camera
            self._lighting = lighting
            self._wrist_light = wrist_light
            self._materials = materials
            self._engine = engine
            self._pt_samples = pt_samples
            constructed.append(self)

        @property
        def engine(self):
            return self._engine

        @property
        def pt_samples(self):
            return self._pt_samples

        @property
        def lighting(self):
            return self._lighting

        def set_lighting(self, preset):
            self._lighting = preset

        @property
        def wrist_light(self):
            return self._wrist_light

        def set_wrist_light(self, on):
            self._wrist_light = on

        @property
        def materials(self):
            return self._materials

        def set_materials(self, materials):
            self._materials = materials

    monkeypatch.setattr(runner_module, "WebGLRenderer", SpyingRenderer)
    monkeypatch.setattr(runner_module, "load_lighting_preset", lambda: "dim")
    # 出图引擎接线（拟真渲染）：CAPTURE 吃 load_render_config，面板预览恒 raster
    from simulator.config.mount import RenderConfig

    monkeypatch.setattr(runner_module, "load_render_config", lambda: RenderConfig(engine="pathtrace", pt_samples=8))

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
            for _ in range(250):  # 最多等 5s 面板进入服务态
                if started:
                    break
                await asyncio.sleep(0.02)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            # 两个渲染器（CAPTURE + 面板预览）构造都收到同一环境档启动初值 dim；
            # 腕部光初值 = 协议灯态（light_on 默认 True，DO_00 为源，无 yaml 入口）
            assert [r.lighting for r in constructed] == ["dim", "dim"]
            assert [r.wrist_light for r in constructed] == [True, True]
            # 分辨率：CAPTURE 全分辨率、面板预览 768×512（issue #642）
            assert constructed[0].camera.width == 3072
            assert constructed[1].camera.width == 768
            # 出图引擎（拟真渲染）：CAPTURE = render 节配置（pathtrace + 采样数），
            # 面板预览恒 raster（交互轮询路径不吃路径追踪耗时）
            assert constructed[0].engine == "pathtrace"
            assert constructed[0].pt_samples == 8
            assert constructed[1].engine == "raster"
            async with httpx.AsyncClient(trust_env=False) as http:
                assert (await http.get(f"{endpoints.panel_url}/api/render/lighting")).json() == {"preset": "dim"}
                response = await http.post(
                    f"{endpoints.panel_url}/api/render/lighting", json={"preset": "ambient_only"}
                )
                assert response.status_code == 200
                assert response.json() == {"preset": "ambient_only"}
            # 面板 API 对两个渲染器同步切换环境档（capture_renderer 注入 create_panel_app）
            assert [r.lighting for r in constructed] == ["ambient_only", "ambient_only"]
            # 正交性：环境档切换不动腕部光层（腕部光唯一源 = DO_00 协议）
            assert [r.wrist_light for r in constructed] == [True, True]
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


def test_run_sim_webgl_renderers_receive_materials_preset(monkeypatch, tmp_path):
    """runner 缺省构造的两个 WebGLRenderer 收到 materials=load_materials()，且面板
    /api/materials/activate 能对两个渲染器（CAPTURE + 面板预览）同步切换、GET
    /api/materials 清单来自档案目录扫描（#752 PR-3，镜像 lighting 接线先例）。

    monkeypatch WebGLRenderer 为记录构造参数的替身（不拉浏览器）+ monkeypatch
    load_materials 返回特定映射——注入缝既有模式。
    """
    import httpx

    import simulator.runner as runner_module

    constructed = []

    class SpyingRenderer(FakeJpegRenderer):
        """记录构造参数与 set_materials 切换的替身（渲染仍走 FakeJpegRenderer）。"""

        def __init__(
            self,
            camera=None,
            page_url=None,
            lighting=None,
            wrist_light=None,
            materials=None,
            engine=None,
            pt_samples=None,
            width=3072,
            height=2048,
        ):
            super().__init__(width=width, height=height)
            self.camera = camera
            self._materials = materials
            constructed.append(self)

        @property
        def materials(self):
            return self._materials

        def set_materials(self, materials):
            self._materials = materials

    monkeypatch.setattr(runner_module, "WebGLRenderer", SpyingRenderer)
    monkeypatch.setattr(runner_module, "load_materials", lambda: {"table": "white_paper", "tray_board": "tray_default"})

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
            for _ in range(250):  # 最多等 5s 面板进入服务态
                if started:
                    break
                await asyncio.sleep(0.02)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            # 两个渲染器（CAPTURE + 面板预览）构造都收到同一启动初值映射
            assert [r.materials for r in constructed] == [
                {"table": "white_paper", "tray_board": "tray_default"},
                {"table": "white_paper", "tray_board": "tray_default"},
            ]
            async with httpx.AsyncClient(trust_env=False) as http:
                # GET 清单：available 扫描仓库档案目录（不硬编码清单），active = 启动初值
                listed = (await http.get(f"{endpoints.panel_url}/api/materials")).json()
                assert listed["surfaces"]["table"]["active"] == "white_paper"
                assert "painted_steel" in listed["surfaces"]["table"]["available"]
                # 静态路由可用（出图页 fetch 档案的通道）
                assert (await http.get(f"{endpoints.panel_url}/materials/white_paper.json")).status_code == 200
                # 激活切换对两个渲染器同步
                response = await http.post(
                    f"{endpoints.panel_url}/api/materials/activate",
                    json={"surface": "table", "material": "reflective"},
                )
                assert response.status_code == 200
                assert [r.materials for r in constructed] == [
                    {"table": "reflective", "tray_board": "tray_default"},
                    {"table": "reflective", "tray_board": "tray_default"},
                ]
                # 未知 surface / 未知档案 422（不兜底）
                for bad in ({"surface": "slot", "material": "reflective"}, {"surface": "table", "material": "no_such"}):
                    assert (
                        await http.post(f"{endpoints.panel_url}/api/materials/activate", json=bad)
                    ).status_code == 422
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


# ---------- DO_00 腕部光联动（#795 双光源模型；原 #763 整档联动演进） ----------


def test_default_world_light_on_initial_state():
    """默认世界灯开（issue #763 裁决「light_on 初值 = true（默认）」）——腕部光
    启动初值的根基：默认观感保持灯开（「好识别默认场景」红线）。"""
    assert default_world(seed=42).toolhead.light_on is True


def test_run_sim_do00_light_commands_link_renderers(monkeypatch, tmp_path):
    """DO_00 协议命令联动渲染腕部光层（#795 双光源模型「协议为源、渲染为果」）：
    启动腕部光初值 = world.toolhead.light_on（无 yaml 矛盾态——环境档与腕部光
    正交，yaml 环境档原样保留）；经真实 TCP 发 LIGHT_OFF → 两个渲染器
    set_wrist_light(False)、环境档不动；LIGHT_ON → set_wrist_light(True)。
    反向不打通（面板 API 切环境档不回写 light_on）由 test_panel_lighting 锁定。"""
    import simulator.runner as runner_module

    constructed = []

    class LightSpyRenderer(FakeJpegRenderer):
        """记录构造 lighting/wrist_light 初值与切换的替身（渲染仍走 FakeJpegRenderer）。"""

        def __init__(
            self,
            camera=None,
            page_url=None,
            lighting=None,
            wrist_light=None,
            materials=None,
            engine=None,
            pt_samples=None,
            width=3072,
            height=2048,
        ):
            super().__init__(width=width, height=height)
            self.camera = camera
            self._lighting = lighting
            self._wrist_light = wrist_light
            constructed.append(self)

        @property
        def lighting(self):
            return self._lighting

        def set_lighting(self, preset):
            self._lighting = preset

        @property
        def wrist_light(self):
            return self._wrist_light

        def set_wrist_light(self, on):
            self._wrist_light = on

    monkeypatch.setattr(runner_module, "WebGLRenderer", LightSpyRenderer)
    # yaml 环境档 dim：与灯态正交（DO_00 命令绝不改环境档），全程应保持 dim
    monkeypatch.setattr(runner_module, "load_lighting_preset", lambda: "dim")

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
            for _ in range(250):  # 最多等 5s 面板进入服务态
                if started:
                    break
                await asyncio.sleep(0.02)
            assert started, "仿真三件套未在超时内就绪"
            endpoints = started[0]
            # 启动：环境档 = yaml 原样（dim 保留，不再被灯态强制改写）；腕部光 = 协议
            # 灯态（light_on 默认 True）
            assert [r.lighting for r in constructed] == ["dim", "dim"]
            assert [r.wrist_light for r in constructed] == [True, True]
            # 经真实 TCP 发 DO_00 命令：LIGHT_OFF → 两渲染器同步腕部光灭、环境档不动
            robot = RobotClient("127.0.0.1", endpoints.robot_port, timeout=10.0)
            assert await robot.establish()
            try:
                assert await robot.light_off()
                assert [r.wrist_light for r in constructed] == [False, False]
                assert [r.lighting for r in constructed] == ["dim", "dim"]
                assert await robot.light_on()
                assert [r.wrist_light for r in constructed] == [True, True]
                assert [r.lighting for r in constructed] == ["dim", "dim"]
            finally:
                await robot.close()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(_run())


# ---------- 启动恢复 last 布局（issue #507） ----------


def _make_archive(root: Path, name: str, block_pos: tuple[float, float]) -> None:
    """用 LayoutStore 对 default_world 存档一份布局：把红块挪到独特位置后保存。"""
    world = default_world(seed=42)
    red = next(b for b in world.blocks if b.color.value == "red")
    world.set_block_pose(red, block_pos[0], block_pos[1], 0.7)
    LayoutStore(root).save(world, name)


@pytest.mark.asyncio
async def test_run_sim_restores_last_layout(tmp_path):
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
    for _ in range(250):  # 最多等 5s 面板进入服务态
        if started:
            break
        await asyncio.sleep(0.02)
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
async def test_run_sim_empty_layout_root_default_layout(tmp_path):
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
    for _ in range(250):
        if started:
            break
        await asyncio.sleep(0.02)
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


@pytest.mark.asyncio
async def test_run_sim_corrupt_last_layout_falls_back_to_default(tmp_path):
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
    for _ in range(250):
        if started:
            break
        await asyncio.sleep(0.02)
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
        # 工具头安装参数（ADR 0018）：CLI 启动时从 simulator.yaml 加载（同 CWD 口径）
        "mount": load_toolhead_mount(),
    }
    assert "127.0.0.1:18888" in result.output
    assert "ROBOT_HOST" in result.output and "VISION_HOST" in result.output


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
