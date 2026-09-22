# SPDX-License-Identifier: Apache-2.0
"""GUI REST API 路由测试（/api/status、/api/config、点位 CRUD、/api/text_command）。"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from embodied_agent.agent.tasks.observation_stations import sub_station_name, sub_station_note
from embodied_agent.gui.api.eai import parse_listening_ports
from embodied_agent.gui.ops import env_file
from embodied_agent.net.speech_endpoints import SPEECH_HTTP_PORT
from robot_protocol.waypoint_names import HOME, SCENE_OBS, SOURCE_AREA_OBS, TARGET_AREA_OBS

# payloads.py 同目录导入（issue #595，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import (  # noqa: E402
    calib_detect,
    config_body,
    eai_box_env,
    eai_box_request,
    sub_station,
    text_command,
    waypoint_clear,
    waypoint_create,
    waypoint_goto,
    waypoint_pin,
    zone_goto,
)

# config / gui / app / client 共享 fixture 见 conftest.py（issue #683 装配单点）


class TestHealthEndpoint:
    """GET /api/health 返回 200 + 状态字段。"""

    def test_health_returns_200_with_fields(self, client):
        resp = client.get("/api/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert "state" in data
        # 无 orchestrator 时 state = "idle"
        assert data["state"] == "idle"


class TestTaskImagePreviewEndpoint:
    """当前任务图片展示会话不回读图片目录。"""

    def test_returns_empty_session_before_task(self, client):
        response = client.get("/api/task-image-preview")
        assert response.status_code == 200
        assert response.json()["session"] is None


class TestConfigEndpoint:
    """POST /api/config 更新配置并返回 ok。"""

    def test_update_config_returns_ok(self, client, config):
        resp = client.post("/api/config", json=config_body(robot_host="10.0.0.1"))
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        # 配置已更新
        assert config.robot_host == "10.0.0.1"

    def test_get_config_returns_groups(self, client):
        resp = client.get("/api/config")
        assert resp.status_code == 200
        data = resp.json()
        # to_groups 返回分组字典
        assert "网络" in data
        assert "robot_host" in data["网络"]

    def test_update_config_response_has_no_warnings(self, client):
        """软限幅 warnings 机制已删除：POST /api/config 响应不含 warnings 字段。"""
        resp = client.post("/api/config", json=config_body(z_lower_m=0.12))
        assert resp.status_code == 200
        assert "warnings" not in resp.json()

    def test_restart_required_only_for_changed_keys(self, client):
        """需重启字段（分类表判定）显式返回；变更字段才出现在 restart_required。"""
        resp = client.post("/api/config", json=config_body(vision_backend="opencv"))
        assert resp.status_code == 200
        assert resp.json()["restart_required"] == ["vision_backend"]

    def test_no_restart_when_value_unchanged(self, client, config):
        """原样保存（值未变）不触发热应用也不报重启。"""
        current_backend = config.vision_backend
        resp = client.post("/api/config", json=config_body(vision_backend=current_backend))
        assert resp.status_code == 200
        assert resp.json()["restart_required"] == []

    def test_unknown_field_rejected_400(self, client):
        """未知字段整批拒绝（issue #309：旧实现静默忽略）。"""
        resp = client.post("/api/config", json=config_body(not_a_field=1))
        assert resp.status_code == 400


class TestWaypointCRUD:
    """点位 CRUD：GET 列表 / POST 创建 / DELETE 删除。"""

    def test_get_waypoints_returns_dict(self, client):
        resp = client.get("/api/waypoints")
        assert resp.status_code == 200
        data = resp.json()
        # WaypointManager 初始化时写入默认点位
        assert isinstance(data, dict)
        assert HOME in data

    def test_create_waypoint(self, client, gui):
        resp = client.post("/api/waypoints/create", json=waypoint_create("test_wp", note="测试点"))
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        # 确认已保存
        assert "test_wp" in gui.waypoints.list_all()

    def test_delete_waypoint(self, client, gui):
        # 先创建再删除
        gui.waypoints.create("to_delete", "待删除")
        resp = client.delete("/api/waypoints/to_delete")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert "to_delete" not in gui.waypoints.list_all()

    def test_pin_waypoint(self, client, gui):
        resp = client.post("/api/waypoints/pin", json=waypoint_pin(HOME, True))
        assert resp.status_code == 200
        pin_data = resp.json()
        assert pin_data["ok"] is True
        assert pin_data["pinned"] is True
        assert gui.waypoints.list_all()[HOME]["pinned"] is True

    def test_pin_missing_waypoint_returns_404(self, client):
        resp = client.post("/api/waypoints/pin", json=waypoint_pin("ghost", True))
        assert resp.status_code == 404

    def test_get_waypoints_marks_builtin_flag(self, client, gui):
        gui.waypoints.create("user_wp", "自建")
        resp = client.get("/api/waypoints")
        assert resp.status_code == 200
        data = resp.json()
        assert data[HOME]["builtin"] is True
        assert data["user_wp"]["builtin"] is False

    def test_get_waypoints_orders_builtin_by_template_definition(self, config, make_app):
        """展示顺序不依赖文件物理键序（issue #1030）：落盘原子写固定 sort_keys，
        文件键序为字母序，响应仍须按「内设位模板定义序 → 用户自建位」返回。"""
        from fastapi.testclient import TestClient

        from embodied_agent.atomic_io import write_json
        from embodied_agent.gui.server import GuiServer
        from embodied_agent.robot.waypoint import DEFAULT_WAYPOINTS

        write_json(
            Path(config.waypoint_file),
            {**{k: dict(v) for k, v in DEFAULT_WAYPOINTS.items()}, "user_wp": {"x": 0, "y": 0, "z": 0, "note": "自建"}},
        )
        gui = GuiServer(config)
        client = TestClient(make_app(gui, config, calibration=MagicMock()))

        data = client.get("/api/waypoints").json()

        assert list(data.keys()) == [*DEFAULT_WAYPOINTS.keys(), "user_wp"]

    def test_delete_builtin_waypoint_returns_400(self, client, gui):
        resp = client.delete(f"/api/waypoints/{HOME}")
        assert resp.status_code == 400
        assert HOME in gui.waypoints.list_all()

    def test_delete_sub_station_referenced_waypoint_returns_400(self, client, gui):
        """被观测站位配置引用的子点位：禁止经通用 DELETE 删除（子点位引用保护）。"""
        resp = client.post("/api/observation-stations/sub", json=sub_station("source"))
        assert resp.status_code == 200
        name = resp.json()["name"]

        resp = client.delete(f"/api/waypoints/{name}")

        assert resp.status_code == 400
        assert "观测站位" in resp.json()["detail"]
        assert name in gui.waypoints.list_all()

    def test_clear_builtin_waypoint(self, client, gui):
        from embodied_agent.robot.waypoint import RobotPose

        gui.waypoints.set(HOME, RobotPose(x=0.3, y=-0.2, z=0.15, qw=1.0))
        resp = client.post("/api/waypoints/clear", json=waypoint_clear(HOME))
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        pose = gui.waypoints.get(HOME)
        assert pose is not None
        assert pose.x == 0.0 and pose.y == 0.0 and pose.z == 0.0

    def test_clear_user_waypoint_returns_400(self, client, gui):
        gui.waypoints.create("user_wp", "自建")
        resp = client.post("/api/waypoints/clear", json=waypoint_clear("user_wp"))
        assert resp.status_code == 400
        assert "不是内设点位" in resp.json()["detail"]


