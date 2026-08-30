# SPDX-License-Identifier: Apache-2.0
"""统一运动控制端点测试（/api/motion/*，issue #667 期 4，4c 终态）。

HTTP 接缝：真实 GuiServer（真 hub 单例）+ TestClient；motion manager 与
会话服务用 AsyncMock/MagicMock 替身（只伪造 I/O 边界；会话 jog 的步骤级
放行守卫等业务行为在 test_tool_session / test_plane_session /
test_placement_session 锁，此处只锁端点分派与错误翻译）。请求体一律经
payloads 工厂。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from embodied_agent.calibration.placement.session import PlacementCorrectionError
from embodied_agent.calibration.plane.session import PlaneCalibrationError
from embodied_agent.calibration.tool.session import ToolCalibrationError
from embodied_agent.calibration.verticality.session import VerticalityCalibrationError
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.motion_control import create_motion_control_router
from embodied_agent.gui.server import GuiServer

# payloads.py 同目录导入（issue #595，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import motion_jog, motion_module  # noqa: E402

# 哨兵：区分"未传 motion"（构造默认替身）与显式 motion=None（测试未注入形态）
_UNSET = object()


def _make_session_service(result=None):
    """会话服务替身：jog 为 AsyncMock（默认成功回 {ok, phase}）。"""
    service = MagicMock()
    service.jog = AsyncMock(return_value=result if result is not None else {"ok": True, "phase": "anchor"})
    return service


@pytest.fixture
def motion_client(tmp_path, make_client):
    """真 GuiServer（真 hub）+ MotionManager/会话服务替身（显式传 None = 未注入形态）。

    HTTP 容器装配走 conftest make_client 工厂（issue #683）。
    """

    def _make(*, motion=_UNSET, tool=_UNSET, plane=_UNSET, placement=_UNSET, verticality=_UNSET):
        config = AppConfig(
            _env_file=None,
            image_dir=str(tmp_path / "images"),
            waypoint_file=str(tmp_path / "waypoints.json"),
        )
        gui = GuiServer(config)
        if motion is _UNSET:
            manual = MagicMock()
            manual.move_relative = AsyncMock(return_value=True)
            manual.rotate_relative = AsyncMock(return_value=True)
            motion = MagicMock()
            motion.manual = AsyncMock(return_value=manual)
        if tool is _UNSET:
            tool = _make_session_service(result={"ok": True, "stage": "tip"})
        if plane is _UNSET:
            plane = _make_session_service(result={"ok": True, "phase": "slot"})
        if placement is _UNSET:
            placement = _make_session_service(result={"ok": True, "stage": "manual"})
        if verticality is _UNSET:
            verticality = _make_session_service(result={"ok": True, "stage": "jogging"})
        # 生产经 api/router.py 组合（外层 prefix="/api"），测试同样补前缀
        http = make_client(
            create_motion_control_router(
                gui,
                motion=motion,
                tool_service=tool,
                plane_service=plane,
                placement_service=placement,
                verticality_service=verticality,
            ),
            prefix="/api",
        )
        return http, gui, motion

    return _make


class TestActiveEndpoint:
    """GET /api/motion/active：当前激活模块 ID。"""

    def test_active_is_null_when_idle(self, motion_client):
        client, _, _ = motion_client()
        resp = client.get("/api/motion/active")
        assert resp.status_code == 200
        assert resp.json() == {"active": None}

    def test_step_options_serve_backend_constants(self, motion_client):
        """GET /api/motion/step-options 单源锁（issue #704）：档位表逐值等于生产
        会话常量（placement TRANSLATION_STEPS_MM / 两会话 ROTATION_STEPS_DEG）——
        前端下拉数据源与后端 jog 精确匹配口径由同一份常量派生，改档只动常量。"""
        from embodied_agent.calibration.placement.session import (
            ROTATION_STEPS_DEG as PLACEMENT_ROT,
        )
        from embodied_agent.calibration.placement.session import (
            TRANSLATION_STEPS_MM,
        )
        from embodied_agent.calibration.verticality.session import (
            ROTATION_STEPS_DEG as VERTICALITY_ROT,
        )

        client, _, _ = motion_client()
        resp = client.get("/api/motion/step-options")
        assert resp.status_code == 200
        assert resp.json() == {
            "placement": {
                "translation": list(TRANSLATION_STEPS_MM),
                "rotation": list(PLACEMENT_ROT),
            },
            "verticality": {"rotation": list(VERTICALITY_ROT)},
        }

    def test_active_reflects_session_activation(self, motion_client):
        # 会话服务 activate 直调（4c 终态）：/motion/active 立即可见会话占用者
        client, gui, _ = motion_client()
        gui.motion_hub.activate("homography")
        assert client.get("/api/motion/active").json() == {"active": "homography"}


class TestActivateEndpoint:
    """POST /api/motion/activate：幂等激活；冲突 409 带 active；force 接管。"""

    def test_activate_then_idempotent_reactivate(self, motion_client):
        client, _, _ = motion_client()
        for _ in range(2):
            resp = client.post("/api/motion/activate", json=motion_module("debug"))
            assert resp.status_code == 200
            assert resp.json() == {"ok": True, "active": "debug"}

    def test_activate_conflict_returns_409_with_active(self, motion_client):
        client, gui, _ = motion_client()
        gui.motion_hub.activate("homography")  # 标定会话占用
        resp = client.post("/api/motion/activate", json=motion_module("debug"))
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert detail["active"] == "homography"
        assert "homography" in detail["message"]

    def test_activate_unknown_module_400(self, motion_client):
        client, _, _ = motion_client()
        resp = client.post("/api/motion/activate", json=motion_module("nonexistent"))
        assert resp.status_code == 400

    def test_force_takeover_rejected_for_non_debug_module_403(self, motion_client):
        """防误抢会话的服务端兜底：force 仅对 debug 开放，其余模块 403 且不改变持有者。"""
        client, gui, _ = motion_client()
        gui.motion_hub.activate("homography")
        resp = client.post("/api/motion/activate", json=motion_module("agent", force=True))
        assert resp.status_code == 403
        assert "仅对 debug" in resp.json()["detail"]
        assert gui.motion_hub.active == "homography"  # 未被抢

    def test_force_takeover_preempts_and_logs_audit(self, motion_client):
        client, gui, _ = motion_client()
        gui.motion_hub.activate("homography")
        gui.logger = MagicMock()  # 公开属性替换为 spy：断言审计日志落盘调用
        resp = client.post("/api/motion/activate", json=motion_module("debug", force=True))
        assert resp.status_code == 200
        assert resp.json()["active"] == "debug"
        assert gui.motion_hub.active == "debug"
        # 强制接管写审计日志（安全操作留痕）
        gui.logger.log.assert_called_once()
        module, action, data = gui.logger.log.call_args.args
        assert (module, action) == ("motion_hub", "force_takeover")
        assert "homography" in data and "debug" in data


class TestDeactivateEndpoint:
    """POST /api/motion/deactivate：仅持有者释放。"""

    def test_deactivate_by_holder(self, motion_client):
        client, _, _ = motion_client()
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/deactivate", json=motion_module("debug"))
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "active": None}

    def test_deactivate_by_non_holder_is_noop(self, motion_client):
        client, gui, _ = motion_client()
        gui.motion_hub.activate("homography")
        resp = client.post("/api/motion/deactivate", json=motion_module("debug"))
        assert resp.status_code == 200
        assert resp.json()["active"] == "homography"  # 未被误释放


class TestJogEndpoint:
    """POST /api/motion/jog：入口闸 + 4a 仅 debug 接入。"""

    def test_jog_without_activation_409_active_null(self, motion_client):
        client, _, _ = motion_client()
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] is None

    def test_jog_when_other_module_active_409_with_active(self, motion_client):
        client, gui, _ = motion_client()
        gui.motion_hub.activate("homography")
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] == "homography"

    def test_jog_module_without_jog_semantics_400(self, motion_client):
        """compensation 会话为全自动抓放编排，无人工点动语义，不在接入词表。"""
        client, _, _ = motion_client()
        client.post("/api/motion/activate", json=motion_module("compensation"))
        resp = client.post("/api/motion/jog", json=motion_jog("compensation", "x", 1))
        assert resp.status_code == 400
        assert "无统一点动通道" in resp.json()["detail"]

    def test_jog_unknown_module_without_activation_409_before_400(self, motion_client):
        """顺序边界：入口闸先于接入检查——未激活的未知模块得到 409（active=null）而非 400。"""
        client, _, _ = motion_client()
        resp = client.post("/api/motion/jog", json=motion_jog("compensation", "x", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] is None

    def test_jog_translation_calls_manual_move_relative(self, motion_client):
        client, _, motion = motion_client()
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 1, translation_step_mm=20))
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["moved"] == pytest.approx({"dx": 0.02, "dy": 0.0, "dz": 0.0})  # 20mm -> m；键名与旧 debug 端点一致
        motion.manual.return_value.move_relative.assert_awaited_once_with(0.02, 0.0, 0.0)

    def test_jog_rotation_calls_manual_rotate_relative(self, motion_client):
        client, _, motion = motion_client()
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "yaw", -1, rotation_step_deg=10))
        assert resp.status_code == 200
        motion.manual.return_value.rotate_relative.assert_awaited_once_with(0.0, 0.0, pytest.approx(-math.radians(10)))

    def test_jog_invalid_direction_400(self, motion_client):
        client, _, _ = motion_client()
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 2))
        assert resp.status_code == 400

    def test_jog_invalid_axis_400(self, motion_client):
        client, _, _ = motion_client()
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "foo", 1))
        assert resp.status_code == 400

    def test_jog_soft_limit_value_error_400(self, motion_client):
        client, _, motion = motion_client()
        motion.manual.return_value.move_relative = AsyncMock(side_effect=ValueError("越界：Z 低于下限"))
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "z", -1))
        assert resp.status_code == 400

    def test_jog_without_motion_manager_503(self, motion_client):
        client, _, _ = motion_client(motion=None)
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 1))
        assert resp.status_code == 503


class TestJogSessionDispatch:
    """POST /api/motion/jog 会话模块分派（issue #667 期 4b/4c；#735：tool 接入）。

    hub.require 入口闸 → dispatch 到组合根注入的会话服务公开 jog 方法；步骤级
    放行守卫等业务行为留在服务（test_plane_session / test_tool_session /
    test_placement_session 锁），端点只锁分派正确性与错误翻译不吞不重写。
    homography 无人工点动语义（#735 会话内 jog 随 tip 步退役），不在接入词表。
    """

    def test_tool_jog_dispatches_to_session_service(self, motion_client):
        """tool 会话（杯尖双触贴合修正，仅平移）：dispatch 传 axis/direction/translation_step_mm。"""
        tool = _make_session_service(result={"ok": True, "stage": "tip"})
        client, gui, motion = motion_client(tool=tool)
        gui.motion_hub.activate("tool")  # 会话 start 经兼容面持 hub
        resp = client.post("/api/motion/jog", json=motion_jog("tool", "z", -1, translation_step_mm=2))
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["module"] == "tool"
        assert data["stage"] == "tip"  # 会话视图字段透传（前端语义连续）
        tool.jog.assert_awaited_once_with(axis="z", direction=-1, translation_step_mm=2)
        motion.manual.assert_not_awaited()  # 会话模块不碰 debug 的 ManualMotion 通道

    def test_plane_jog_dispatches_to_session_service(self, motion_client):
        plane = _make_session_service(result={"ok": True, "phase": "slot"})
        client, gui, motion = motion_client(plane=plane)
        gui.motion_hub.activate("plane")
        resp = client.post("/api/motion/jog", json=motion_jog("plane", "x", 1, translation_step_mm=5))
        assert resp.status_code == 200
        data = resp.json()
        assert data["module"] == "plane"
        assert data["phase"] == "slot"
        plane.jog.assert_awaited_once_with(axis="x", direction=1, translation_step_mm=5)
        motion.manual.assert_not_awaited()

    def test_session_jog_without_activation_409_active_null(self, motion_client):
        client, _, _ = motion_client()
        resp = client.post("/api/motion/jog", json=motion_jog("tool", "z", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] is None

    def test_session_jog_when_other_module_active_409_with_active(self, motion_client):
        client, gui, _ = motion_client()
        gui.motion_hub.activate("debug")
        resp = client.post("/api/motion/jog", json=motion_jog("tool", "z", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] == "debug"

    def test_tool_guard_error_translated_verbatim(self, motion_client):
        """步骤级放行守卫（服务内，如仅 tip 阶段可点动）错误透传为服务声明的状态码与 detail。"""
        tool = _make_session_service()
        tool.jog = AsyncMock(side_effect=ToolCalibrationError("当前步骤禁止点动：仅杯尖双触（tip）阶段可点动修正"))
        client, gui, _ = motion_client(tool=tool)
        gui.motion_hub.activate("tool")
        resp = client.post("/api/motion/jog", json=motion_jog("tool", "z", -1))
        assert resp.status_code == 400
        assert "仅杯尖双触（tip）阶段" in resp.json()["detail"]

    def test_session_conflict_error_keeps_service_status_code(self, motion_client):
        """服务声明的非常规状态码（如运动会话未建立 409）不被端点改写。"""
        plane = _make_session_service()
        plane.jog = AsyncMock(side_effect=PlaneCalibrationError("运动会话未建立", status_code=409))
        client, gui, _ = motion_client(plane=plane)
        gui.motion_hub.activate("plane")
        resp = client.post("/api/motion/jog", json=motion_jog("plane", "z", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"] == "运动会话未建立"

    def test_session_service_not_injected_503(self, motion_client):
        client, gui, _ = motion_client(tool=None, plane=None, placement=None, verticality=None)
        gui.motion_hub.activate("tool")
        resp = client.post("/api/motion/jog", json=motion_jog("tool", "z", 1))
        assert resp.status_code == 503
        assert "会话服务未注入" in resp.json()["detail"]


class TestJogPlacementVerticalityDispatch:
    """POST /api/motion/jog 期 4c 接入：placement（双步长）/verticality（仅旋转步长）。

    各会话服务 jog 签名的步长参数面不同，端点按模块分派传参——此处锁分派
    正确性（传参面）与错误翻译；30mm/15°（placement）与 45°（verticality）
    硬边界守卫在 test_placement_session / test_verticality 锁。
    """

    def test_placement_jog_dispatches_with_both_steps(self, motion_client):
        placement = _make_session_service()
        client, gui, motion = motion_client(placement=placement)
        gui.motion_hub.activate("placement")
        resp = client.post(
            "/api/motion/jog",
            json=motion_jog("placement", "roll", -1, translation_step_mm=2, rotation_step_deg=0.5),
        )
        assert resp.status_code == 200
        assert resp.json()["module"] == "placement"
        placement.jog.assert_awaited_once_with(axis="roll", direction=-1, translation_step_mm=2, rotation_step_deg=0.5)
        motion.manual.assert_not_awaited()

    def test_verticality_jog_dispatches_rotation_only(self, motion_client):
        verticality = _make_session_service()
        client, gui, motion = motion_client(verticality=verticality)
        gui.motion_hub.activate("verticality")
        resp = client.post(
            "/api/motion/jog",
            json=motion_jog("verticality", "pitch", 1, rotation_step_deg=1),
        )
        assert resp.status_code == 200
        assert resp.json()["module"] == "verticality"
        # verticality 服务签名只收旋转步长（不平移）：分派不得多传未知参数
        verticality.jog.assert_awaited_once_with(axis="pitch", direction=1, rotation_step_deg=1)
        motion.manual.assert_not_awaited()

    def test_placement_boundary_error_translated_verbatim(self, motion_client):
        placement = _make_session_service()
        placement.jog = AsyncMock(
            side_effect=PlacementCorrectionError("拟执行点动超过 30mm/15° 会话硬边界", status_code=409)
        )
        client, gui, _ = motion_client(placement=placement)
        gui.motion_hub.activate("placement")
        resp = client.post("/api/motion/jog", json=motion_jog("placement", "x", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"] == "拟执行点动超过 30mm/15° 会话硬边界"

    def test_verticality_wrong_stage_error_keeps_status_code(self, motion_client):
        verticality = _make_session_service()
        verticality.jog = AsyncMock(side_effect=VerticalityCalibrationError("当前会话不在点动阶段", status_code=409))
        client, gui, _ = motion_client(verticality=verticality)
        gui.motion_hub.activate("verticality")
        resp = client.post("/api/motion/jog", json=motion_jog("verticality", "yaw", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"] == "当前会话不在点动阶段"


class TestDebugHeartbeat:
    """GET /motion/active 兼作 debug 心跳（issue #667 期 4c 断线自动释放）。

    心跳必须带身份（期 4c 评审修复）：`?holder=<module>` 声明轮询者模块，
    仅轮询者 = debug 且 debug 为当前持有者时续租——其他模块与无参数调用
    只读不续，杜绝任意页面轮询给 debug 跨页续命（切页后 10s 超时释放）。
    时间维度（租约超时释放）在 test_motion_hub 的可控时钟下锁定；此处锁
    端点接线。
    """

    def test_holder_poll_refreshes_debug_lease(self, motion_client):
        client, gui, _ = motion_client()
        client.post("/api/motion/activate", json=motion_module("debug"))
        hub = gui.motion_hub
        before = hub._debug_heartbeat_at  # noqa: SLF001 - 接线锁：轮询必须续租（无公开读取器）
        client.get("/api/motion/active?holder=debug")
        assert hub._debug_heartbeat_at > before

    def test_other_module_poll_does_not_renew_debug_lease(self, motion_client):
        """他人模块面板的轮询只读不续：debug 持有期间 homography 页轮询不续租，
        切页后 debug 租约 10s 超时自然释放（4a 登记「断线/切页自动释放」语义）。"""
        client, gui, _ = motion_client()
        client.post("/api/motion/activate", json=motion_module("debug"))
        hub = gui.motion_hub
        before = hub._debug_heartbeat_at  # noqa: SLF001 - 接线锁（同上）
        client.get("/api/motion/active?holder=homography")
        assert hub._debug_heartbeat_at == before  # 未续租
        assert hub.active == "debug"  # 只读不影响持有

    def test_poll_without_holder_does_not_renew(self, motion_client):
        """无参数调用只读（单一语义：读就是读，续租必须显式带身份）。"""
        client, gui, _ = motion_client()
        client.post("/api/motion/activate", json=motion_module("debug"))
        hub = gui.motion_hub
        before = hub._debug_heartbeat_at  # noqa: SLF001 - 接线锁（同上）
        resp = client.get("/api/motion/active")
        assert resp.json() == {"active": "debug"}
        assert hub._debug_heartbeat_at == before

    def test_debug_holder_poll_when_other_module_active_does_not_renew(self, motion_client):
        """holder=debug 但持有者是会话模块：不续（heartbeat 只对 debug 持有定义）。"""
        client, gui, _ = motion_client()
        gui.motion_hub.activate("homography")
        hub = gui.motion_hub
        client.get("/api/motion/active?holder=debug")
        assert hub.active == "homography"  # 会话模块无租约语义，轮询不改变其持有
