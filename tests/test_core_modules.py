"""核心模块集成测试。使用 mock 替代真实硬件。"""

from __future__ import annotations

import pytest

from embodied_agent.agent.intent import fuzzy_match
from embodied_agent.agent.state import AgentState
from embodied_agent.ai.client import AIClient
from embodied_agent.config import AppConfig
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion
from embodied_agent.transform.coordinate import CoordinateTransform, average_detections
from embodied_agent.vision.models import BlockObject, TrayObject, VisionObject
from embodied_agent.vision.vm_client import VmProtocolError, VmResponseParser

# ─── Config ───


class TestConfig:
    def test_defaults(self):
        c = AppConfig(_env_file=None)
        assert c.robot_port == 8888
        assert c.vision_port == 8000
        assert c.ai_max_tokens == 5000

    def test_to_groups(self):
        c = AppConfig(_env_file=None)
        groups = c.to_groups()
        assert "网络" in groups
        assert "坐标解算" in groups
        assert groups["网络"]["robot_port"] == 8888

    def test_update(self):
        c = AppConfig()
        c.update({"robot_host": "10.0.0.1", "robot_port": "9999"})
        assert c.robot_host == "10.0.0.1"
        assert c.robot_port == 9999


# ─── Vision Parser ───


class TestVmResponseParser:
    def setup_method(self):
        self.parser = VmResponseParser()

    def test_single_block(self):
        result = self.parser.parse("BRANCH;B_RED;40.200;-15.300;30.000;30.000;2.100;\r\n", "B_RED")
        objs = result.objects
        assert len(objs) == 1
        assert isinstance(objs[0], BlockObject)
        assert objs[0].color == "red"
        assert objs[0].x == pytest.approx(40.2)
        assert objs[0].y == pytest.approx(-15.3)
        assert not result.not_found

    def test_multi_tray(self):
        raw = "BRANCH;T_RED;10.5;30.2;30;30;0;\r\nBRANCH;T_RED;-45.0;12.3;30;30;0;\r\n"
        objs = self.parser.parse(raw, "T_RED").objects
        assert len(objs) == 2
        assert all(isinstance(o, TrayObject) for o in objs)

    def test_empty_response(self):
        result = self.parser.parse("BRANCH;CAPTURE;0;\r\n", "CAPTURE")
        assert len(result.objects) == 0
        assert result.not_found

    def test_invalid_line_skipped(self):
        objs = self.parser.parse("GARBAGE\r\nBRANCH;B_BLUE;1.0;2.0;\r\n", "B_BLUE").objects
        assert len(objs) == 1
        assert objs[0].color == "blue"

    def test_ok_format(self):
        """正式协议 OK;<CMD>;<X>;<Y>;<RZ>;<SCORE>。"""
        result = self.parser.parse("OK;B_RED;412.350;-86.200;0.000;0.923\r\n", "B_RED")
        assert len(result.objects) == 1
        assert result.objects[0].x == pytest.approx(412.35)
        assert result.objects[0].y == pytest.approx(-86.2)
        assert not result.not_found

    def test_ng_format(self):
        """NG = 未检测到（not_found=True），不是错误。"""
        result = self.parser.parse("NG;B_RED;NOT_FOUND\r\n", "B_RED")
        assert result.objects == []
        assert result.not_found

    def test_err_raises(self):
        """ERR = 协议错误，抛 VmProtocolError。"""
        with pytest.raises(VmProtocolError):
            self.parser.parse("ERR;CAMERA_OFFLINE\r\n", "B_RED")


# ─── Robot Pose ───


class TestRobotPose:
    def test_command_args(self):
        p = RobotPose(x=0.1, y=0.2, z=0.3, qw=1.0, qx=0.0, qy=0.0, qz=0.0)
        assert p.to_command_args() == "0.1,0.2,0.3,1.0,0.0,0.0,0.0"

    def test_from_command_string(self):
        p = RobotPose.from_command_string("POSE,0.5,-0.3,0.15,1.0,0.0,0.0,0.0")
        assert p.x == pytest.approx(0.5)
        assert p.y == pytest.approx(-0.3)

    def test_from_command_string_invalid(self):
        with pytest.raises(ValueError):
            RobotPose.from_command_string("INVALID,1,2,3")

    def test_rpy_identity(self):
        p = RobotPose()
        assert abs(p.rx) < 1e-9
        assert abs(p.ry) < 1e-9
        assert abs(p.rz) < 1e-9

    def test_rpy_to_quaternion_identity(self):
        qw, qx, qy, qz = rpy_to_quaternion(0, 0, 0)
        assert qw == pytest.approx(1.0, abs=1e-9)


# ─── Transform ───