class TestWaypointGoto:
    """POST /api/waypoints/goto：操作员快捷前往，经统一运动控制闸 hub.require("debug")（issue #1062），
    收敛到 ManualMotion.goto_named（issue #1293）：查表 + #1027 未示教守卫在服务内。
    """

    def _manual_mock(self, gui):
        """注入 orchestrator 替身并返回 manual mock（断言 goto_named 是否被下发）。"""
        orchestrator = MagicMock()
        manual = MagicMock()
        manual.goto_named = AsyncMock(return_value=True)
        orchestrator.ctx.motion.manual = AsyncMock(return_value=manual)
        gui.set_orchestrator(orchestrator)
        return manual

    def test_goto_waypoint_moves_after_debug_activation(self, client, gui):
        from embodied_agent.robot.waypoint import RobotPose

        manual = self._manual_mock(gui)
        gui.waypoints.set(HOME, RobotPose(x=0.3, y=0.2, z=0.15, qw=1, qx=0, qy=0, qz=0))
        gui.motion_hub.activate("debug")

        resp = client.post("/api/waypoints/goto", json=waypoint_goto(HOME))

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        manual.goto_named.assert_awaited_once_with(HOME)

    def test_goto_waypoint_not_found(self, client, gui):
        manual = self._manual_mock(gui)
        manual.goto_named = AsyncMock(side_effect=KeyError("点位 ghost_wp 不存在（先在点位管理中示教保存）"))
        gui.motion_hub.activate("debug")
        resp = client.post("/api/waypoints/goto", json=waypoint_goto("ghost_wp"))
        assert resp.status_code == 404

    def test_goto_waypoint_untaught_400(self, client, gui):
        """未示教占位点位经 goto_named 守卫抛 ValueError → 400（issue #1027/#1293）。"""
        manual = self._manual_mock(gui)
        manual.goto_named = AsyncMock(side_effect=ValueError("点位 SCENE_OBS 未示教，请先在点位与校核页示教"))
        gui.motion_hub.activate("debug")
        resp = client.post("/api/waypoints/goto", json=waypoint_goto(SCENE_OBS))
        assert resp.status_code == 400
        assert "未示教" in resp.json()["detail"]

    def test_goto_waypoint_without_activation_409(self, client, gui):
        """hub 空闲（无任何模块激活）时快捷前往被拒：须先激活调试权。"""
        manual = self._manual_mock(gui)

        resp = client.post("/api/waypoints/goto", json=waypoint_goto(HOME))

        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] is None
        manual.goto_named.assert_not_awaited()

    def test_goto_waypoint_rejected_while_agent_holds_hub(self, client, gui):
        """任务运动在途（hub=agent，orchestrator._start_task 激活）时手动 goto 被拒（issue #1062 危害链回归）。"""
        manual = self._manual_mock(gui)
        gui.motion_hub.activate("agent")

        resp = client.post("/api/waypoints/goto", json=waypoint_goto(HOME))

        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] == "agent"
        manual.goto_named.assert_not_awaited()


