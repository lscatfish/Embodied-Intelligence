"""tests/embodied_agent/replay 共享回放基座（issue #361）：fake、数据集常量、全栈回放栈全仓各一份。

- `_FakeCompensation` / `ReplaySpeech`：原 test_e2e_replay.py 与 test_e2e_replay_task1.py
  两处复刻（父地图 #354 决议已核查逐字节一致），收编为此处唯一定义，三文件统一引用；
- `build_replay_stack`：task1 的独立复刻栈构建与 e2e 版统一为一份（三条 e2e 共用
  同一数据集目录，task1 池只装任务卡照片）。
  全局相机模型统一经 testkit 合成模型发布到 CameraModelStore（#590 单文件、参考姿态
  钉为目标区真机点位以过朝向闸）；任务 1 全程不跑检测，流程与断言不受影响）；
- 栈维持 function 级（不共享），可重置性验证结论（证据见 issue #361 与 PR 正文）：
  每测改写的状态清单——vm_server.pool_index/custom_pool（重置 = commit_replay_pool 重载
  全量照片 read_bytes，恰是栈构建成本主体）、arm_state.pose/command_log（有
  set_pose/clear 可洗）、workspace（有 reset_game 可洗）、ReplaySpeech.spoken/files
  （可清）、EvidenceStore 目录（跨用例互见证据文件）、Announcer._queue/_worker
  （绑事件循环，无重置 API）。且三个 e2e 文件各只有 1 个用例、回放池内容互异
  （task2 重剪 20 张 / task1 仅任务卡 1 张 / search 合成 24 张），module 级共享在同
  worker 内零收益、跨文件共享必须重载池——共享前提不成立，退回 function 级。
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import cv2
import numpy as np
import pytest_asyncio

# 让 tools/ 可 import（与 tests/embodied_agent/e2e、tests/embodied_agent/replay 既有惯例一致）
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "tools"))
# 跨目录导入测试工具（tests/vision 共享，同 tools 测试纪律）
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "vision"))

# vm_smoke_server 经 main.py 加载（dataclass 需要 sys.modules 可查找，同 test_smoke_replay 惯例）
_spec = importlib.util.spec_from_file_location(
    "vm_smoke_main", Path(__file__).resolve().parents[3] / "tools" / "vm_smoke_server" / "main.py"
)
smoke = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = smoke
_spec.loader.exec_module(smoke)

from aubo_smoke_server.server import start_tcp_server  # noqa: E402
from aubo_smoke_server.state import ArmState  # noqa: E402
from vm_smoke_server.replay import load_replay_pool  # noqa: E402

from embodied_agent.agent.context import AgentContext  # noqa: E402
from embodied_agent.agent.evidence import EvidenceStore  # noqa: E402
from embodied_agent.agent.tasks.observation_stations import ObservationStationStore  # noqa: E402
from embodied_agent.agent.workspace import AssemblyWorkspace  # noqa: E402
from embodied_agent.ai.client import AIClient  # noqa: E402
from embodied_agent.calibration.camera_model_store import CameraModelStore  # noqa: E402
from embodied_agent.config import AppConfig  # noqa: E402
from embodied_agent.motion.configuration import MotionConfigurationRepository  # noqa: E402
from embodied_agent.motion.executor import MotionManager  # noqa: E402
from embodied_agent.robot.client import RobotClient  # noqa: E402
from embodied_agent.robot.service import RobotService  # noqa: E402
from embodied_agent.robot.waypoint import (  # noqa: E402
    SOURCE_AREA_OBS,
    TARGET_AREA_OBS,
    TASK_CARD_OBS,
    WaypointManager,
)
from embodied_agent.speech.announcer import Announcer  # noqa: E402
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


# 数据集目录：e2e 回放用途的旧 pack4 已退役（#573；检测回归照片资产仍保留在
# pack4_task2/），目录常量指向未来新数据包的占位名——
# 新包采集入库后重命名此处即可，三条 e2e 的 skipif 会自动放行。
DATASET = Path(__file__).resolve().parents[1] / "data" / "replay_task2"

# AI 连接参数读真实 .env（本机 LM Studio http://127.0.0.1:1234/v1，unsloth/qwen3.5-2b）；
# 业务 config 用 AppConfig(_env_file=None) 显式构造，保证回放确定性（不受本机 .env 漂移影响）
_LIVE = AppConfig()

# 录制当次 AI 从任务卡解析出的 6 步（timeline.json recap 事件原样）
EXPECTED_PLACED = {"橙": "绿", "绿": "黄", "红": "紫", "紫": "红", "黄": "蓝", "蓝": "橙"}

# 池消费数断言基准（与下方 fixture 的装载校验同源，集中此处避免两处漂移）：
EXPECTED_CAPTURES = (
    20  # 1 任务卡 + 1 建图（issue #341 单站位）+ 18 抓放复测（#273 复检升级后单帧）；新数据包录制后按实际重锁
)
TASK1_EXPECTED_CAPTURES = 1  # 任务 1 全程只在 scene_obs 拍一次任务卡（pack2 录制当次 timeline 提取）
SEARCH_EXPECTED_CAPTURES = (
    24  # 出视野：1 任务卡 + 1 建图 + 步1[黑,黑,托盘重拍,物块,复测] + 步2[托盘,黑,黑,物块重拍,复测] + 步3~6×3
)

# 建图位姿去重（issue #187）后业务不再在被去重的站位拍照：录制包的 left/right==home，
# right 与 left 重复被去重 → 建图 36→24，回放池按新 CAPTURE 序列剔除 12 张；
# 站位外循环 + 一图多色（issue #208）后建图每站位只拍一张：24→4，再剔除 20 张冗余录制照；
# 单站位槽侧建档（issue #341，ADR 0014）后建图段只剩目标区主观察位一帧：4→1，
# 源区两张 + 目标 left 共 3 张录制照随之剔除（块侧不建图，槽侧单站位）
_RECORDED_CAPTURES = 43  # 过滤后录制照片：1 任务卡 + 24 建图 + 18 抓放复测
_MAPPING_STATION_WAYPOINTS = [TARGET_AREA_OBS]  # issue #341：建档唯二消费者帧（任务卡之外）
_STEP_CAPTURES = 18  # 6 步 × [托盘照, 物块照, 复测照]（issue #188 换序后的新序列）
_DROPPED_CAPTURES = 23  # 建图段剔除的冗余录制照数：24 张建图录制照只留主观察位首张（见 _reordered_capture_order）

# DEFAULT_WAYPOINTS 模板键「home」无常量可导（生产只此字面量，见 robot.waypoint 模块），
# 本地单点定义、全文件引用（同 testkit_data 对 home/spare_* 的处理口径）
HOME_WAYPOINT = "home"


def _dedup_skipped_waypoints() -> set[str]:
    """与 src 建图位姿去重（_STATION_DEDUP_M）同口径：数据集点位中与前序站位重复的被跳过。"""
    import math

    wp = json.loads((DATASET / "waypoints.json").read_text(encoding="utf-8"))
    groups = [
        [SOURCE_AREA_OBS, "source_area_left", "source_area_right"],
        [TARGET_AREA_OBS, "target_area_left", "target_area_right"],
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
    assert card["waypoint"] == TASK_CARD_OBS, f"录制序假设破坏（任务卡照）: {card}"
    # 建图段（issue #341）：只留目标区主观察位首张录制照（单站位一帧六槽建档）
    kept_mapping = []
    for wp in _MAPPING_STATION_WAYPOINTS:
        kept_mapping.append(next(p for p in mapping if p["waypoint"] == wp))
    drop_filenames = {p["filename"] for p in mapping} - {p["filename"] for p in kept_mapping}
    assert len(drop_filenames) == _DROPPED_CAPTURES  # 24 张建图录制照只留 1 张（目标区主观察位首张）
    reordered = [card, *kept_mapping]
    for i in range(0, _STEP_CAPTURES, 3):
        block, tray, retest = steps[i : i + 3]
        assert block["waypoint"] == SOURCE_AREA_OBS, f"录制序假设破坏（物块照）: {block}"
        assert tray["waypoint"] == TARGET_AREA_OBS and retest["waypoint"] == TARGET_AREA_OBS, (
            f"录制序假设破坏（托盘/复测照）: {tray}, {retest}"
        )
        reordered.extend([tray, block, retest])
    return [p["filename"] for p in reordered], drop_filenames


def _search_dataset(tmp_path: Path) -> Path:
    """构造自定义回放数据集：必要录制照复制 + 4 张合成黑帧，capture_event_idx 重编号即喂图序。

    录制序每步为 [物块, 托盘, 复测]，业务新序（#188）为 [托盘, 物块, 复测]——重剪同
    test_e2e_replay；黑帧插在指定现拍位：步1 托盘现拍黑×2（现拍 + 搜索首拍），
    步2 物块现拍黑×2，重拍帧均为该站位真实录制照。
    """
    timeline = json.loads((DATASET / "timeline.json").read_text(encoding="utf-8"))
    photos = sorted(
        (p for p in timeline["photos"] if p.get("capture_event_idx") is not None),
        key=lambda p: p["capture_event_idx"],
    )
    card = photos[0]
    mapping = next(p for p in photos[1:] if p["waypoint"] == TARGET_AREA_OBS)
    steps = photos[-_STEP_CAPTURES:]

    # 业务 CAPTURE 序重组（步内 [托盘, 物块, 复测]，黑帧插在指定现拍位）
    black_names = ["black_1.jpg", "black_2.jpg", "black_3.jpg", "black_4.jpg"]
    sequence = [card, mapping]
    step1 = steps[0:3]
    step2 = steps[3:6]
    # 步1：托盘现拍出视野——[黑, 黑, 托盘照, 物块照, 复测照]
    sequence += [black_names[0], black_names[1], step1[1], step1[0], step1[2]]
    # 步2：物块现拍出视野——[托盘照, 黑, 黑, 物块照, 复测照]
    sequence += [step2[1], black_names[2], black_names[3], step2[0], step2[2]]
    for i in range(6, _STEP_CAPTURES, 3):
        block, tray, retest = steps[i : i + 3]
        sequence += [tray, block, retest]
    assert len(sequence) == SEARCH_EXPECTED_CAPTURES

    ds = tmp_path / "search_dataset"
    (ds / "photos").mkdir(parents=True)
    entries = []
    ref_entry = dict(card)
    for idx, item in enumerate(sequence):
        if isinstance(item, str):
            # 合成黑帧：与录制照同分辨率，零检出（瞬时遮挡的忠实模拟）
            sample = cv2.imread(str(DATASET / "photos" / card["filename"]))
            cv2.imwrite(str(ds / "photos" / item), np.zeros_like(sample))
            entry = {**ref_entry, "filename": item, "waypoint": SOURCE_AREA_OBS, "capture_event_idx": idx}
        else:
            # tmp 与仓库可能跨盘（Win32 硬链不支持跨驱动器），复制即可
            shutil.copy(DATASET / "photos" / item["filename"], ds / "photos" / item["filename"])
            entry = {**item, "capture_event_idx": idx}
        entries.append(entry)
    (ds / "timeline.json").write_text(json.dumps({"photos": entries}, ensure_ascii=False), encoding="utf-8")
    return ds


def _dataset_camera_model_store() -> CameraModelStore:
    """取数据集自带的 #590 全局相机模型文件（正向设计，不做旧数据兼容）。

    新数据包录制时标定会话自动产出 `calibration/camera_model.json`，随包入库；
    数据集缺失该文件（或整个数据集未采集）时，三条 e2e 的 skipif 已把执行挡在
    门外，走到这里即数据集不完整——显式报错（#573：回放用旧 pack4 已退役，
    回放兼容等新数据集采集，禁止用旧层格式拟合凑合）。
    """
    store = CameraModelStore(DATASET / "calibration" / "camera_model.json")
    if store.load() is None:
        raise FileNotFoundError(f"数据集缺少 calibration/camera_model.json（#590 全局相机模型）: {DATASET}")
    return store


@asynccontextmanager
async def build_replay_stack(tmp_path, dataset, pool_loader):
    """全栈回放栈：VM 冒烟 + aubo 冒烟 + 真实业务服务对象（组装方式对齐 cli.serve 生产路径）。

    dataset 为测试集目录（三条 e2e 共用，数据集待新采——#573）；pool_loader(vm_server)
    注入回放池——各测试按业务 CAPTURE 事件序自定义照片序列（出视野搜索场景见
    test_e2e_replay_search.py，issue #341）。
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
    waypoint_data = json.loads((dataset / "waypoints.json").read_text(encoding="utf-8"))
    wp = waypoint_data[HOME_WAYPOINT]
    home_pose = [wp["x"], wp["y"], wp["z"], wp["qw"], wp["qx"], wp["qy"], wp["qz"]]
    arm_state = ArmState(pose=list(home_pose))
    arm_server = await start_tcp_server(arm_state, "127.0.0.1", 0)
    robot_port = arm_server.sockets[0].getsockname()[1]

    # ── 业务配置：确定性回放（不读本机 .env），录制当次为 3 点采样 ──
    config = AppConfig(_env_file=None)
    config.vision_backend = "opencv"
    config.capture_positions = 3  # 录制当次开了 3 点采样建图（AppConfig 默认即 3，显式钉住防漂移）
    config.image_dir = str(image_dir)  # 与 VM 冒烟共享目录语义
    config.speech_assets_dir = str(tmp_path)  # 语音 mock 只记路径不读文件
    config.vision_timeout = 3.0

    # ── 真实客户端与服务对象（组装方式对齐 cli.serve 的生产路径） ──
    vm_client = VmClient("127.0.0.1", vm_port, timeout=config.vision_timeout, image_dir=str(image_dir))
    robot_client = RobotClient("127.0.0.1", robot_port, timeout=5.0)
    workspace = AssemblyWorkspace(_FakeCompensation())

    # 全局相机模型直接取数据集自带文件（正向设计）：新数据包录制时标定会话
    # 自动产出，解码天然在录制真值系；旧格式数据集不做兼容（#573——等新采集）。
    store = _dataset_camera_model_store()

    # OpenCV 检测后端：测试集颜色档案 + 全局相机模型 store（生产同款 load_all）
    detection = DetectionService(color_profiles=ColorProfileStore(base_dir=dataset / "calibration" / "colors"))
    backend = OpenCVDetectBackend.load_all(
        store,
        image_dir=str(image_dir),
        vm_client=vm_client,
        detection=detection,
    )

    waypoints = WaypointManager(file_path=str(dataset / "waypoints.json"))

    # 真实 AI：任务卡/场景解析真实发生（离线时对应测试文件整体跳过）
    ai = AIClient(
        base_url=_LIVE.ai_base_url,
        model=_LIVE.ai_model,
        max_tokens=_LIVE.ai_max_tokens,
        temperature=_LIVE.ai_temperature,
        timeout_s=_LIVE.ai_timeout_s,
        api_key=_LIVE.ai_api_key,
    )

    robot_service = RobotService(robot_client, waypoints, config)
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
        # 回放数据集仅含主观察位 + 重拍恢复（跨站位遍历由 step 级 Mock 测试覆盖），
        # 观测站位配置用默认空子点位即可
        stations=ObservationStationStore(str(tmp_path / "observation_stations.json")),
        gui=None,
        logger=None,
    )
    # 生产装配对齐（issue #429）：板位姿跟随 + 反应式视觉搜索由 registry 任务工厂
    # 经 ctx 核心服务构造期显式接线，不再后注入 ctx 字段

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
    """全栈回放（任务 2）：默认池 = 任务卡 + 单站位建图 + 18 抓放复测（按 #188 新序重剪）。"""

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

    async with build_replay_stack(tmp_path, DATASET, _load_pool) as stack:
        yield stack