class TestCoordinateTransform:
    def setup_method(self):
        self.config = AppConfig()
        self.ct = CoordinateTransform(self.config)
        self.pose = RobotPose(x=0.3, y=-0.2, z=0.15)

    def test_pick_target(self):
        block = BlockObject(x=40.2, y=-15.3, angle=0.0, color="red")
        result = self.ct.compute_pick_target(block, self.pose)
        assert result.x == pytest.approx(0.3402)
        assert result.y == pytest.approx(-0.2153)
        assert result.z == self.config.work_z

    def test_place_target_keeps_orientation(self):
        tray = TrayObject(x=10.0, y=20.0, color="yellow")
        result = self.ct.compute_place_target(tray, self.pose)
        assert result.qw == self.pose.qw
        assert result.qx == self.pose.qx

    def test_camera_to_robot(self):
        rx, ry, rz = self.ct.camera_to_robot(100.0, -50.0, self.pose)
        assert rx == pytest.approx(0.4)
        assert ry == pytest.approx(-0.25)

    def test_average_detections(self):
        objs = [
            VisionObject(x=10, y=20, angle=1),
            VisionObject(x=12, y=22, angle=3),
            VisionObject(x=14, y=24, angle=5),
        ]
        ax, ay, aa = average_detections(objs)
        assert ax == pytest.approx(12.0)
        assert ay == pytest.approx(22.0)
        assert aa == pytest.approx(3.0)

    def test_average_empty(self):
        assert average_detections([]) == (0.0, 0.0, 0.0)


# ─── AI Parsing ───


class TestAIParsing:
    def test_parse_intent(self):
        assert AIClient._parse_intent("2") == "task2"
        assert AIClient._parse_intent("思考后 1") == "task1"
        assert AIClient._parse_intent("0") == "stop"
        assert AIClient._parse_intent("无法判断") == "unknown"

    def test_parse_assembly_valid(self):
        r = AIClient._parse_assembly_json('{"tasks":[{"seq":1,"block_color":"红","target_color":"黄"}]}')
        assert r.success
        assert r.total == 1
        assert r.tasks[0].block_color == "红"

    def test_parse_assembly_invalid_json(self):
        r = AIClient._parse_assembly_json("not json")
        assert not r.success

    def test_parse_assembly_same_color_filtered(self):
        r = AIClient._parse_assembly_json('{"tasks":[{"seq":1,"block_color":"红","target_color":"红"}]}')
        assert r.total == 0

    def test_parse_assembly_error_field(self):
        r = AIClient._parse_assembly_json('{"tasks":[],"error":"无法识别"}')
        assert not r.success
        assert "无法识别" in r.error


# ─── Intent ───


class TestIntent:
    def test_fuzzy_task1(self):
        assert fuzzy_match("启动场景识别") == "task1"
        assert fuzzy_match("任务一") == "task1"

    def test_fuzzy_task2(self):
        assert fuzzy_match("开始装配") == "task2"
        assert fuzzy_match("抓取方块") == "task2"

    def test_fuzzy_stop(self):
        assert fuzzy_match("停下来") == "stop"
        assert fuzzy_match("取消任务") == "stop"

    def test_fuzzy_unknown(self):
        assert fuzzy_match("今天天气不错") == "unknown"


# ─── Agent State ───


class TestAgentState:
    def test_values(self):
        assert AgentState.IDLE.value == "idle"
        assert AgentState.EXECUTING_TASK1.value == "task1"
        assert AgentState.ALL_DONE.value == "all_done"


# ─── 地址解析（localhost / 裸主机写法） ───

class TestAddressParsing:
    def test_ai_client_bare_host(self):
        from embodied_agent.ai.client import AIClient

        c = AIClient(base_url="localhost:1234/v1", model="m")
        assert str(c._client.base_url).rstrip("/") == "http://localhost:1234/v1"

    def test_ai_client_full_url_unchanged(self):
        from embodied_agent.ai.client import AIClient

        c = AIClient(base_url="http://127.0.0.1:1234/v1", model="m")
        assert str(c._client.base_url).rstrip("/") == "http://127.0.0.1:1234/v1"

    def test_speech_client_bare_host(self):
        from embodied_agent.speech.client import SpeechClient

        c = SpeechClient(base_url="localhost:8765")
        assert c._base_url == "http://localhost:8765"

    def test_speech_client_ws_derivation(self):
        from embodied_agent.speech.client import SpeechClient

        c = SpeechClient(base_url="http://localhost:8765/")
        assert c._base_url == "http://localhost:8765"
        ws_url = c._base_url.replace("http://", "ws://") + "/v1/events"
        assert ws_url == "ws://localhost:8765/v1/events"