class TestObservationStations:
    """任务二观测站位 API：GET 结构 / POST sub 自动命名 / DELETE sub 联动移除。"""

    def test_get_observation_stations_structure(self, client):
        resp = client.get("/api/observation-stations")
        assert resp.status_code == 200
        data = resp.json()
        assert "areas" in data
        by_key = {area["key"]: area for area in data["areas"]}
        assert set(by_key) == {"source", "target"}
        source = by_key["source"]
        assert source["label"] == "物块区"
        assert source["main"]["waypoint"] == SOURCE_AREA_OBS
        assert source["main"]["taught"] is False
        assert source["sub_stations"] == []
        target = by_key["target"]
        assert target["label"] == "托盘区"
        assert target["main"]["waypoint"] == TARGET_AREA_OBS
        assert target["sub_stations"] == []

    def test_add_sub_station_auto_names_and_persists(self, client, gui):
        resp = client.post("/api/observation-stations/sub", json=sub_station("source"))
        assert resp.status_code == 200
        data = resp.json()
        assert data == {"ok": True, "name": sub_station_name("source", 1), "note": sub_station_note("source", 1)}
        assert sub_station_name("source", 1) in gui.waypoints.list_all()
        assert gui.stations.sub_station_names() == [sub_station_name("source", 1)]

    def test_add_second_sub_station_increments_counter(self, client, gui):
        client.post("/api/observation-stations/sub", json=sub_station("source"))
        resp = client.post("/api/observation-stations/sub", json=sub_station("source"))
        assert resp.status_code == 200
        assert resp.json()["name"] == sub_station_name("source", 2)

    def test_add_sub_station_invalid_area_400(self, client):
        resp = client.post("/api/observation-stations/sub", json=sub_station("bogus"))
        assert resp.status_code == 400

    def test_remove_sub_station_removes_config_and_waypoint(self, client, gui):
        client.post("/api/observation-stations/sub", json=sub_station("target"))
        resp = client.delete(f"/api/observation-stations/sub/{sub_station_name('target', 1)}")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert sub_station_name("target", 1) not in gui.waypoints.list_all()
        assert gui.stations.sub_station_names() == []

    def test_remove_sub_station_missing_404(self, client):
        resp = client.delete("/api/observation-stations/sub/ghost")
        assert resp.status_code == 404

    def test_add_sub_station_skips_user_waypoint_collision(self, client, gui):
        """自动命名并入 waypoints 存量：已有用户自建首个源区子站名时顺延为下一个编号，
        不静默复用其既有 note/坐标（issue #550 评审发现 3）。"""
        gui.waypoints.create(sub_station_name("source", 1), "用户自建位")
        resp = client.post("/api/observation-stations/sub", json=sub_station("source"))
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "name": sub_station_name("source", 2), "note": sub_station_note("source", 2)}
        # 用户自建点位未被引用/覆盖，note 保持不变
        assert gui.waypoints.list_all()[sub_station_name("source", 1)]["note"] == "用户自建位"
        assert gui.stations.sub_station_names() == [sub_station_name("source", 2)]

    def test_stations_derivation_from_real_store(self, client, gui):
        """真实 ObservationStationStore.stations() 的非空派生（user story 13）：主位在前、
        子点位按配置序，calibration_owner/detects 从所属区主观察位派生（评审发现 4）。"""
        from embodied_agent.agent.tasks.assembly.prior import MappingStation

        client.post("/api/observation-stations/sub", json=sub_station("source"))
        client.post("/api/observation-stations/sub", json=sub_station("source"))
        client.post("/api/observation-stations/sub", json=sub_station("target"))

        assert gui.stations.stations("source") == [
            MappingStation(SOURCE_AREA_OBS, SOURCE_AREA_OBS, "block"),
            MappingStation(sub_station_name("source", 1), SOURCE_AREA_OBS, "block"),
            MappingStation(sub_station_name("source", 2), SOURCE_AREA_OBS, "block"),
        ]
        assert gui.stations.stations("target") == [
            MappingStation(TARGET_AREA_OBS, TARGET_AREA_OBS, "tray"),
            MappingStation(sub_station_name("target", 1), TARGET_AREA_OBS, "tray"),
        ]


class TestTextCommand:
    """POST /api/text_command：后台执行，HTTP 立即返回。"""

    @pytest.mark.asyncio
    async def test_text_command_background(self, app, gui):
        """指令确被派发且为后台：响应返回时处理器仍挂起未完成。

        #1135 强化：旧测试只断 200+ok——路由漏掉 _spawn_background 派发或退化成
        同步 await，AsyncMock(return_value=None) 都立即返回，照旧绿。改为阻塞处理器：
        - entered/received 置位 → 指令已送达编排器（派发发生）；
        - 响应返回后 release 仍挂起 → 路由未 await 完整管线（后台语义）；
        - 路由退化成 `await` 时处理器永不返回，wait_for 5s 超时快速红（非 220s 挂死）。
        """
        import httpx

        orchestrator = MagicMock()
        gui.set_orchestrator(orchestrator)

        entered = asyncio.Event()
        release = asyncio.Event()
        received = None

        async def blocking_handler(text):
            nonlocal received
            received = text
            entered.set()
            await release.wait()

        orchestrator.handle_text_command = blocking_handler

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await asyncio.wait_for(
                ac.post("/api/text_command", json=text_command("把红色方块放到黄色托盘")),
                timeout=5,
            )

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        # 让权一拍：后台任务在下一次循环迭代才被调度（httpx ASGITransport 无超时包装）
        await asyncio.sleep(0)
        assert received == "把红色方块放到黄色托盘", "指令文本未送达编排器"
        assert entered.is_set(), "指令未被派发到编排器"
        assert not release.is_set(), "响应返回时指令已完成——路由可能退化成同步 await"
        release.set()
        await asyncio.sleep(0)

    def test_text_command_503_without_orchestrator(self, client):
        resp = client.post("/api/text_command", json=text_command("测试"))
        assert resp.status_code == 503

    @pytest.mark.asyncio
    async def test_text_command_background_error_logged(self, app, gui):
        """后台指令异常不得静默吞掉：写一条 error 日志（issue #1066）。

        端点是「请求已受理」语义（立即返回 ok），后台异常无法同步回响应；若被
        done_callback 读出即丢弃，赛事中止/语音指令失败将无迹可寻。锁定异常必须
        经既有 AgentLogger 落日志（error 经可见性策略必上浮到前端 log.entry）。
        """
        import httpx

        orchestrator = MagicMock()
        gui.set_orchestrator(orchestrator)

        async def failing_handler(text):
            raise RuntimeError("模拟后台指令失败")

        orchestrator.handle_text_command = failing_handler

        recorded: list[tuple[tuple, dict]] = []

        def _record_log(*args, **kwargs):
            recorded.append((args, kwargs))

        gui.logger.log = _record_log

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post("/api/text_command", json=text_command("把红色方块放到黄色托盘"))

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        # 让权数拍：后台任务跑完 + done_callback 调度均需事件循环迭代
        for _ in range(5):
            await asyncio.sleep(0)
        assert any(
            args[0] == "gui" and args[1] == "background_task_error" and kwargs.get("level") == "error"
            for args, kwargs in recorded
        ), "后台指令异常未写入 error 日志"


