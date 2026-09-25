# SPDX-License-Identifier: Apache-2.0
"""推理位置切换与盒子端部署 API 测试。

覆盖：GET/POST /speech/inference-location（前置校验、生命周期跟随、热更新）、
/speech/status 盒子模式、/eai_box/deploy 按 package 分派、/eai_box/speech_env。
装配：conftest.py 共享 fixture（issue #683），orchestrator 按需 mock。
"""

from __future__ import annotations

import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from fastapi.testclient import TestClient

from embodied_agent.config_committer import ConfigApplyError
from embodied_agent.gui.ops.speech import box_env
from embodied_agent.speech.client.health_probe import SpeechHealth

# payloads.py 同目录导入（issue #595，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parent))

from payloads import eai_box_request, inference_location  # noqa: E402

# config / gui / app / client 共享 fixture 见 conftest.py（issue #683 装配单点）
# box_health / ssh 经 make_app 构造注入（issue #789），不再 patch 模块级函数


def _client_with(gui, config, make_app, **router_kwargs) -> TestClient:
    """用指定 I/O callable 覆写装配的应用客户端（issue #789 构造注入）。"""
    return TestClient(make_app(gui, config, **router_kwargs))


class TestInferenceLocationGet:
    def test_default_is_pc(self, client):
        resp = client.get("/api/speech/inference-location")
        assert resp.status_code == 200
        data = resp.json()
        assert data["ok"] is True
        assert data["location"] == "pc"
        assert data["box_ip"] == ""


class TestInferenceLocationSwitch:
    def test_switch_to_box_rejected_when_not_ready(self, gui, config, make_app):
        mock_health = AsyncMock(return_value=SpeechHealth(reachable=False, ready=False, msg="不可达"))
        client = _client_with(gui, config, make_app, box_health=mock_health)
        gui.speech_service.stop = MagicMock()

        resp = client.post("/api/speech/inference-location", json=inference_location("box", box_ip="10.0.0.5"))

        data = resp.json()
        assert resp.status_code == 200
        assert data["ok"] is False
        assert data["code"] == "BOX_NOT_READY"
        assert gui.config.speech_inference_location == "pc"  # 配置未变
        gui.speech_service.stop.assert_not_called()

    def test_switch_to_box_commits_then_stops_local(self, gui, config, make_app):
        mock_health = AsyncMock(return_value=SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200))
        client = _client_with(gui, config, make_app, box_health=mock_health)
        gui.speech_service.stop = MagicMock(return_value={"ok": True})

        resp = client.post("/api/speech/inference-location", json=inference_location("box", box_ip="10.0.0.5"))

        data = resp.json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert data["location"] == "box"
        assert data["box_ip"] == "10.0.0.5"
        assert gui.config.speech_inference_location == "box"
        assert gui.config.speech_box_ip == "10.0.0.5"
        assert gui.config.speech_url == "http://10.0.0.5:9765"
        gui.speech_service.stop.assert_called_once()

    def test_switch_to_box_stop_failure_still_ok(self, gui, config, make_app):
        """提交成功后停本地服务失败无害：配置已指向盒子，仅提示手动停止。"""
        mock_health = AsyncMock(return_value=SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200))
        client = _client_with(gui, config, make_app, box_health=mock_health)
        gui.speech_service.stop = MagicMock(return_value={"ok": False, "msg": "端口仍被占用"})

        resp = client.post("/api/speech/inference-location", json=inference_location("box", box_ip="10.0.0.5"))

        data = resp.json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert "停止失败" in data["msg"]
        assert gui.config.speech_url == "http://10.0.0.5:9765"

    def test_switch_to_pc_starts_local(self, client, gui):
        gui.speech_service.start = MagicMock(return_value={"ok": True})
        gui.config.speech_inference_location = "box"
        gui.config.speech_box_ip = "10.0.0.5"
        gui.config.speech_url = "http://10.0.0.5:9765"

        resp = client.post("/api/speech/inference-location", json=inference_location("pc"))

        data = resp.json()
        assert resp.status_code == 200
        assert data["ok"] is True
        assert data["box_ip"] == "10.0.0.5"
        assert gui.config.speech_inference_location == "pc"
        assert gui.config.speech_url == "http://127.0.0.1:9765"
        gui.speech_service.start.assert_called_once()

    def test_switch_to_pc_start_failure_keeps_config(self, client, gui):
        """场景 4 修复（issue #309）：本地服务起不来 → 配置不动，仍指向盒子。"""
        gui.speech_service.start = MagicMock(return_value={"ok": False, "msg": "30s 内未绑定端口"})
        gui.config.speech_inference_location = "box"
        gui.config.speech_box_ip = "10.0.0.5"
        gui.config.speech_url = "http://10.0.0.5:9765"

        resp = client.post("/api/speech/inference-location", json=inference_location("pc"))

        assert resp.status_code == 500
        assert gui.config.speech_inference_location == "box"
        assert gui.config.speech_url == "http://10.0.0.5:9765"

    def test_switch_to_pc_commit_failure_stops_local(self, client, gui):
        """commit 失败回滚（issue #1071）：已启动的本地服务被停止，配置不动、无双活残留。"""
        gui.speech_service.start = MagicMock(return_value={"ok": True})
        gui.speech_service.stop = MagicMock(return_value={"ok": True})
        gui.commit_config = AsyncMock(side_effect=ConfigApplyError("热应用到 speech 失败"))
        gui.config.speech_inference_location = "box"
        gui.config.speech_box_ip = "10.0.0.5"
        gui.config.speech_url = "http://10.0.0.5:9765"

        resp = client.post("/api/speech/inference-location", json=inference_location("pc"))

        assert resp.status_code == 502
        assert gui.config.speech_inference_location == "box"
        assert gui.config.speech_url == "http://10.0.0.5:9765"
        gui.speech_service.stop.assert_called_once()

    def test_switch_to_box_requires_ip(self, client):
        resp = client.post("/api/speech/inference-location", json=inference_location("box", box_ip="  "))
        assert resp.status_code == 400

    def test_switch_invalid_location_422(self, client):
        # 模型拒绝型探针：请求体本身越出 InferenceLocationRequest 的 Literal 约束，
        # 工厂（实例化生产模型）无法产出，保留手写体。
        resp = client.post("/api/speech/inference-location", json={"location": "remote"})
        assert resp.status_code == 422


