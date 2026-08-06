"""核心模块集成测试。使用 mock 替代真实硬件。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from embodied_agent.agent.intent import fuzzy_match
from embodied_agent.agent.state import AgentState
from embodied_agent.ai.client import AIClient
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.config import CONFIG_GROUP_KEYS, AppConfig
from embodied_agent.robot.pose import RobotPose, rpy_to_quaternion
from embodied_agent.transform.coordinate import CoordinateTransform
from embodied_agent.vision.models import VisionObject, average_detections

# ─── Config ───

_ENV_VARS_FROM_DOTENV = [
    "ROBOT_HOST",
    "ROBOT_PORT",
    "ROBOT_MODE",
    "VISION_HOST",
    "VISION_PORT",
    "SPEECH_URL",
    "AI_BASE_URL",
    "WEB_HOST",
    "WEB_PORT",
    "WEB_OPEN",
    "AI_MODEL",
    "AI_API_KEY",
    "AI_MAX_TOKENS",
    "AI_TEMPERATURE",
    "AI_TIMEOUT_S",
    "CAMERA_TO_SUCTION_DX",
    "CAMERA_TO_SUCTION_DY",
    "COMPENSATION_DX",
    "COMPENSATION_DY",
    "WORK_Z",
    "CAPTURE_POSITIONS",
    "HOVER_CLEARANCE",
    "PICK_PRESS_OFFSET",
    "ROBOT_SPEED_DEFAULT",
    "ROBOT_SPEED_PRECISE",
    "VISION_TIMEOUT",
    "IMAGE_DIR",
    "SPEECH_ASSETS_DIR",
    "TASK_TIMEOUT_S",
    "LOG_LEVEL",
    "LOG_DIR",
    "LOG_INGEST_HOST",
    "LOG_INGEST_PORT",
    "WAYPOINT_FILE",
    "COMPENSATION_DZ",
    "COMPENSATION_DR",
    "VISION_CAPTURE_CMD",
    "VM_PROTOCOL",
    "VISION_BACKEND",
    "AUBO_SPEECH_WAKEUP_ENGINE",
    "Z_LOWER_M",
    "XY_RADIUS_M",
    "SPEED_GEAR_HOVER",
    "SPEED_GEAR_DESCEND",
    "SPEED_GEAR_ASCEND",
    "SPEED_GEAR_TRAVEL",
    "SPEED_GEAR_CALIBRATION",
    "RELEASE_SETTLE_S",
    "GRIP_SETTLE_S",
]


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    for var in _ENV_VARS_FROM_DOTENV:
        monkeypatch.delenv(var, raising=False)


class TestConfig:
    def test_defaults(self):
        c = AppConfig(_env_file=None)
        assert c.robot_port == 8888
        assert c.vision_port == 8000
        assert c.ai_max_tokens == 8000

    def test_to_groups(self):
        c = AppConfig(_env_file=None)
        groups = c.to_groups()
        assert "网络" in groups
        assert "坐标解算" in groups
        assert groups["网络"]["robot_port"] == 8888

    def test_group_order_logging_before_calibration(self):
        """分组顺序与 CONFIG_GROUP_KEYS 一致（issue #227：日志在标定前、标定垫底）。"""
        c = AppConfig(_env_file=None)
        assert list(c.to_groups()) == list(CONFIG_GROUP_KEYS)

    def test_config_groups_i18n_coverage(self):
        """to_groups() 每个分组/字段在 zh/en 翻译表中都有条目，且翻译表无残留 key。

        双向锁定，防两类回归：新增分组/字段未补翻译（原始 key 泄漏到界面，即「标定」
        当初的 bug）；翻译表残留已不存在的分组/字段 key（本次清理的 4 个旧 key 属此类）。
        """
        c = AppConfig(_env_file=None)
        groups = c.to_groups()
        all_fields = {key for fields in groups.values() for key in fields}
        root = Path(__file__).resolve().parents[2]
        locales_dir = root / "src" / "embodied_agent" / "gui" / "frontend" / "src" / "locales"
        for name in ("zh.json", "en.json"):
            panel = json.loads((locales_dir / name).read_text(encoding="utf-8"))["configPanel"]
            translated_groups = set(panel["groups"])
            translated_keys = set(panel["keys"])
            # 前向：to_groups() 暴露的分组/字段必须都有翻译
            assert set(groups) <= translated_groups, f"{name}: 分组缺翻译: {set(groups) - translated_groups}"
            assert all_fields <= translated_keys, f"{name}: 字段缺翻译: {all_fields - translated_keys}"
            # 反向：翻译表不得残留已不存在的分组/字段
            assert translated_groups <= set(groups), f"{name}: 残留分组: {translated_groups - set(groups)}"
            assert translated_keys <= all_fields, f"{name}: 残留字段: {translated_keys - all_fields}"

    def test_update(self):
        c = AppConfig()
        c.update({"robot_host": "10.0.0.1", "robot_port": "9999"})
        assert c.robot_host == "10.0.0.1"
        assert c.robot_port == 9999

    def test_soft_limit_defaults(self):
        """软限幅字段默认值：Z 下限 0.0（基座平面）。限位唯一规则 = 目标 z ≥ z_lower_m。"""
        c = AppConfig(_env_file=None)
        assert c.z_lower_m == 0.0

    def test_soft_limits_in_motion_group(self):
        """z_lower_m 出现在"运动参数"分组（设置页自动渲染 + .env 持久化）。"""
        c = AppConfig(_env_file=None)
        motion = c.to_groups()["运动参数"]
        assert motion["z_lower_m"] == 0.0

    def test_legacy_speed_gears_are_hidden_from_general_settings(self):
        """旧五项只供首次迁移读取，不再由通用设置页编辑。"""
        c = AppConfig(_env_file=None)
        motion = c.to_groups()["运动参数"]
        assert not any(key.startswith("speed_gear_") for key in motion)
        assert c.speed_gear_hover == "MEDIUM"
        assert c.speed_gear_descend == "MEDIUM"
        assert c.speed_gear_ascend == "MEDIUM"
        assert c.speed_gear_travel == "MEDIUM"
        assert c.speed_gear_calibration == "SLOW"

    def test_settle_fields_in_motion_group(self):
        """吸盘 settle 字段进"运动参数"分组（issue #193：GUI 设置页可改、保存即热更新）。

        默认值守住 ADR 0002 下限语义：置 0 会重新引入 #162 带块上移/掉块风险。
        """
        c = AppConfig(_env_file=None)
        motion = c.to_groups()["运动参数"]
        assert motion["release_settle_s"] == 1.5
        assert motion["grip_settle_s"] == 0.5

    def test_settle_fields_hot_updatable(self):
        """settle 字段走通用 update() 热更新通道（RobotService 每次调用实时读 config）。"""
        c = AppConfig(_env_file=None)
        c.update({"grip_settle_s": "0.8", "release_settle_s": 2.0})
        assert c.grip_settle_s == 0.8
        assert c.release_settle_s == 2.0

    def test_legacy_speed_mechanism_gone(self):
        """旧速度机制已删除（issue #138）：死配置字段与 set_speed 封装不应存在。"""
        from embodied_agent.robot.client import RobotClient
        from embodied_agent.robot.service import RobotService

        c = AppConfig(_env_file=None)
        assert not hasattr(c, "robot_speed_default")
        assert not hasattr(c, "robot_speed_precise")
        assert not hasattr(RobotClient, "set_speed")
        assert not hasattr(RobotService, "set_speed")

    def test_removed_limit_mechanisms_gone(self):
        """XY 半径 / 抓放预检 / warnings 已删除：字段与方法不应存在。"""
        c = AppConfig(_env_file=None)
        assert not hasattr(c, "xy_radius_m")
        assert not hasattr(c, "soft_limit_warnings")
        assert not hasattr(c, "pick_floor_z")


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

    def _robot_service(self):
        import tempfile
        from unittest.mock import AsyncMock

        from embodied_agent.robot.service import RobotService
        from embodied_agent.robot.waypoint import WaypointManager

        return RobotService(
            client=AsyncMock(),
            waypoints=WaypointManager(file_path=str(Path(tempfile.mkdtemp()) / "waypoints.json")),
            config=self.config,
            transform=self.ct,
        )

    def test_pick_target(self):
        from embodied_agent.robot.pose import PickTarget

        robot = self._robot_service()
        # 绝对坐标（米）：原相机系 (40.2,-15.3)mm 经拍照位 (0.3,-0.2) 解算后的结果
        target = PickTarget(x=0.3402, y=-0.2153, z=self.config.work_z, angle_deg=0.0, capture_pose=self.pose)
        result = robot.compute_pick_target(target)
        assert result.x == pytest.approx(0.3402)
        assert result.y == pytest.approx(-0.2153)
        assert result.z == self.config.work_z

    def test_place_target_keeps_orientation(self):
        from embodied_agent.robot.pose import PickTarget

        robot = self._robot_service()
        target = PickTarget(x=0.31, y=-0.18, z=self.config.work_z, angle_deg=0.0, capture_pose=self.pose)
        result = robot.compute_place_target(target)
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
        assert AIClient._parse_intent("3") == "unknown"  # 其他（闲聊/没听清）归 unknown
        assert AIClient._parse_intent("4") == "reset"  # 复位（重新开始新一轮）
        assert AIClient._parse_intent("无法判断") == "unknown"

    def test_parse_assembly_valid(self):
        r = AIClient._parse_assembly_json('{"tasks":[{"seq":1,"block_color":"红","target_color":"黄"}]}')
        assert r.success
        assert r.total == 1
        assert r.tasks[0].block_color == "红"

    def test_parse_assembly_invalid_json(self):
        r = AIClient._parse_assembly_json("not json")
        assert not r.success

    def test_parse_assembly_same_color_allowed(self):
        r = AIClient._parse_assembly_json('{"tasks":[{"seq":1,"block_color":"红","target_color":"红"}]}')
        assert r.success
        assert r.total == 1
        assert r.tasks[0] == AssemblyTask(seq=1, block_color="红", target_color="红")

    def test_parse_assembly_english_same_color_allowed(self):
        r = AIClient._parse_assembly_json('{"tasks":[{"seq":1,"block_color":"RED","target_color":"red"}]}')
        assert r.success
        assert r.total == 1
        assert r.tasks[0] == AssemblyTask(seq=1, block_color="RED", target_color="red")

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