class TestAbortTask:
    """POST /api/task/abort：后台执行，异常必须写日志（issue #1066）。"""

    @pytest.mark.asyncio
    async def test_abort_background_error_logged(self, app, gui):
        """中止后台任务异常（如机器人复位失败）不得被吞掉：写 error 日志。"""
        import httpx

        orchestrator = MagicMock()
        gui.set_orchestrator(orchestrator)

        async def failing_stop():
            raise RuntimeError("模拟中止时机器人复位失败")

        orchestrator.handle_stop = failing_stop

        recorded: list[tuple[tuple, dict]] = []

        def _record_log(*args, **kwargs):
            recorded.append((args, kwargs))

        gui.logger.log = _record_log

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            resp = await ac.post("/api/task/abort")

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        # 让权数拍：后台任务跑完 + done_callback 调度均需事件循环迭代
        for _ in range(5):
            await asyncio.sleep(0)
        assert any(
            args[0] == "gui" and args[1] == "background_task_error" and kwargs.get("level") == "error"
            for args, kwargs in recorded
        ), "中止后台任务异常未写入 error 日志"


class TestCalibDetect:
    """POST /api/calibration/detect：校核页识别测试（前端传英文颜色名 + zone）。"""

    def _setup_orchestrator(self, gui):
        from embodied_agent.vision.models import BlockObject, RobotPose

        orchestrator = MagicMock()
        ctx = orchestrator.ctx
        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        ctx.robot.get_pose = AsyncMock(return_value=pose)
        block = BlockObject(x=100.0, y=-50.0, angle=5.0, color="RED", capture_pose=pose)
        ctx.vision.detect_blocks = AsyncMock(return_value=[block])
        ctx.vision.detect_trays = AsyncMock(return_value=[])
        ctx.vision.base_position = MagicMock(return_value=(0.4, 0.05))
        gui.set_orchestrator(orchestrator)
        return ctx

    def test_detect_source_zone(self, client, gui):
        ctx = self._setup_orchestrator(gui)
        resp = client.post("/api/calibration/detect", json=calib_detect("RED", zone="source"))
        assert resp.status_code == 200
        data = resp.json()
        assert len(data["objects"]) == 1
        assert data["objects"][0]["x"] == 100.0
        ctx.vision.detect_blocks.assert_awaited_once()
        call_kwargs = ctx.vision.detect_blocks.call_args
        assert call_kwargs[1]["waypoint"] == SOURCE_AREA_OBS

    def test_detect_target_zone(self, client, gui):
        ctx = self._setup_orchestrator(gui)
        resp = client.post("/api/calibration/detect", json=calib_detect("RED", zone="target"))
        assert resp.status_code == 200
        data = resp.json()
        assert data["objects"] == []
        ctx.vision.detect_trays.assert_awaited_once()
        call_kwargs = ctx.vision.detect_trays.call_args
        assert call_kwargs[1]["waypoint"] == TARGET_AREA_OBS

    def test_detect_invalid_zone_400(self, client, gui):
        self._setup_orchestrator(gui)
        resp = client.post("/api/calibration/detect", json=calib_detect("RED", zone="invalid"))
        assert resp.status_code == 400

    def test_detect_503_without_orchestrator(self, client):
        resp = client.post("/api/calibration/detect", json=calib_detect("RED", zone="source"))
        assert resp.status_code == 503