class TestSpeechStatusBoxMode:
    def test_status_reports_box_health(self, gui, config, make_app):
        mock_health = AsyncMock(return_value=SpeechHealth(reachable=True, ready=True, msg="已就绪", status_code=200))
        client = _client_with(gui, config, make_app, box_health=mock_health)
        gui.config.speech_inference_location = "box"
        gui.config.speech_box_ip = "10.0.0.5"

        resp = client.get("/api/speech/status")
        data = resp.json()
        assert data["location"] == "box"
        assert data["url"] == "http://10.0.0.5:9765"
        assert data["ready"] is True

    def test_status_pc_mode_has_location(self, client, gui):
        gui.speech_service.status = MagicMock(return_value={"running": False, "ready": False, "url": ""})
        resp = client.get("/api/speech/status")
        data = resp.json()
        assert data["location"] == "pc"


class TestEaiBoxStartMutex:
    """issue #237：启动任一语音服务前先停对端（两服务抢同一麦克风/喇叭，不得并存）。"""

    def test_start_speech_stops_bridge(self, gui, config, make_app):
        mock_ssh = AsyncMock(
            return_value=(
                True,
                "__EAI_BRIDGE_ACTIVE__\ninactive\n__EAI_BRIDGE_ENABLED__\ndisabled\n"
                "__EAI_SPEECH_ACTIVE__\nactive\n__EAI_SPEECH_ENABLED__\nenabled",
            )
        )
        client = _client_with(gui, config, make_app, ssh=mock_ssh)
        resp = client.post("/api/eai_box/start", json=eai_box_request(package="speech"))
        assert resp.status_code == 200
        command = mock_ssh.call_args[0][3]
        assert "disable --now eai-bridge.service" in command
        assert "enable --now eai-speech.service" in command
        assert command.index("disable --now eai-bridge.service") < command.index("enable --now eai-speech.service")
        data = resp.json()
        assert data["services"]["bridge"] == {"active": False, "enabled": False}
        assert data["services"]["speech"] == {"active": True, "enabled": True}
        assert data["active_package"] == "speech"
        assert data["routing_matches"] is False

    def test_start_bridge_stops_speech(self, gui, config, make_app):
        mock_ssh = AsyncMock(
            return_value=(
                True,
                "__EAI_BRIDGE_ACTIVE__\nactive\n__EAI_BRIDGE_ENABLED__\nenabled\n"
                "__EAI_SPEECH_ACTIVE__\ninactive\n__EAI_SPEECH_ENABLED__\ndisabled",
            )
        )
        client = _client_with(gui, config, make_app, ssh=mock_ssh)
        resp = client.post("/api/eai_box/start", json=eai_box_request(package="bridge"))
        assert resp.status_code == 200
        command = mock_ssh.call_args[0][3]
        assert "disable --now eai-speech.service" in command
        assert "enable --now eai-bridge.service" in command
        data = resp.json()
        assert data["services"]["bridge"]["active"] is True
        assert data["services"]["speech"]["active"] is False
        assert data["routing_matches"] is True


