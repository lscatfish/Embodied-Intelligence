"""端到端回放测试（issue #191）：真实业务全链路回放第 2 包任务 1（场景识别）。

整条管线的 tracer bullet（结构照 test_e2e_replay.py 的任务 2 回放）：
- 真实业务代码：AgentOrchestrator 文本注入 "开始任务一" → judge_intent（真实 AI）
  → SceneRecognitionTask（scene_obs 拍任务卡 1 → 真实 LM Studio analyze_scene → 语音播报场景描述）；
- 真实 TCP 客户端：VmClient / RobotClient ↔ 两个编程式拉起的冒烟服务；
- VM 冒烟（backend="opencv"，仅 CAPTURE）：load_replay_pool 装载 tests/data/pack2_task1/
  的 1 张录制照片（任务 1 全程只拍一次任务卡，不跑视觉检测）；
- aubo 冒烟：ArmState 初始位姿 = 测试集 waypoints.json 的 home，指令环形日志留证。

录制当次的关键事实（timeline.json 提取，作为断言基准）：
- CAPTURE 总数 1（scene_obs 点位的任务卡 1 照片）；
- AI analyze_scene 产出场景描述并播报（录制当次："一张纸上放着一个咖啡杯、一盒薄荷糖、
  一本笔记本、一个鼠标、一个日历和一支笔。"），证据落盘 taskcard1_* / ai_raw_scene_* / report_task1_*。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from pathlib import Path

import pytest
import pytest_asyncio
from openai import OpenAI

# 让 tools/ 可 import（与 tests/e2e、tests/replay 既有惯例一致）
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

# vm_smoke_server 经 main.py 加载（dataclass 需要 sys.modules 可查找，同 test_smoke_replay 惯例）
_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[2] / "tools" / "vm_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke
_spec.loader.exec_module(smoke)

from aubo_smoke_server.server import start_tcp_server  # noqa: E402
from aubo_smoke_server.state import ArmState  # noqa: E402
from vm_smoke_server.replay import load_replay_pool  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.orchestrator import AgentOrchestrator  # noqa: E402
from embodied_agent.agent.workspace import AssemblyWorkspace  # noqa: E402
from embodied_agent.ai.client import AIClient  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.robot.client import RobotClient  # noqa: E402
from embodied_agent.robot.service import RobotService  # noqa: E402
from embodied_agent.robot.waypoint import WaypointManager  # noqa: E402
from embodied_agent.speech.announcer import Announcer  # noqa: E402
from embodied_agent.transform.coordinate import CoordinateTransform  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService  # noqa: E402
from embodied_agent.vision.service import VisionService  # noqa: E402
from embodied_agent.vision.vm_client import VmClient  # noqa: E402


class _FakeCompensation:
    """补偿服务 fake：AssemblyWorkspace 构造所需最小 seam。"""

    @property
    def board_anchor(self):
        return None

    async def set_board_anchor(self, anchor, *, reason):
        pass

    async def apply_board_follow(self, transform, observed_anchor):
        pass


DATASET = Path(__file__).resolve().parents[1] / "data" / "pack2_task1"

# AI 连接参数读真实 .env（本机 LM Studio http://127.0.0.1:1234/v1，unsloth/qwen3.5-2b）；
# 业务 config 用 AppConfig(_env_file=None) 显式构造，保证回放确定性（不受本机 .env 漂移影响）
_LIVE = AppConfig()

# 任务 1 全程只在 scene_obs 拍一次任务卡（timeline.json 提取）
EXPECTED_CAPTURES = 1


def _lm_studio_up() -> bool:
    """LM Studio 在线探测（同 tests/ai/test_ai_live.py 跳过方式）。"""
    try:
        client = OpenAI(base_url=_LIVE.ai_base_url, api_key=_LIVE.ai_api_key, timeout=3.0)
        return len(client.models.list().data) > 0
    except Exception:
        return False


pytestmark = [
    pytest.mark.skipif(not _lm_studio_up(), reason="LM Studio 不在线"),
    pytest.mark.skipif(not DATASET.is_dir(), reason="管线测试集缺失"),
]


class ReplaySpeech:
    """即发即完的语音 mock：不进真实 ASR/TTS，全部调用立即返回并留痕。"""

    def __init__(self):
        self.spoken: list[str] = []
        self.files: list[str] = []

    @property
    def is_connected(self):
        return True

    def on_wakeup(self, cb):
        pass

    def on_asr_result(self, cb):
        pass

    async def speak(self, text):
        self.spoken.append(text)

    async def speak_file(self, path):
        self.files.append(path)

    async def wait_for_tts_done(self, timeout=30.0):
        return True


@pytest_asyncio.fixture
async def replay_stack(tmp_path):
    """全栈回放：VM 冒烟（回放池）+ aubo 冒烟（测试集 home 位姿）+ 真实业务服务对象。"""
    # ── VM 冒烟：opencv 模式（颜色查询回 ERROR）+ 1 张录制照片回放池 ──
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    vm_server = smoke.VmSmokeServer(
        ("127.0.0.1", 0), smoke.Scene({}), "block", image_dir=str(image_dir), backend="opencv"
    )
    pool_state = load_replay_pool(vm_server, DATASET)
    assert pool_state["total"] == EXPECTED_CAPTURES
    vm_thread = threading.Thread(target=vm_server.serve_forever, daemon=True)
    vm_thread.start()
    vm_port = vm_server.server_address[1]

    # ── aubo 冒烟：初始位姿 = 测试集 home（录制当次的真实原点） ──
    wp = json.loads((DATASET / "waypoints.json").read_text(encoding="utf-8"))["home"]
    home_pose = [wp["x"], wp["y"], wp["z"], wp["qw"], wp["qx"], wp["qy"], wp["qz"]]
    arm_state = ArmState(pose=list(home_pose))
    arm_server = await start_tcp_server(arm_state, "127.0.0.1", 0)
    robot_port = arm_server.sockets[0].getsockname()[1]

    # ── 业务配置：确定性回放（不读本机 .env） ──
    config = AppConfig(_env_file=None)
    config.vision_backend = "opencv"
    config.image_dir = str(image_dir)  # 与 VM 冒烟共享目录语义
    config.speech_assets_dir = str(tmp_path)  # 语音 mock 只记路径不读文件
    config.vision_timeout = 3.0

    # ── 真实客户端与服务对象（组装方式对齐 cli.serve 的生产路径） ──
    vm_client = VmClient("127.0.0.1", vm_port, timeout=config.vision_timeout, image_dir=str(image_dir))
    robot_client = RobotClient("127.0.0.1", robot_port, timeout=5.0)
    transform = CoordinateTransform(config)
    workspace = AssemblyWorkspace(_FakeCompensation())

    # OpenCV 检测后端：测试集标定（任务 1 不跑检测，装载以验证标定可用并对齐生产组装）
    detection = DetectionService(color_profiles=ColorProfileStore(base_dir=DATASET / "calibration" / "colors"))
    backend = OpenCVDetectBackend.load_all(
        base_dir=DATASET / "calibration" / "homography",
        image_dir=str(image_dir),
        vm_client=vm_client,
        detection=detection,
    )

    waypoints = WaypointManager(file_path=str(DATASET / "waypoints.json"))

    # 真实 AI：场景识别真实发生（离线时本文件整体跳过）
    ai = AIClient(
        base_url=_LIVE.ai_base_url,
        model=_LIVE.ai_model,
        max_tokens=_LIVE.ai_max_tokens,
        temperature=_LIVE.ai_temperature,
        timeout_s=_LIVE.ai_timeout_s,
        api_key=_LIVE.ai_api_key,
    )

    robot_service = RobotService(robot_client, waypoints, config, transform)
    replay_speech = ReplaySpeech()
    ctx = AgentContext(
        config=config,
        speech=replay_speech,
        announcer=Announcer(replay_speech),  # 播报唯一入口（issue #340）
        vision=VisionService(vm_client, backend),
        robot=robot_service,
        motion=MotionManager(
            MotionConfigurationRepository.create(tmp_path / "motion_assignments.json"),
            robot_service,
        ),
        ai=ai,
        workspace=workspace,
        evidence=EvidenceStore(str(tmp_path / "evidence")),
        gui=None,
        logger=None,
    )

    yield {
        "ctx": ctx,
        "vm_server": vm_server,
        "arm_state": arm_state,
        "evidence_dir": tmp_path / "evidence",
    }

    await vm_client.disconnect()
    await robot_client.disconnect()
    arm_server.close()
    vm_server.shutdown()
    vm_server.server_close()
    vm_thread.join(timeout=2)


class TestE2EReplayPack2Task1:
    @pytest.mark.asyncio
    # e2e 特例（仓规单测试 <5s/硬上限 120s 的正当豁免）：真实 LM Studio 跑意图判断 +
    # 场景多模态解析（录制当次 analyze_scene ~4s、intent ~8s），叠加真实照片读写，
    # 整链路必然超过 5s；放宽到 120s 覆盖模型冷启动抖动。
    @pytest.mark.timeout(120)
    async def test_full_replay_scene_recognition(self, replay_stack):
        """文本注入"开始任务一"，回放第 2 包任务 1：拍任务卡 → AI 场景识别 → 播报。"""
        ctx = replay_stack["ctx"]
        vm_server = replay_stack["vm_server"]
        arm_state = replay_stack["arm_state"]

        orch = AgentOrchestrator(ctx)
        await orch.handle_text_command("开始任务一")
        assert orch._current_task is not None, "文本注入未触发任务（意图判断未命中 task1）"
        await orch._current_task

        # ── 任务返回成功 ──
        assert orch.task1_done is True, f"任务未成功完成，语音留痕: {ctx.speech.spoken}"
        await ctx.announcer.wait_idle()  # 播报经 Announcer 异步串行播出（issue #340）

        # ── 场景描述生成并播报：唯一一次 speak 即场景描述（非文件播报） ──
        assert len(ctx.speech.spoken) == 1, f"应只播报一次场景描述，实际: {ctx.speech.spoken}"
        description = ctx.speech.spoken[0]
        assert len(description) >= 8, f"场景描述过短，疑似空结果: {description!r}"

        # ── VM 回放池：1 张任务卡照片被消费 ──
        assert vm_server.pool_index == EXPECTED_CAPTURES

        # ── aubo 冒烟指令日志：开灯拍照 → 关灯 → 回原点；无抓放 ──
        commands = [entry["command"] for entry in arm_state.command_log]
        assert commands.count("LIGHT_ON") == 1
        assert commands.count("LIGHT_OFF") == 1
        # 回原点改走 home 命名点位（MOVEJ），HOME 命令已下线（issue #212）
        assert commands.count("HOME") == 0
        assert commands[-1].startswith("MOVEJ")
        assert commands.count("GRIP") == 0

        # ── 证据落盘：任务卡照片 + AI 原始响应 + 完成报告 ──
        evidence_files = [f.name for f in replay_stack["evidence_dir"].glob("*")]
        assert any(name.startswith("taskcard1_") for name in evidence_files)  # 任务卡照片落盘
        assert any(name.startswith("ai_raw_scene_") for name in evidence_files)  # analyze_scene 原始响应
        assert any(name.startswith("report_task1_") for name in evidence_files)  # 完成报告

        # ── 报告内容：成功 + 描述与播报一致 ──
        report_path = next(replay_stack["evidence_dir"].glob("report_task1_*.json"))
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert report["success"] is True
        assert report["description"] == description
