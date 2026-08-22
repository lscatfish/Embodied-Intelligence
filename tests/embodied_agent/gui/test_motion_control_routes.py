"""统一运动控制端点测试（/api/motion/*，issue #667 期 4a/4b）。

HTTP 接缝：真实 GuiServer（真 hub 单例）+ TestClient；motion manager 与
标定会话服务用 AsyncMock/MagicMock 替身（只伪造 I/O 边界；会话 jog 的
步骤级放行守卫等业务行为在 test_homography_sweep / test_plane_session 锁，
此处只锁端点分派与错误翻译）。请求体一律经 payloads 工厂。
"""

from __future__ import annotations

import math
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from embodied_agent.calibration.homography_sweep import HomographySessionError
from embodied_agent.calibration.plane_session import PlaneCalibrationError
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


def _make_client(tmp_path, *, motion=_UNSET, homography=_UNSET, plane=_UNSET):
    """真 GuiServer（真 hub）+ MotionManager/会话服务替身（显式传 None = 未注入形态）。"""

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
    if homography is _UNSET:
        homography = _make_session_service()
    if plane is _UNSET:
        plane = _make_session_service(result={"ok": True, "phase": "slot"})
    app = FastAPI()
    # 生产经 api/router.py 组合（外层 prefix="/api"），测试同样补前缀
    app.include_router(
        create_motion_control_router(gui, motion=motion, homography_service=homography, plane_service=plane),
        prefix="/api",
    )
    return TestClient(app), gui, motion


class TestActiveEndpoint:
    """GET /api/motion/active：当前激活模块 ID。"""

    def test_active_is_null_when_idle(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        resp = client.get("/api/motion/active")
        assert resp.status_code == 200
        assert resp.json() == {"active": None}

    def test_active_reflects_compat_surface_acquire(self, tmp_path):
        # 会话经兼容面 acquire（共存方式 A）：/motion/active 立即可见会话占用者
        client, gui, _ = _make_client(tmp_path)
        gui.motion_hub.acquire("homography")
        assert client.get("/api/motion/active").json() == {"active": "homography"}


class TestActivateEndpoint:
    """POST /api/motion/activate：幂等激活；冲突 409 带 active；force 接管。"""

    def test_activate_then_idempotent_reactivate(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        for _ in range(2):
            resp = client.post("/api/motion/activate", json=motion_module("debug"))
            assert resp.status_code == 200
            assert resp.json() == {"ok": True, "active": "debug"}

    def test_activate_conflict_returns_409_with_active(self, tmp_path):
        client, gui, _ = _make_client(tmp_path)
        gui.motion_hub.acquire("homography")  # 标定会话经兼容面占用
        resp = client.post("/api/motion/activate", json=motion_module("debug"))
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert detail["active"] == "homography"
        assert "homography" in detail["message"]

    def test_activate_unknown_module_400(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        resp = client.post("/api/motion/activate", json=motion_module("nonexistent"))
        assert resp.status_code == 400

    def test_force_takeover_rejected_for_non_debug_module_403(self, tmp_path):
        """防误抢会话的服务端兜底：force 仅对 debug 开放，其余模块 403 且不改变持有者。"""
        client, gui, _ = _make_client(tmp_path)
        gui.motion_hub.acquire("homography")
        resp = client.post("/api/motion/activate", json=motion_module("agent", force=True))
        assert resp.status_code == 403
        assert "仅对 debug" in resp.json()["detail"]
        assert gui.motion_hub.active == "homography"  # 未被抢

    def test_force_takeover_preempts_and_logs_audit(self, tmp_path):
        client, gui, _ = _make_client(tmp_path)
        gui.motion_hub.acquire("homography")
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

    def test_deactivate_by_holder(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/deactivate", json=motion_module("debug"))
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "active": None}

    def test_deactivate_by_non_holder_is_noop(self, tmp_path):
        client, gui, _ = _make_client(tmp_path)
        gui.motion_hub.acquire("homography")
        resp = client.post("/api/motion/deactivate", json=motion_module("debug"))
        assert resp.status_code == 200
        assert resp.json()["active"] == "homography"  # 未被误释放


class TestJogEndpoint:
    """POST /api/motion/jog：入口闸 + 4a 仅 debug 接入。"""

    def test_jog_without_activation_409_active_null(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] is None

    def test_jog_when_other_module_active_409_with_active(self, tmp_path):
        client, gui, _ = _make_client(tmp_path)
        gui.motion_hub.acquire("homography")
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] == "homography"

    def test_jog_unmigrated_module_400(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        client.post("/api/motion/activate", json=motion_module("placement"))
        resp = client.post("/api/motion/jog", json=motion_jog("placement", "x", 1))
        assert resp.status_code == 400
        assert "尚未接入" in resp.json()["detail"]

    def test_jog_unmigrated_module_without_activation_409_before_400(self, tmp_path):
        """顺序边界：入口闸先于接入检查——未激活的未接入模块得到 409（active=null）而非 400。"""
        client, _, _ = _make_client(tmp_path)
        resp = client.post("/api/motion/jog", json=motion_jog("placement", "x", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] is None

    def test_jog_translation_calls_manual_move_relative(self, tmp_path):
        client, _, motion = _make_client(tmp_path)
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 1, translation_step_mm=20))
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["moved"] == pytest.approx({"dx": 0.02, "dy": 0.0, "dz": 0.0})  # 20mm -> m；键名与旧 debug 端点一致
        motion.manual.return_value.move_relative.assert_awaited_once_with(0.02, 0.0, 0.0)

    def test_jog_rotation_calls_manual_rotate_relative(self, tmp_path):
        client, _, motion = _make_client(tmp_path)
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "yaw", -1, rotation_step_deg=10))
        assert resp.status_code == 200
        motion.manual.return_value.rotate_relative.assert_awaited_once_with(0.0, 0.0, pytest.approx(-math.radians(10)))

    def test_jog_invalid_direction_400(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 2))
        assert resp.status_code == 400

    def test_jog_invalid_axis_400(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "foo", 1))
        assert resp.status_code == 400

    def test_jog_soft_limit_value_error_400(self, tmp_path):
        client, _, motion = _make_client(tmp_path)
        motion.manual.return_value.move_relative = AsyncMock(side_effect=ValueError("越界：Z 低于下限"))
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "z", -1))
        assert resp.status_code == 400

    def test_jog_without_motion_manager_503(self, tmp_path):
        client, _, _ = _make_client(tmp_path, motion=None)
        client.post("/api/motion/activate", json=motion_module("debug"))
        resp = client.post("/api/motion/jog", json=motion_jog("debug", "x", 1))
        assert resp.status_code == 503