class TestEaiBoxDeployDispatch:
    @staticmethod
    def _wait_deploy_done(client, timeout_s: float = 5.0) -> dict:
        """轮询 /eai_box/deploy-status 直到后台部署结束，返回最终状态。"""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            st = client.get("/api/eai_box/deploy-status").json()
            if not st["running"]:
                return st
            time.sleep(0.05)
        raise AssertionError("deploy did not finish in time")

    def test_deploy_speech_uses_speech_deployer(self, client, monkeypatch):
        speech_deployer = MagicMock()
        speech_deployer.deploy = MagicMock(return_value={"ok": True, "msg": "ok", "steps": []})
        speech_deployer.steps = []
        bridge_deployer = MagicMock()
        bridge_deployer.deploy = MagicMock(return_value={"ok": True, "msg": "ok", "steps": []})
        bridge_deployer.steps = []
        monkeypatch.setattr(
            "embodied_agent.gui.api.eai.SpeechBoxDeployer",
            MagicMock(return_value=speech_deployer),
        )
        monkeypatch.setattr(
            "embodied_agent.gui.api.eai.EaiBoxDeployer",
            MagicMock(return_value=bridge_deployer),
        )

        resp = client.post("/api/eai_box/deploy", json=eai_box_request(package="speech", force_models=True))

        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert resp.json()["started"] is True
        st = self._wait_deploy_done(client)
        assert st["result"]["ok"] is True
        speech_deployer.deploy.assert_called_once()
        bridge_deployer.deploy.assert_not_called()

    def test_deploy_rejects_invalid_package(self, client):
        # 模型拒绝型探针：package 越出 EaiBoxRequest 的 Literal 约束，
        # 工厂（实例化生产模型）无法产出，保留手写体。
        resp = client.post(
            "/api/eai_box/deploy",
            json={"ip": "1.2.3.4", "user": "u", "password": "p", "package": "brigde"},
        )
        assert resp.status_code == 422

    def test_deploy_progress_streams_steps(self, client, monkeypatch):
        """US7：部署步骤随进度实时可见——先启动，再轮询到逐步追加的 steps 与最终结果。"""
        step_barrier = threading.Event()

        class SlowDeployer:
            def __init__(self, *args, **kwargs):
                self._steps = []

            @property
            def steps(self):
                return list(self._steps)

            def deploy(self):
                self._steps.append({"name": "传输代码", "ok": True, "output": "1 个文件"})
                step_barrier.wait(timeout=5)
                self._steps.append({"name": "健康验证(/health)", "ok": True, "output": "已就绪"})
                return {"ok": True, "msg": "部署完成", "steps": self._steps}

        monkeypatch.setattr("embodied_agent.gui.api.eai.EaiBoxDeployer", SlowDeployer)

        resp = client.post("/api/eai_box/deploy", json=eai_box_request())
        assert resp.json()["started"] is True

        # 部署仍在进行时，已完成的步骤即可见（不是结束后一次性返回）
        deadline = time.monotonic() + 5
        st = None
        while time.monotonic() < deadline:
            st = client.get("/api/eai_box/deploy-status").json()
            if st["steps"]:
                break
            time.sleep(0.05)
        assert st["running"] is True
        assert [s["name"] for s in st["steps"]] == ["传输代码"]
        assert st["result"] is None

        # 进行中的部署拒绝第二个任务
        resp2 = client.post("/api/eai_box/deploy", json=eai_box_request())
        assert resp2.status_code == 409

        step_barrier.set()
        st = self._wait_deploy_done(client)
        assert st["result"]["ok"] is True
        assert len(st["steps"]) == 2

    def test_speech_env_get(self, client, monkeypatch, tmp_path):
        # frozen 实例不改字段，整体换成指向 tmp_path 的临时实例
        monkeypatch.setattr(
            box_env,
            "SPEECH_BOX_ENV",
            replace(box_env.SPEECH_BOX_ENV, env_path=tmp_path / "speech_dist" / ".env"),
        )
        resp = client.get("/api/eai_box/speech_env")
        assert resp.status_code == 200
        assert resp.json()["ok"] is True
        assert "data" in resp.json()
