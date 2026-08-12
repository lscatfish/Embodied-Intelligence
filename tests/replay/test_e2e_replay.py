"""端到端回放测试（issue #175/#176）：真实业务全链路回放第 4 包任务 2。

整条管线的 tracer bullet：
- 真实业务代码：AgentOrchestrator 文本注入 "开始任务二" → judge_intent（真实 AI）
  → AssemblyTaskRunner（拍任务卡 → 真实 LM Studio 解析 → 3 点采样建图 → 6 步抓放复测）；
- 真实 TCP 客户端：VmClient / RobotClient ↔ 两个编程式拉起的冒烟服务；
- VM 冒烟（backend="opencv"，仅 CAPTURE）：load_replay_pool 装载 tests/data/pack4_task2/
  的 55 张录制照片，按时间线事件序喂图（建图去重剔除 12 张、一图多色再剔除 20 张、
  单站位建档（#341）再剔除 3 张、按 #188 新序重剪，实际消费 20 次 CAPTURE）；颜色查询回 ERROR，
  视觉检测全走业务自己的 OpenCVDetectBackend（测试集标定：homography 用途文件夹 +
  颜色档案）——视觉算法在回路里；
- aubo 冒烟：ArmState 初始位姿 = 测试集 waypoints.json 的 home，指令环形日志留证。

录制当次的关键事实（timeline.json 提取，作为断言基准）：
- CAPTURE_POSITIONS=3（含 source/target_area_left+right 采样照）；
- AI 解析出 6 步：橙→绿, 绿→黄, 红→紫, 紫→红, 黄→蓝, 蓝→橙；
- CAPTURE 总数 55 = 1（任务卡）+ 36（6 色 × 双区 3 点位建图）+ 18（6 步 × 找块/找盘/复测）。

拍摄路径换序（issue #188）后业务 CAPTURE 事件序变为：任务卡 → 建图段 →
每步 [托盘照, 物块照, 复测照]；录制顺序是 [物块照, 托盘照, 复测照]，装载回放池时
按新序列重剪（load_replay_pool 的 order 参数），照片内容不变、仅喂图顺序换序。
复检升级为块落槽验证（issue #273）后每步复测只拍一帧：首帧检出块即定结论
（仅块未检出时才补拍复核帧，本回放正常路径不触发），#193 双帧喂图随之退役。
站位外循环 + 一图多色建图（issue #208）后建图段每站位只拍一张：每区 obs+left 两张
（right 被 #187 去重），共 4 张——按业务站位序取各站位首张录制照，其余 20 张
"每色每站位一张"的冗余录制照经 load_replay_pool 的 drop_filenames 剔除
（录制场景同站位各照内容静态等价，单张喂多色检测即忠实回放）。
单站位槽侧建档（issue #341，ADR 0014）后建图段只剩目标区主观察位一帧：源区两张 +
目标 left 共 3 张录制照随之剔除，块侧不建图、槽侧一帧六槽。
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import numpy as np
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
from embodied_agent.calibration.homography_catalog import (  # noqa: E402
    PURPOSE_TRAY_BLOCK_TOP,
    PURPOSE_TRAY_FLOOR,
    HomographyCatalog,
    LayerDraft,
    LayerRef,
    LayerScope,
)
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.robot.client import RobotClient  # noqa: E402
from embodied_agent.robot.pose import RobotPose  # noqa: E402
from embodied_agent.robot.service import RobotService  # noqa: E402
from embodied_agent.robot.waypoint import WaypointManager  # noqa: E402
from embodied_agent.speech.announcer import Announcer  # noqa: E402
from embodied_agent.transform.coordinate import CoordinateTransform  # noqa: E402
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend  # noqa: E402
from embodied_agent.vision.opencv.color_profile import ColorProfileStore  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService  # noqa: E402
from embodied_agent.vision.opencv.homography import HomographyModel  # noqa: E402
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


DATASET = Path(__file__).resolve().parents[1] / "data" / "pack4_task2"

# AI 连接参数读真实 .env（本机 LM Studio http://127.0.0.1:1234/v1，unsloth/qwen3.5-2b）；
# 业务 config 用 AppConfig(_env_file=None) 显式构造，保证回放确定性（不受本机 .env 漂移影响）
_LIVE = AppConfig()

# 录制当次 AI 从任务卡解析出的 6 步（timeline.json recap 事件原样）
EXPECTED_PLACED = {"橙": "绿", "绿": "黄", "红": "紫", "紫": "红", "黄": "蓝", "蓝": "橙"}
# 建图位姿去重（issue #187）后业务不再在被去重的站位拍照：pack4 的 left/right==home，
# right 与 left 重复被去重 → 建图 36→24，回放池按新 CAPTURE 序列剔除 12 张；
# 站位外循环 + 一图多色（issue #208）后建图每站位只拍一张：24→4，再剔除 20 张冗余录制照；
# 单站位槽侧建档（issue #341，ADR 0014）后建图段只剩目标区主观察位一帧：4→1，
# 源区两张 + 目标 left 共 3 张录制照随之剔除（块侧不建图，槽侧单站位）
_RECORDED_CAPTURES = 43  # 过滤后录制照片：1 任务卡 + 24 建图 + 18 抓放复测
_MAPPING_STATION_WAYPOINTS = ["target_area_obs"]  # issue #341：建档唯二消费者帧（任务卡之外）
EXPECTED_CAPTURES = 20  # 池消费数：1 任务卡 + 1 建图（issue #341 单站位）+ 18 抓放复测（#273 复检升级后单帧）
_STEP_CAPTURES = 18  # 6 步 × [托盘照, 物块照, 复测照]（issue #188 换序后的新序列）


def _dedup_skipped_waypoints() -> set[str]:
    """与 src 建图位姿去重（_STATION_DEDUP_M）同口径：数据集点位中与前序站位重复的被跳过。"""
    import math

    wp = json.loads((DATASET / "waypoints.json").read_text(encoding="utf-8"))
    groups = [
        ["source_area_obs", "source_area_left", "source_area_right"],
        ["target_area_obs", "target_area_left", "target_area_right"],
    ]
    skipped: set[str] = set()
    for group in groups:
        visited: list[tuple[float, float, float]] = []
        for name in group:
            w = wp.get(name)
            if w is None:
                continue
            pos = (w["x"], w["y"], w["z"])
            if any(math.dist(pos, v) < 0.02 for v in visited):
                skipped.add(name)
            else:
                visited.append(pos)
    return skipped


def _reordered_capture_order() -> tuple[list[str], set[str]]:
    """按业务新 CAPTURE 事件序重剪回放池：返回 (重排后文件名序, 剔除的冗余建图照)。

    任务卡不变；建图段（issue #341 单站位槽侧建档）只剩目标区主观察位一帧——取该站位
    首张录制照，其余 23 张（源区全部 + 目标 left + 同色冗余）经 drop_filenames 剔除；
    抓放复测段（末尾 18 张）每步录制序 [物块照, 托盘照, 复测照] 重剪为新业务序
    [托盘照, 物块照, 复测照]。复检升级为块落槽验证（issue #273）后业务每步实际消费
    [托盘照, 物块照, 复测照]——首帧检出块即定结论，不再喂第二帧
    （旧 #193 双帧确认的 repeat_filenames 随之退役）。
    """
    skip = _dedup_skipped_waypoints()
    timeline = json.loads((DATASET / "timeline.json").read_text(encoding="utf-8"))
    photos = sorted(
        (p for p in timeline["photos"] if p.get("capture_event_idx") is not None and p.get("waypoint") not in skip),
        key=lambda p: p["capture_event_idx"],
    )
    assert len(photos) == _RECORDED_CAPTURES
    head, steps = photos[:-_STEP_CAPTURES], photos[-_STEP_CAPTURES:]
    card, mapping = head[0], head[1:]
    assert card["waypoint"] == "task_card_obs", f"录制序假设破坏（任务卡照）: {card}"
    # 建图段（issue #341）：只留目标区主观察位首张录制照（单站位一帧六槽建档）
    kept_mapping = []
    for wp in _MAPPING_STATION_WAYPOINTS:
        kept_mapping.append(next(p for p in mapping if p["waypoint"] == wp))
    drop_filenames = {p["filename"] for p in mapping} - {p["filename"] for p in kept_mapping}
    assert len(drop_filenames) == 23  # 24 张建图录制照只留 1 张（目标区主观察位首张）
    reordered = [card, *kept_mapping]
    for i in range(0, _STEP_CAPTURES, 3):
        block, tray, retest = steps[i : i + 3]
        assert block["waypoint"] == "source_area_obs", f"录制序假设破坏（物块照）: {block}"
        assert tray["waypoint"] == "target_area_obs" and retest["waypoint"] == "target_area_obs", (
            f"录制序假设破坏（托盘/复测照）: {tray}, {retest}"
        )
        reordered.extend([tray, block, retest])
    return [p["filename"] for p in reordered], drop_filenames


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


@asynccontextmanager
async def build_replay_stack(tmp_path, pool_loader):
    """全栈回放栈：VM 冒烟 + aubo 冒烟 + 真实业务服务对象（组装方式对齐 cli.serve 生产路径）。

    pool_loader(vm_server) 注入回放池——各测试按业务 CAPTURE 事件序自定义照片序列
    （出视野搜索场景见 test_e2e_replay_search.py，issue #341）。
    """
    image_dir = tmp_path / "images"
    image_dir.mkdir()
    vm_server = smoke.VmSmokeServer(
        ("127.0.0.1", 0), smoke.Scene({}), "block", image_dir=str(image_dir), backend="opencv"
    )
    pool_loader(vm_server)
    vm_thread = threading.Thread(target=vm_server.serve_forever, daemon=True)
    vm_thread.start()
    vm_port = vm_server.server_address[1]

    # ── aubo 冒烟：初始位姿 = 测试集 home（录制当次的真实原点） ──
    waypoint_data = json.loads((DATASET / "waypoints.json").read_text(encoding="utf-8"))
    wp = waypoint_data["home"]
    home_pose = [wp["x"], wp["y"], wp["z"], wp["qw"], wp["qx"], wp["qy"], wp["qz"]]
    arm_state = ArmState(pose=list(home_pose))
    arm_server = await start_tcp_server(arm_state, "127.0.0.1", 0)
    robot_port = arm_server.sockets[0].getsockname()[1]

    # ── 业务配置：确定性回放（不读本机 .env），录制当次为 3 点采样 ──
    config = AppConfig(_env_file=None)
    config.vision_backend = "opencv"
    config.capture_positions = 3  # 录制当次开了 3 点采样建图（timeline 含 left/right 采样照）
    config.image_dir = str(image_dir)  # 与 VM 冒烟共享目录语义
    config.speech_assets_dir = str(tmp_path)  # 语音 mock 只记路径不读文件
    config.vision_timeout = 3.0

    # ── 真实客户端与服务对象（组装方式对齐 cli.serve 的生产路径） ──
    vm_client = VmClient("127.0.0.1", vm_port, timeout=config.vision_timeout, image_dir=str(image_dir))
    robot_client = RobotClient("127.0.0.1", robot_port, timeout=5.0)
    transform = CoordinateTransform(config)
    workspace = AssemblyWorkspace(_FakeCompensation())

    # 录制矩阵通过生产 HomographyCatalog 发布为 schema v2 测试层；生产运行时不兼容旧层。
    legacy_homography = DATASET / "calibration" / "homography"
    homography_dir = tmp_path / "homography"
    catalog = HomographyCatalog(homography_dir)
    for relative, purpose in (
        (Path("source_area_obs/01.json"), None),
        (Path("target_area_obs/tray_floor/01.json"), PURPOSE_TRAY_FLOOR),
        (Path("target_area_obs/tray_block_top/01.json"), PURPOSE_TRAY_BLOCK_TOP),
    ):
        data = json.loads((legacy_homography / relative).read_text(encoding="utf-8"))
        pose_data = waypoint_data[data["waypoint"]]
        catalog.publish(
            LayerDraft(
                LayerRef(LayerScope(data["waypoint"], purpose), data["layer"]),
                HomographyModel.from_matrix(
                    np.asarray(data["matrix"], dtype=np.float64),
                    reprojection_error=data["reprojection_error_px"],
                    point_count=data["point_count"],
                ),
                anchor_z=data["anchor_z"],
                calibration_pose=RobotPose(**{key: pose_data[key] for key in ("x", "y", "z", "qw", "qx", "qy", "qz")}),
            )
        )

    # OpenCV 检测后端：测试集新 schema Homography + 颜色档案，生产同款 load_all
    detection = DetectionService(color_profiles=ColorProfileStore(base_dir=DATASET / "calibration" / "colors"))
    backend = OpenCVDetectBackend.load_all(
        base_dir=homography_dir,
        image_dir=str(image_dir),
        vm_client=vm_client,
        detection=detection,
    )

    waypoints = WaypointManager(file_path=str(DATASET / "waypoints.json"))

    # 真实 AI：任务卡解析真实发生（离线时本文件整体跳过）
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
    # 与 cli.serve 生产装配对齐：板位姿跟随 + 反应式视觉搜索都接线（issue #341）
    from embodied_agent.agent.tasks.board_follow import BoardPoseFollower
    from embodied_agent.agent.tasks.visual_search import VisualSearcher

    ctx.board_follow = BoardPoseFollower(ctx)
    ctx.visual_search = VisualSearcher(ctx)

    try:
        yield {
            "ctx": ctx,
            "vm_server": vm_server,
            "arm_state": arm_state,
            "evidence_dir": tmp_path / "evidence",
        }
    finally:
        await vm_client.disconnect()
        await robot_client.disconnect()
        arm_server.close()
        vm_server.shutdown()
        vm_server.server_close()
        vm_thread.join(timeout=2)


@pytest_asyncio.fixture
async def replay_stack(tmp_path):
    """全栈回放：默认池 = 任务卡 + 单站位建图 + 18 抓放复测（按 #188 新序重剪）。"""

    def _load_pool(vm_server):
        capture_order, drop_filenames = _reordered_capture_order()
        pool_state = load_replay_pool(
            vm_server,
            DATASET,
            skip_waypoints=_dedup_skipped_waypoints(),
            drop_filenames=drop_filenames,
            order=capture_order,
        )
        assert pool_state["total"] == EXPECTED_CAPTURES

    async with build_replay_stack(tmp_path, _load_pool) as stack:
        yield stack


