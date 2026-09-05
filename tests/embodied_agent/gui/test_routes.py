# SPDX-License-Identifier: Apache-2.0
"""GUI REST API 路由测试（/api/status、/api/config、点位 CRUD、/api/text_command）。"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from embodied_agent.agent.observation.sites import sub_site_name, sub_site_note
from embodied_agent.gui.ops import env_file
from robot_protocol.waypoint_names import (
    HOME,
    SCENE_OBS,
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TARGET_CARRY_OBS,
)

# payloads.py 同目录导入（issue #595，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import (  # noqa: E402
    calib_detect,
    config_body,
    eai_box_env,
    eai_box_request,
    sub_site,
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
        resp = client.post("/api/config", json=config_body(vision_capture_backend="mvs"))
        assert resp.status_code == 200
        assert resp.json()["restart_required"] == ["vision_capture_backend"]

    def test_no_restart_when_value_unchanged(self, client, config):
        """原样保存（值未变）不触发热应用也不报重启。"""
        resp = client.post("/api/config", json=config_body(vision_capture_backend=config.vision_capture_backend))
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

    def test_delete_sub_site_referenced_waypoint_returns_400(self, client, gui):
        """被观察点配置引用的子观察位：禁止经通用 DELETE 删除（子点位引用保护）。"""
        resp = client.post("/api/observation-sites/sub", json=sub_site("source_main"))
        assert resp.status_code == 200
        name = resp.json()["name"]

        resp = client.delete(f"/api/waypoints/{name}")

        assert resp.status_code == 400
        assert "观察点" in resp.json()["detail"]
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


class TestObservationSites:
    """任务二观察点 API（sites 口径，#1333）：GET 结构 / POST sub 自动命名 / DELETE sub 联动移除。"""

    def test_get_observation_sites_structure(self, client):
        resp = client.get("/api/observation-sites")
        assert resp.status_code == 200
        data = resp.json()
        by_id = {site["site_id"]: site for site in data["sites"]}
        # 默认文档契约：#1398 增加目标侧持块观察位（主位 + 候选位）
        assert set(by_id) == {
            "source_main",
            "target_main",
            "target_carry",
            "target_carry_alt1",
            "target_carry_alt2",
            "task_card",
        }
        source = by_id["source_main"]
        assert source["label"] == "物块区主观察位"
        assert source["waypoint"] == SOURCE_AREA_OBS
        assert source["candidate_roles"] == ["block_area"]
        assert source["enabled"] is True
        assert source["taught"] is False
        assert source["base_site_id"] is None
        target = by_id["target_main"]
        assert target["waypoint"] == TARGET_AREA_OBS
        assert target["candidate_roles"] == ["tray_area"]
        carry = by_id["target_carry"]
        assert carry["waypoint"] == TARGET_CARRY_OBS
        assert carry["candidate_roles"] == ["target_carry"]
        assert carry["base_site_id"] is None
        task_card = by_id["task_card"]
        assert task_card["waypoint"] == "task_card_obs"
        assert task_card["candidate_roles"] == ["task_card_1", "task_card_2"]

    def test_add_sub_site_auto_names_and_persists(self, client, gui):
        resp = client.post("/api/observation-sites/sub", json=sub_site("source_main"))
        assert resp.status_code == 200
        data = resp.json()
        assert data == {"ok": True, "name": sub_site_name("source", 1), "note": sub_site_note("source", 1)}
        assert sub_site_name("source", 1) in gui.waypoints.list_all()
        assert gui.sites.sub_waypoints() == [sub_site_name("source", 1)]

    def test_add_second_sub_site_increments_counter(self, client):
        client.post("/api/observation-sites/sub", json=sub_site("source_main"))
        resp = client.post("/api/observation-sites/sub", json=sub_site("source_main"))
        assert resp.status_code == 200
        assert resp.json()["name"] == sub_site_name("source", 2)

    def test_add_sub_site_invalid_base_400(self, client):
        resp = client.post("/api/observation-sites/sub", json=sub_site("bogus"))
        assert resp.status_code == 400

    def test_remove_sub_site_removes_config_and_waypoint(self, client, gui):
        client.post("/api/observation-sites/sub", json=sub_site("target_main"))
        resp = client.delete(f"/api/observation-sites/sub/{sub_site_name('target', 1)}")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert sub_site_name("target", 1) not in gui.waypoints.list_all()
        assert gui.sites.sub_waypoints() == []

    def test_remove_sub_site_missing_404(self, client):
        resp = client.delete("/api/observation-sites/sub/ghost")
        assert resp.status_code == 404

    def test_add_sub_site_skips_user_waypoint_collision(self, client, gui):
        """自动命名并入 waypoints 存量：已有用户自建首个源区子位名时顺延为下一个编号，
        不静默复用其既有 note/坐标（issue #550 评审发现 3）。"""
        gui.waypoints.create(sub_site_name("source", 1), "用户自建位")
        resp = client.post("/api/observation-sites/sub", json=sub_site("source_main"))
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "name": sub_site_name("source", 2), "note": sub_site_note("source", 2)}
        # 用户自建点位未被引用/覆盖，note 保持不变
        assert gui.waypoints.list_all()[sub_site_name("source", 1)]["note"] == "用户自建位"
        assert gui.sites.sub_waypoints() == [sub_site_name("source", 2)]

    def test_sites_for_role_filters_and_orders_from_real_store(self, client, gui):
        """真实 ObservationSiteStore.sites_for(role) 的过滤排序（user story 13）：
        enabled 过滤 + priority 升序 + 同 priority 保持文件序。"""
        client.post("/api/observation-sites/sub", json=sub_site("source_main"))
        client.post("/api/observation-sites/sub", json=sub_site("source_main"))
        client.post("/api/observation-sites/sub", json=sub_site("target_main"))

        block_sites = gui.sites.sites_for("block_area")
        assert [site.waypoint for site in block_sites] == [
            SOURCE_AREA_OBS,
            sub_site_name("source", 1),
            sub_site_name("source", 2),
        ]
        tray_sites = gui.sites.sites_for("tray_area")
        assert [site.waypoint for site in tray_sites] == [TARGET_AREA_OBS, sub_site_name("target", 1)]
        assert gui.sites.sites_for("task_card_1")[0].site_id == "task_card"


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
        from types import SimpleNamespace

        from embodied_agent.vision.models import BlockObject, RobotPose

        orchestrator = MagicMock()
        ctx = orchestrator.ctx
        pose = RobotPose(x=0.3, y=0.1, z=0.15, qw=1, qx=0, qy=0, qz=0)
        ctx.robot.get_pose = AsyncMock(return_value=pose)
        block = BlockObject(x=100.0, y=-50.0, angle=5.0, color="RED", capture_pose=pose)
        # 检测后端唯一 = OpenCV（#1333）：端点恒走带证据接口（objects↔detections 1:1）
        from embodied_agent.vision.models import ColorCandidate

        detection = ColorCandidate(
            color="RED", center_px=(1000.0, 500.0), corners_px=(), area_px=900.0, angle_deg=None, quality=None
        )
        ctx.vision.detect_blocks_with_evidence = AsyncMock(
            return_value=SimpleNamespace(
                objects=[block], detections=[detection], image_path="data/images/00_detect.jpeg"
            )
        )
        ctx.vision.detect_trays_with_evidence = AsyncMock(
            return_value=SimpleNamespace(objects=[], detections=[], image_path="data/images/00_detect.jpeg")
        )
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
        ctx.vision.detect_blocks_with_evidence.assert_awaited_once()
        call_kwargs = ctx.vision.detect_blocks_with_evidence.call_args
        assert call_kwargs[1]["waypoint"] == SOURCE_AREA_OBS

    def test_detect_target_zone(self, client, gui):
        ctx = self._setup_orchestrator(gui)
        resp = client.post("/api/calibration/detect", json=calib_detect("RED", zone="target"))
        assert resp.status_code == 200
        data = resp.json()
        assert data["objects"] == []
        ctx.vision.detect_trays_with_evidence.assert_awaited_once()
        call_kwargs = ctx.vision.detect_trays_with_evidence.call_args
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