class TestJogSessionDispatch:
    """POST /api/motion/jog 会话模块分派（issue #667 期 4b：homography/plane）。

    hub.require 入口闸 → dispatch 到组合根注入的会话服务公开 jog 方法；步骤级
    放行守卫等业务行为留在服务（test_homography_sweep / test_plane_session 锁），
    端点只锁分派正确性与错误翻译不吞不重写。
    """

    def test_homography_jog_dispatches_to_session_service(self, tmp_path):
        homography = _make_session_service()
        client, gui, motion = _make_client(tmp_path, homography=homography)
        gui.motion_hub.acquire("homography")  # 会话 start 经兼容面持 hub
        resp = client.post("/api/motion/jog", json=motion_jog("homography", "z", -1, translation_step_mm=2))
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["module"] == "homography"
        assert data["phase"] == "anchor"  # 会话视图字段透传（前端语义连续）
        homography.jog.assert_awaited_once_with(axis="z", direction=-1, translation_step_mm=2)
        motion.manual.assert_not_awaited()  # 会话模块不碰 debug 的 ManualMotion 通道

    def test_plane_jog_dispatches_to_session_service(self, tmp_path):
        plane = _make_session_service(result={"ok": True, "phase": "slot"})
        client, gui, motion = _make_client(tmp_path, plane=plane)
        gui.motion_hub.acquire("plane")
        resp = client.post("/api/motion/jog", json=motion_jog("plane", "x", 1, translation_step_mm=5))
        assert resp.status_code == 200
        data = resp.json()
        assert data["module"] == "plane"
        assert data["phase"] == "slot"
        plane.jog.assert_awaited_once_with(axis="x", direction=1, translation_step_mm=5)
        motion.manual.assert_not_awaited()

    def test_session_jog_without_activation_409_active_null(self, tmp_path):
        client, _, _ = _make_client(tmp_path)
        resp = client.post("/api/motion/jog", json=motion_jog("homography", "z", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] is None

    def test_session_jog_when_other_module_active_409_with_active(self, tmp_path):
        client, gui, _ = _make_client(tmp_path)
        gui.motion_hub.acquire("debug")
        resp = client.post("/api/motion/jog", json=motion_jog("homography", "z", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"]["active"] == "debug"

    def test_session_guard_error_translated_verbatim(self, tmp_path):
        """步骤级放行守卫（服务内，如扫点期间禁止点动）错误透传为服务声明的状态码与 detail。"""
        homography = _make_session_service()
        homography.jog = AsyncMock(
            side_effect=HomographySessionError("扫点期间禁止点动：手动移位会破坏点对恒等式")
        )
        client, gui, _ = _make_client(tmp_path, homography=homography)
        gui.motion_hub.acquire("homography")
        resp = client.post("/api/motion/jog", json=motion_jog("homography", "z", -1))
        assert resp.status_code == 400
        assert "扫点期间禁止点动" in resp.json()["detail"]

    def test_session_conflict_error_keeps_service_status_code(self, tmp_path):
        """服务声明的非常规状态码（如运动会话未建立 409）不被端点改写。"""
        plane = _make_session_service()
        plane.jog = AsyncMock(side_effect=PlaneCalibrationError("运动会话未建立", status_code=409))
        client, gui, _ = _make_client(tmp_path, plane=plane)
        gui.motion_hub.acquire("plane")
        resp = client.post("/api/motion/jog", json=motion_jog("plane", "z", 1))
        assert resp.status_code == 409
        assert resp.json()["detail"] == "运动会话未建立"

    def test_session_service_not_injected_503(self, tmp_path):
        client, gui, _ = _make_client(tmp_path, homography=None, plane=None)
        gui.motion_hub.acquire("homography")
        resp = client.post("/api/motion/jog", json=motion_jog("homography", "z", 1))
        assert resp.status_code == 503
        assert "会话服务未注入" in resp.json()["detail"]