class TestE2EReplayPack4Task2:
    @pytest.mark.asyncio
    # e2e 特例（仓规单测试 <5s/硬上限 120s 的正当豁免）：真实 LM Studio 跑意图判断 +
    # 任务卡多模态解析（思考型 2B 模型，实测当次解析 ~12s），叠加 29 次 CAPTURE 与
    # 23 张真实照片的 OpenCV 检测，整链路必然超过 5s；放宽到 180s 覆盖模型冷启动抖动。
    @pytest.mark.timeout(180)
    async def test_full_replay_six_blocks_into_trays(self, replay_stack):
        """文本注入"开始任务二"，回放第 4 包全流程：6 个方块按序入托盘。"""
        ctx = replay_stack["ctx"]
        vm_server = replay_stack["vm_server"]
        arm_state = replay_stack["arm_state"]

        orch = AgentOrchestrator(ctx)
        await orch.handle_text_command("开始任务二")
        assert orch._current_task is not None, "文本注入未触发任务（意图判断未命中 task2）"
        await orch._current_task

        # ── 任务返回成功 ──
        assert orch.task2_done is True, f"任务未成功完成，语音留痕: {ctx.speech.spoken}"
        await ctx.announcer.wait_idle()  # 播报经 Announcer 异步串行播出（issue #340）

        # ── workspace.placement_of：6 个方块→托盘映射，与录制当次 AI 解析一致 ──
        assert all(ctx.workspace.placement_of(block) == tray for block, tray in EXPECTED_PLACED.items())
        assert len(ctx.workspace.placed_exclusions()) == 6

        # ── 复测全部通过（无"放置异常"播报） ──
        assert not any("放置异常" in text for text in ctx.speech.spoken)

        # ── aubo 冒烟指令日志：GRIP×6、RELEASE×12（release() 双发兜底，每次调用发 2 条，issue #207）──
        commands = [entry["command"] for entry in arm_state.command_log]
        assert commands.count("GRIP") == 6
        assert commands.count("RELEASE") == 12

        # ── VM 回放池：20 条按新序（任务卡→建图 1 张一图六槽→每步[托盘,物块,复测]）全部消费 ──
        assert vm_server.pool_index > 10
        assert vm_server.pool_index == EXPECTED_CAPTURES

        # ── 关键中间事件：任务卡照片被拍摄且 AI parse_assembly 被调用 ──
        evidence_files = [f.name for f in replay_stack["evidence_dir"].glob("*")]
        assert any(name.startswith("taskcard2_") for name in evidence_files)  # 任务卡照片落盘
        assert any(name.startswith("ai_raw_assembly_") for name in evidence_files)  # parse_assembly 原始响应
        assert any(name.startswith("assembly_") for name in evidence_files)  # 解析出的指令 JSON
        assert any(name.startswith("report_task2_") for name in evidence_files)  # 完成报告

        # ── 总起句 + 步首预告（issue #340）：总起恰好一句含"共 6 步"；
        # 分句每步恰好一次、按任务序完整覆盖 6 条指令（任务书"复述指令内容"）──
        opening = [s for s in ctx.speech.spoken if "装配指令" in s]
        assert opening == ["识别完成，我将执行以下装配指令，共 6 步。"]
        previews = [s for s in ctx.speech.spoken if s.startswith("第") and "放到" in s]
        assert previews == [
            f"第{seq}步，把{block}方块放到{tray}托盘上。"
            for seq, (block, tray) in enumerate(EXPECTED_PLACED.items(), start=1)
        ]