@pytest_asyncio.fixture
async def task1_stack(tmp_path):
    """全栈回放（任务 1 场景识别）：池 = 任务卡照片 1 张（任务 1 全程只拍一次）。

    任务 1 只消费任务卡照，从数据集时间线取任务卡一张装池即可忠实回放
    （回放用旧 pack2/pack4 均已退役，#573——等新数据集采集）。
    """

    def _load_pool(vm_server):
        timeline = json.loads((DATASET / "timeline.json").read_text(encoding="utf-8"))
        photos = sorted(
            (p for p in timeline["photos"] if p.get("capture_event_idx") is not None),
            key=lambda p: p["capture_event_idx"],
        )
        card = photos[0]
        assert card["waypoint"] == TASK_CARD_OBS, f"录制序假设破坏（任务卡照）: {card}"
        drop = {p["filename"] for p in photos[1:]}
        pool_state = load_replay_pool(vm_server, DATASET, drop_filenames=drop, order=[card["filename"]])
        assert pool_state["total"] == TASK1_EXPECTED_CAPTURES

    async with build_replay_stack(tmp_path, DATASET, _load_pool) as stack:
        yield stack


@pytest_asyncio.fixture
async def search_stack(tmp_path):
    """全栈回放（pack4 出视野搜索）：池 = 出视野合成序列（黑帧 + 重拍帧）。"""
    dataset = _search_dataset(tmp_path)

    def _load_pool(vm_server):
        pool_state = load_replay_pool(vm_server, dataset)
        assert pool_state["total"] == SEARCH_EXPECTED_CAPTURES

    async with build_replay_stack(tmp_path, DATASET, _load_pool) as stack:
        yield stack