class TestZones:
    """GET /api/zones + POST /api/zones/save + POST /api/zones/goto。"""

    def test_list_zones(self, client):
        resp = client.get("/api/zones")
        assert resp.status_code == 200
        data = resp.json()
        assert "zones" in data
        keys = [z["key"] for z in data["zones"]]
        assert SOURCE_AREA_OBS in keys
        assert TARGET_AREA_OBS in keys

    def test_save_zone(self, client, gui):
        from embodied_agent.robot.waypoint import RobotPose

        orchestrator = MagicMock()
        pose = RobotPose(x=0.35, y=0.12, z=0.15, qw=1, qx=0, qy=0, qz=0)
        orchestrator.ctx.robot.get_pose = AsyncMock(return_value=pose)
        gui.set_orchestrator(orchestrator)

        resp = client.post("/api/zones/save", json=zone_goto(SOURCE_AREA_OBS))
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert gui.waypoints.get(SOURCE_AREA_OBS) is not None

    def test_save_zone_unreachable_sweep_warns(self, client, gui):
        """保存现场事故几何的标定观察位（issue #632）：响应携带可达性软警告。"""
        from embodied_agent.robot.waypoint import RobotPose

        orchestrator = MagicMock()
        pose = RobotPose(x=-0.589219, y=-0.278241, z=0.440336, qw=1, qx=0, qy=0, qz=0)
        orchestrator.ctx.robot.get_pose = AsyncMock(return_value=pose)
        gui.set_orchestrator(orchestrator)

        resp = client.post("/api/zones/save", json=zone_goto(TARGET_AREA_OBS))
        assert resp.status_code == 200
        warning = resp.json()["warning"]
        assert warning is not None
        assert "工作半径" in warning
        assert "可能超出" in warning  # anchor 为估计值，措辞保持"可能"

    def test_save_zone_reachable_no_warning(self, client, gui):
        from embodied_agent.robot.waypoint import RobotPose

        orchestrator = MagicMock()
        pose = RobotPose(x=0.30, y=-0.25, z=0.60, qw=1, qx=0, qy=0, qz=0)
        orchestrator.ctx.robot.get_pose = AsyncMock(return_value=pose)
        gui.set_orchestrator(orchestrator)

        resp = client.post("/api/zones/save", json=zone_goto(SOURCE_AREA_OBS))
        assert resp.status_code == 200
        assert resp.json()["warning"] is None

    def test_save_non_calibration_zone_skips_warning(self, client, gui):
        """非标定观察位（scene_obs）不触发扫点可达性预警。"""
        from embodied_agent.robot.waypoint import RobotPose

        orchestrator = MagicMock()
        pose = RobotPose(x=-0.75, y=-0.40, z=0.55, qw=1, qx=0, qy=0, qz=0)
        orchestrator.ctx.robot.get_pose = AsyncMock(return_value=pose)
        gui.set_orchestrator(orchestrator)

        resp = client.post("/api/zones/save", json=zone_goto(SCENE_OBS))
        assert resp.status_code == 200
        assert resp.json()["warning"] is None

    def test_goto_zone(self, client, gui):
        from embodied_agent.robot.waypoint import RobotPose

        orchestrator = MagicMock()
        manual = MagicMock()
        manual.goto_named = AsyncMock(return_value=True)
        orchestrator.ctx.motion.manual = AsyncMock(return_value=manual)
        gui.set_orchestrator(orchestrator)
        gui.waypoints.set(TARGET_AREA_OBS, RobotPose(x=0.4, y=0.2, z=0.15, qw=1, qx=0, qy=0, qz=0))
        # goto 走统一运动控制闸（issue #1062）：拍照区前往是 debug 语义操作，先激活
        gui.motion_hub.activate("debug")

        resp = client.post("/api/zones/goto", json=zone_goto(TARGET_AREA_OBS))
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        manual.goto_named.assert_awaited_once_with(TARGET_AREA_OBS)

    def test_goto_zone_not_found(self, client, gui):
        orchestrator = MagicMock()
        manual = MagicMock()
        manual.goto_named = AsyncMock(side_effect=KeyError("点位 nonexistent_obs 不存在（先在点位管理中示教保存）"))
        orchestrator.ctx.motion.manual = AsyncMock(return_value=manual)
        gui.set_orchestrator(orchestrator)
        gui.motion_hub.activate("debug")
        resp = client.post("/api/zones/goto", json=zone_goto("nonexistent_obs"))
        assert resp.status_code == 404

    def test_goto_zone_untaught_400(self, client, gui):
        """未示教拍照区点位经 goto_named 守卫抛 ValueError → 400（issue #1027/#1293）。"""
        orchestrator = MagicMock()
        manual = MagicMock()
        manual.goto_named = AsyncMock(side_effect=ValueError("点位 TARGET_AREA_OBS 未示教，请先在点位与校核页示教"))
        orchestrator.ctx.motion.manual = AsyncMock(return_value=manual)
        gui.set_orchestrator(orchestrator)
        gui.motion_hub.activate("debug")
        resp = client.post("/api/zones/goto", json=zone_goto(TARGET_AREA_OBS))
        assert resp.status_code == 400
        assert "未示教" in resp.json()["detail"]

    def test_goto_zone_without_activation_409(self, client, gui):
        """hub 空闲（无任何模块激活）时拍照区前往被拒：须先激活调试权。"""
        orchestrator = MagicMock()
        manual = MagicMock()
        manual.goto_named = AsyncMock(return_value=True)
        orchestrator.ctx.motion.manual = AsyncMock(return_value=manual)
        gui.set_orchestrator(orchestrator)

        resp = client.post("/api/zones/goto", json=zone_goto(TARGET_AREA_OBS))

        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] is None
        manual.goto_named.assert_not_awaited()

    def test_goto_zone_rejected_while_agent_holds_hub(self, client, gui):
        """任务运动在途（hub=agent）时手动 goto 被拒（issue #1062 危害链回归）。"""
        orchestrator = MagicMock()
        manual = MagicMock()
        manual.goto_named = AsyncMock(return_value=True)
        orchestrator.ctx.motion.manual = AsyncMock(return_value=manual)
        gui.set_orchestrator(orchestrator)
        gui.motion_hub.activate("agent")

        resp = client.post("/api/zones/goto", json=zone_goto(TARGET_AREA_OBS))

        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] == "agent"
        manual.goto_named.assert_not_awaited()


class TestSpeechEndpoints:
    """GET /api/speech/status + POST start/stop。"""

    def test_speech_status(self, client, gui):
        gui.speech_service.status = MagicMock(return_value={"running": False, "reachable": False})
        resp = client.get("/api/speech/status")
        assert resp.status_code == 200
        data = resp.json()
        assert "running" in data

    def test_speech_start(self, client, gui):
        gui.speech_service.start = MagicMock(return_value={"ok": True, "msg": "已启动"})
        resp = client.post("/api/speech/start")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    def test_speech_stop(self, client, gui):
        gui.speech_service.stop = MagicMock(return_value={"ok": True})
        resp = client.post("/api/speech/stop")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True

    @pytest.mark.asyncio
    async def test_speech_start_does_not_block_event_loop(self, app, gui):
        """start 同步阻塞（模拟 ≤30s 轮询）经 to_thread 卸载，事件循环不被冻结。

        #1134 假绿修复：旧断言 `heartbeats == 5` 恒真——阻塞只是把计时器回调
        推迟（计时器延迟 ≠ 丢计数），5 次心跳串行补跑照样到 5。改为排序断言：
        锁「响应返回前心跳已推进」。to_thread 卸载后事件循环空闲，start 的 0.5s
        阻塞期间心跳至少跑完一拍；阻塞留在事件循环上则响应返回前心跳零推进。
        """
        import time

        import httpx

        def slow_start():
            time.sleep(0.5)  # 模拟 start 的端口轮询阻塞
            return {"ok": True, "msg": "已启动"}

        gui.speech_service.start = slow_start

        heartbeats_before_response = 0
        response_returned = False

        async def heartbeat():
            nonlocal heartbeats_before_response
            for _ in range(5):
                await asyncio.sleep(0.1)
                if not response_returned:
                    heartbeats_before_response += 1

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:

            async def post_tracked():
                nonlocal response_returned
                resp = await ac.post("/api/speech/start")
                response_returned = True
                return resp

            resp, _ = await asyncio.gather(post_tracked(), heartbeat())

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        # 排序断言（无墙钟阈值）：to_thread 卸载则响应返回前心跳已推进 >0；
        # 阻塞留在事件循环上则 =0
        assert heartbeats_before_response > 0


class TestLogsEndpoints:
    """GET /api/logs/files + read + read_before（路由级 source 校验）。"""

    def test_list_logs_files(self, client, config, tmp_path):
        log_dir = tmp_path / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "agent_20260727.log").write_text("test\n")
        config.log_dir = str(log_dir)
        resp = client.get("/api/logs/files")
        assert resp.status_code == 200
        assert "files" in resp.json()

    def test_list_logs_invalid_source_400(self, client):
        resp = client.get("/api/logs/files?source=invalid_src")
        assert resp.status_code == 400

    def test_read_logs(self, client, config, tmp_path):
        log_dir = tmp_path / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / "agent_20260727.log").write_text(
            '{"ts":"2026-07-27T00:00:00","module":"test","event":"hi","msg":"hello"}\n'
        )
        config.log_dir = str(log_dir)
        resp = client.get("/api/logs/read?source=agent")
        assert resp.status_code == 200
        assert "entries" in resp.json()

    def test_read_logs_invalid_source_400(self, client):
        resp = client.get("/api/logs/read?source=bad")
        assert resp.status_code == 400

    def test_read_before_invalid_source_400(self, client):
        resp = client.get("/api/logs/read_before?source=bad&file=x.log&before_time=2026-01-01")
        assert resp.status_code == 400


class TestEaiBoxEnv:
    """GET/POST /api/eai_box/env（PC 侧 bridge_dist/.env 编辑）。"""

    @pytest.fixture(autouse=True)
    def _isolate_bridge_env(self, tmp_path, monkeypatch):
        # 路由读写的是入库文件 deploy/linux/bridge_dist/.env，必须隔离到临时目录；
        # frozen 实例不改字段，整体换成指向 tmp_path 的临时实例（同 test_eai_box_env.py）
        monkeypatch.setattr(
            env_file,
            "BRIDGE_ENV",
            replace(env_file.BRIDGE_ENV, env_path=tmp_path / "bridge_dist" / ".env"),
        )

    def test_get_env(self, client):
        resp = client.get("/api/eai_box/env")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert "data" in data

    def test_update_env_unknown_key_dropped(self, client):
        # EnvFileStore.validate 对白名单外 key 静默丢弃（#934 定稿语义）→ 200，
        # 且垃圾键不写入 .env（白名单过滤回归时会在此暴露并污染文件）
        resp = client.post("/api/eai_box/env", json=eai_box_env(INVALID_KEY_XYZ="val"))
        assert resp.status_code == 200
        assert resp.json() == {"ok": True}
        env_text = env_file.BRIDGE_ENV.env_path.read_text(encoding="utf-8")
        assert "INVALID_KEY_XYZ" not in env_text


class TestEaiBoxStatusRoute:
    """POST /api/eai_box/status：非 active 时区分「等待 PC 语音服务」与真异常（issue #122）。

    bridge 无重连循环，PC 语音服务不在就崩溃循环——bridge 非 active 对用户的
    真实含义是「先启动 PC 语音服务」，路由必须把这两种情况分开表达。

    探测输出以标记形式返回双服务状态；缺标记（输出被截断/替换）显式报「未返回
    状态标记」，不再对旧裸 `is-active` 输出做布尔兜底判定（issue #1067 删除兼容分支）。
    """

    def _fake_paramiko(self, monkeypatch, is_active_output: str, exit_status: int = 0):
        import paramiko

        stdout = MagicMock()
        stdout.read.return_value = is_active_output.encode()
        stdout.channel.recv_exit_status.return_value = exit_status
        stderr = MagicMock()
        stderr.read.return_value = b""
        ssh = MagicMock()
        ssh.exec_command.return_value = (None, stdout, stderr)
        monkeypatch.setattr(paramiko, "SSHClient", MagicMock(return_value=ssh))

    def test_status_waiting_pc_speech(self, client, gui, monkeypatch):
        """bridge 非 active 且 PC 语音服务未运行 → 提示依赖缺失，带 waiting_pc_speech 标记。"""
        output = (
            "__EAI_BRIDGE_ACTIVE__\ninactive\n__EAI_BRIDGE_ENABLED__\ndisabled\n"
            "__EAI_SPEECH_ACTIVE__\ninactive\n__EAI_SPEECH_ENABLED__\ndisabled\n"
        )
        self._fake_paramiko(monkeypatch, output, exit_status=3)
        gui.speech_service.is_running = MagicMock(return_value=False)
        resp = client.post("/api/eai_box/status", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is False
        assert data["waiting_pc_speech"] is True
        assert "PC 语音服务" in data["msg"]

    def test_status_abnormal_when_pc_speech_running(self, client, gui, monkeypatch):
        """bridge 非 active 但 PC 语音服务在跑 → 报未运行，不误报依赖缺失。"""
        output = (
            "__EAI_BRIDGE_ACTIVE__\ninactive\n__EAI_BRIDGE_ENABLED__\ndisabled\n"
            "__EAI_SPEECH_ACTIVE__\ninactive\n__EAI_SPEECH_ENABLED__\ndisabled\n"
        )
        self._fake_paramiko(monkeypatch, output, exit_status=3)
        gui.speech_service.is_running = MagicMock(return_value=True)
        resp = client.post("/api/eai_box/status", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is False
        assert "waiting_pc_speech" not in data
        assert data["msg"] == "未运行"

    def test_status_running(self, client, gui, monkeypatch):
        """active → 运行中，不触发 PC 语音服务检查。"""
        output = (
            "__EAI_BRIDGE_ACTIVE__\nactive\n__EAI_BRIDGE_ENABLED__\nenabled\n"
            "__EAI_SPEECH_ACTIVE__\ninactive\n__EAI_SPEECH_ENABLED__\ndisabled\n"
        )
        self._fake_paramiko(monkeypatch, output)
        gui.speech_service.is_running = MagicMock(side_effect=AssertionError("不应被调用"))
        resp = client.post("/api/eai_box/status", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is True
        assert data["msg"] == "运行中"

    def test_status_marker_missing_is_explicit_anomaly(self, client, gui, monkeypatch):
        """探测输出缺标记（被截断/替换）→ 显式报「未返回状态标记」，不静默当布尔误判。"""
        self._fake_paramiko(monkeypatch, "activating\n")
        resp = client.post("/api/eai_box/status", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is False
        assert "未返回状态标记" in data["msg"]
        assert data["detail"] == "activating"

    def test_status_returns_both_service_states(self, client, monkeypatch):
        output = (
            "__EAI_BRIDGE_ACTIVE__\ninactive\n__EAI_BRIDGE_ENABLED__\ndisabled\n"
            "__EAI_SPEECH_ACTIVE__\nactive\n__EAI_SPEECH_ENABLED__\nenabled\n"
        )
        self._fake_paramiko(monkeypatch, output)

        resp = client.post(
            "/api/eai_box/status",
            json=eai_box_request(package="speech"),
        )

        data = resp.json()
        assert data["ok"] is True
        assert data["active_package"] == "speech"
        # services 全形状在 test_inference_location 侧双重锁定，本文件窄化为关心字段
        assert data["services"]["speech"]["active"] is True
        assert data["services"]["bridge"]["active"] is False

    def test_status_rejects_dual_active_conflict(self, client, monkeypatch):
        output = (
            "__EAI_BRIDGE_ACTIVE__\nactive\n__EAI_BRIDGE_ENABLED__\nenabled\n"
            "__EAI_SPEECH_ACTIVE__\nactive\n__EAI_SPEECH_ENABLED__\nenabled\n"
        )
        self._fake_paramiko(monkeypatch, output)

        resp = client.post(
            "/api/eai_box/status",
            json=eai_box_request(package="speech"),
        )

        data = resp.json()
        assert data["ok"] is False
        assert data["service_conflict"] is True
        assert data["active_package"] == "conflict"


class TestEaiBoxTestPortScan:
    """POST /api/eai_box/test：连接成功后扫盒子监听端口附空闲建议（#1888，仅提示不改配置）。

    测试连接（echo ok）是主结论；端口扫描是其后的附加动作——扫描失败/输出无效
    不翻转连接结论（ok 仍 true，msg 注明），连接失败则不发起扫描。
    """

    @staticmethod
    def _fake_ssh(echo, scan, calls: list[str]):
        """按命令分派的 fake ssh：echo 测连接 / ss 扫监听；值为返回值或抛出的异常。"""

        async def fake(ip, user, password, command, timeout=10.0):
            calls.append(command)
            if command == "echo ok":
                value = echo
            elif command.startswith("ss "):
                value = scan
            else:
                raise AssertionError(f"未预期的 SSH 命令: {command}")
            if isinstance(value, Exception):
                raise value
            return value

        return fake

    @staticmethod
    def _client(gui, config, make_app, echo, scan, calls: list[str]):
        from fastapi.testclient import TestClient

        return TestClient(make_app(gui, config, ssh=TestEaiBoxTestPortScan._fake_ssh(echo, scan, calls)))

    @staticmethod
    def _ss(*ports: int) -> str:
        """拼一段 ss -ltn 风格的 LISTEN 行（0.0.0.0:<port>）。"""
        return "\n".join(f"LISTEN 0 4096 0.0.0.0:{port} 0.0.0.0:*" for port in ports)

    def test_connection_failure_skips_scan(self, gui, config, make_app):
        calls: list[str] = []
        client = self._client(gui, config, make_app, (False, "auth failed"), AssertionError("不应扫描"), calls)
        resp = client.post("/api/eai_box/test", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is False
        assert "连接失败" in data["msg"]
        assert data["suggested_port"] is None
        assert calls == ["echo ok"]

    def test_connection_exception_reported(self, gui, config, make_app):
        calls: list[str] = []
        client = self._client(gui, config, make_app, RuntimeError("boom"), AssertionError("不应扫描"), calls)
        resp = client.post("/api/eai_box/test", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is False
        assert "连接失败: boom" in data["msg"]
        assert calls == ["echo ok"]

    def test_idle_port_reported_when_9765_free(self, gui, config, make_app):
        calls: list[str] = []
        client = self._client(gui, config, make_app, (True, "ok"), (True, self._ss(22, 8081)), calls)
        resp = client.post("/api/eai_box/test", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is True
        assert data["suggested_port"] == SPEECH_HTTP_PORT
        assert str(SPEECH_HTTP_PORT) in data["msg"]
        assert "空闲" in data["msg"]
        assert calls[0] == "echo ok"
        assert calls[1].startswith("ss ")

    def test_alternative_when_9765_listened(self, gui, config, make_app):
        """9765 被监听 → 给近邻首个空闲端口，文案带「仅提示，不会自动修改配置」。"""
        calls: list[str] = []
        client = self._client(gui, config, make_app, (True, "ok"), (True, self._ss(22, SPEECH_HTTP_PORT)), calls)
        resp = client.post("/api/eai_box/test", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is True
        assert data["suggested_port"] == SPEECH_HTTP_PORT + 1
        assert "可作备选" in data["msg"]
        assert "仅提示，不会自动修改配置" in data["msg"]

    def test_none_when_neighborhood_full(self, gui, config, make_app):
        """9765 起 20 个近邻全被监听 → 无建议（suggested_port=null），如实说明。"""
        calls: list[str] = []
        busy = set(range(SPEECH_HTTP_PORT, SPEECH_HTTP_PORT + 21))
        client = self._client(gui, config, make_app, (True, "ok"), (True, self._ss(22, *busy)), calls)
        resp = client.post("/api/eai_box/test", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is True
        assert data["suggested_port"] is None
        assert "近邻端口无空闲" in data["msg"]

    def test_scan_failure_keeps_connection_ok(self, gui, config, make_app):
        calls: list[str] = []
        client = self._client(gui, config, make_app, (True, "ok"), (False, "ss: not found"), calls)
        resp = client.post("/api/eai_box/test", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is True
        assert "端口扫描失败" in data["msg"]
        assert data["suggested_port"] is None

    def test_scan_exception_keeps_connection_ok(self, gui, config, make_app):
        calls: list[str] = []
        client = self._client(gui, config, make_app, (True, "ok"), RuntimeError("网络中断"), calls)
        resp = client.post("/api/eai_box/test", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is True
        assert "端口扫描失败: 网络中断" in data["msg"]
        assert data["suggested_port"] is None

    def test_empty_scan_output_reported(self, gui, config, make_app):
        """扫描输出解析不出任何端口 → 显式报「无有效结果」，不静默当全空闲。"""
        calls: list[str] = []
        client = self._client(gui, config, make_app, (True, "ok"), (True, ""), calls)
        resp = client.post("/api/eai_box/test", json=eai_box_request())
        data = resp.json()
        assert data["ok"] is True
        assert "无有效结果" in data["msg"]
        assert data["suggested_port"] is None


class TestParseListeningPorts:
    """parse_listening_ports：ss -H -ltn 输出 → 监听端口集合（#1888）。"""

    def test_parses_ipv4_ipv6_and_skips_junk(self):
        output = (
            "LISTEN 0 4096 0.0.0.0:9765 0.0.0.0:*\n"
            "LISTEN 0 4096 127.0.0.1:8081 0.0.0.0:*\n"
            "LISTEN 0 4096 [::]:9000 [::]:*\n"
            "LISTEN 0 4096 :::9001 :::*\n"
            "only three fields here\n"
            "LISTEN 0 4096 abc:def 0.0.0.0:*"
        )
        assert parse_listening_ports(output) == {9765, 8081, 9000, 9001}

    def test_empty_output_gives_empty_set(self):
        assert parse_listening_ports("") == set()
