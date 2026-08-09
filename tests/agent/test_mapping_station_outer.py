"""站位外循环 + 一图多色建图测试（issue #208）。

根因：旧建图实现是颜色外循环 × 站位内循环，每（颜色, 站位）组合都
goto + detect，6 色 × 3 站位 × 2 区最多 36 次移动（现场实测约 18 次往返）。
修复：站位外循环——每站位移动一次、拍一张照、同帧识别该区域全部待测色，
移动次数 = 去重后有效站位数（每区 ≤3，两区 ≤6），与颜色数解耦。

本文件断言：
- goto 次数 == 去重后有效站位数（核心，不再随颜色数增长）；
- OpenCV 后端每站位只走一次一图多色检测（detect_colors），不走单色 detect；
- 相同视觉输入下建图结果（world.mapped）与旧逻辑口径一致（同色同站位样本集 → 合理性门 → 平均）；
- 退化治理（#187）在新结构下仍生效：发散样本拒绝、重复站位去重（无效位姿拒往由
  test_mapping_guard.py 覆盖）；
- VM 后端行为不变：协议一次请求一个色，仍逐色逐站位 detect（detect_count pinning）。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from embodied_agent.agent.tasks.assembly_position_prior import AssemblyPositionPriorBuilder
from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.ai.models import AssemblyTask
from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.colors import ZH_TO_EN
from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.opencv.backend import OpenCVDetectBackend, OpenCVDetectionBatch
from embodied_agent.vision.opencv.color_profile import ColorProfileStore, ColorSample
from embodied_agent.vision.service import VisionService

# 复用 test_agent_flow 的 Mock 群（tests/agent 目录入 sys.path，同 test_mapping_guard 惯例）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agent_flow import make_ctx  # noqa: E402

# 每区 3 个互异有效站位（obs 由 make_ctx 示教，left/right 本文件示教）
_STATIONS = {
    "source": [(0.30, -0.20), (0.40, -0.20), (0.20, -0.20)],  # obs / left / right
    "target": [(0.30, 0.40), (0.40, 0.40), (0.20, 0.40)],
}
# 同色同站位样本抖动（< 5cm 合理性门）：obs / left / right 的偏移
_OFFSETS = [(0.0, 0.0), (0.010, 0.004), (-0.010, -0.006)]


def _teach_distinct_stations(ctx) -> None:
    for area in ("source", "target"):
        obs = ctx.robot._waypoints.get(f"{area}_area_obs")
        ctx.robot._waypoints.set(f"{area}_area_left", RobotPose(x=obs.x + 0.1, y=obs.y, z=obs.z, qw=1.0))
        ctx.robot._waypoints.set(f"{area}_area_right", RobotPose(x=obs.x - 0.1, y=obs.y, z=obs.z, qw=1.0))


def _mapped_obj(key: str) -> WorkspaceObject:
    kind, color = key.split("_", 1)
    return WorkspaceObject.block(color) if kind == "B" else WorkspaceObject.tray(color)


def _mapped_xy(workspace, key: str) -> tuple[float, float]:
    return workspace.prior_positions(_mapped_obj(key))[0]


def _sample_xy(area: str, station_idx: int, color: str, *, polluted: bool = False) -> tuple[float, float]:
    """确定性样本坐标：各色各站位不同（加偏移模拟实测抖动），B/T 两区基底拉开避免巧合重叠。"""
    idx = list(ZH_TO_EN).index(color)
    base = (0.10 + 0.02 * idx, -0.05 + 0.01 * idx) if area == "source" else (0.45 + 0.02 * idx, 0.30 + 0.01 * idx)
    offset = (0.20, 0.20) if polluted else _OFFSETS[station_idx]  # polluted = 发散样本（>5cm 门）
    return (base[0] + offset[0], base[1] + offset[1])


class FakeMultiColorBackend(OpenCVDetectBackend):
    """OpenCV 测试 adapter：按 (站位位姿, 颜色) 返回预设绝对坐标。

    detect_colors（一图多色）每站位只应被调一次；单色 detect / detect_with_evidence
    在站位外循环建图路径下不得再被调用（被调即断言失败）。
    """

    def __init__(self, color_profiles: ColorProfileStore, base_dir: Path, polluted: tuple[str, str] | None = None):
        super().__init__(color_profiles=color_profiles, base_dir=base_dir)
        # polluted: (area, color) —— 该色在 right 站位返回发散样本（模拟拍到区域外同色物体）
        self._polluted = polluted
        self.multi_calls: list[tuple[str, tuple[str, ...], str | None]] = []  # (waypoint, colors, purpose)

    def place_anchor_z(self, waypoint):
        return 0.24

    async def detect(self, color, waypoint, capture_pose, *, layer=None, purpose=None):
        raise AssertionError("站位外循环建图不得走单色 detect（应走 detect_colors 一图多色）")

    async def detect_with_evidence(self, color, waypoint, capture_pose, *, layer=None, purpose=None):
        raise AssertionError("站位外循环建图不得走单色 detect_with_evidence（应走 detect_colors 一图多色）")

    async def detect_colors(self, colors, waypoint, capture_pose, *, layer=None, purpose=None):
        self.multi_calls.append((waypoint, tuple(colors), purpose))
        # 由拍照位姿反推站位（calib_wp 三站位共用，站位差异体现在 capture_pose 上）
        area = "source" if capture_pose.y < 0 else "target"
        station_idx = min(
            range(3),
            key=lambda i: abs(_STATIONS[area][i][0] - capture_pose.x) + abs(_STATIONS[area][i][1] - capture_pose.y),
        )
        batches = {}
        for color in colors:
            is_polluted = self._polluted == (area, color) and station_idx == 2
            x, y = _sample_xy(area, station_idx, color, polluted=is_polluted)
            batches[color] = OpenCVDetectionBatch(
                objects=[VisionObject(x=x, y=y, z=0.23, angle=0.0, capture_pose=capture_pose)],
                detections=[],
                image_path="fake.jpeg",
                layer="default",
                purpose=purpose,
            )
        return batches


def _make_opencv_ctx(tmp_path, *, polluted=None, calibrated=True, profile_colors=None):
    """make_ctx 基础上换成 OpenCV 测试 adapter（走一图多色路径）。"""
    ctx, vm, robot = make_ctx(tmp_path)
    ctx.config.vision_backend = "opencv"
    color_profiles = ColorProfileStore(base_dir=tmp_path / "colors")
    if calibrated:
        sample = ColorSample(ranges=[{"H": (0, 10), "S": (80, 255), "V": (80, 255)}], area=1000)
        selected = profile_colors or {
            "source_area_obs": set(ZH_TO_EN.values()),
            "target_area_obs": set(ZH_TO_EN.values()),
        }
        for waypoint in ("source_area_obs", "target_area_obs"):
            for color in selected.get(waypoint, set()):
                color_profiles.add_sample(waypoint, color, sample)
    backend = FakeMultiColorBackend(color_profiles, tmp_path / "homography", polluted=polluted)
    ctx.vision = VisionService(vm, backend)
    return ctx, robot, backend


def _expected_mapped(area: str, colors, *, polluted_color: str | None = None) -> dict[str, tuple[float, float]]:
    """旧逻辑口径的期望建图结果：同色样本集（站位序）→ 合理性门 → 平均。"""
    prefix = "source" if area == "B" else "target"
    expected = {}
    for color in colors:
        samples = [
            _sample_xy(prefix, station_idx, color, polluted=(color == polluted_color and station_idx == 2))
            for station_idx in range(3)
        ]
        accepted = samples[:2] if color == polluted_color else samples
        expected[f"{area}_{color}"] = (
            sum(s[0] for s in accepted) / len(accepted),
            sum(s[1] for s in accepted) / len(accepted),
        )
    return expected


class TestStationOuterMapping:
    """issue #208：站位外循环 + 一图多色。"""

    @pytest.mark.asyncio
    async def test_goto_count_equals_deduped_stations_vm_backend_unchanged(self, tmp_path):
        """核心：goto 次数 == 去重后有效站位数（每区 3，两区 6），不再 = 颜色数×站位数。

        VM 后端行为不变（协议一次请求一个色）：建图期间 detect_objects 仍逐色逐站位
        调用 6 色 × 3 站位 × 2 区 = 36 次（移动少了，VM 拍照/检测次数不变）。
        """
        ctx, vm, robot = make_ctx(tmp_path)
        _teach_distinct_stations(ctx)

        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        assert robot.commands.count("MOVEJ") == 6
        assert vm.detect_count == 36  # VM 后端逐色旧路径 pinning
        assert ctx.workspace.mapped_count() == 12

    @pytest.mark.asyncio
    async def test_opencv_one_multi_color_detect_per_station(self, tmp_path):
        """OpenCV 后端：每站位只走一次一图多色检测（=每站位一拍照），不走单色 detect。"""
        ctx, robot, backend = _make_opencv_ctx(tmp_path)
        _teach_distinct_stations(ctx)

        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        assert robot.commands.count("MOVEJ") == 6  # 移动次数与颜色数解耦
        assert len(backend.multi_calls) == 6  # 每站位一次 detect_colors（旧结构为 36 次单色 detect）
        all_colors = tuple(ZH_TO_EN)
        for waypoint, colors, purpose in backend.multi_calls:
            assert colors == all_colors  # 同帧识别该区域全部待测色
            assert waypoint in ("source_area_obs", "target_area_obs")  # 采样位复用主观察位标定层
        # B 区无用途平铺；T 区按托盘底板层作用域（与 detect_trays 业务路径一致）
        assert [c[2] for c in backend.multi_calls[:3]] == [None, None, None]
        assert [c[2] for c in backend.multi_calls[3:]] == ["tray_floor"] * 3

    @pytest.mark.asyncio
    async def test_opencv_without_color_profiles_does_not_build_position_prior(self, tmp_path):
        """本地颜色经验缺失时不采纳默认 HSV 结果，但不抛错阻断任务。"""
        ctx, robot, backend = _make_opencv_ctx(tmp_path, calibrated=False)
        _teach_distinct_stations(ctx)

        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        assert ctx.workspace.mapped_count() == 0
        assert robot.commands.count("MOVEJ") == 0
        assert backend.multi_calls == []

    @pytest.mark.asyncio
    async def test_missing_profile_skips_only_that_color_without_requiring_all_six(self, tmp_path):
        """位置先验允许部分颜色经验：已有档案照常建，缺档案颜色单独跳过。"""
        ctx, robot, _ = _make_opencv_ctx(
            tmp_path,
            profile_colors={"source_area_obs": {"RED"}, "target_area_obs": set()},
        )
        _teach_distinct_stations(ctx)

        await AssemblyPositionPriorBuilder(ctx).build(
            [AssemblyTask(seq=1, block_color="红", target_color="绿")],
            motion=await ctx.motion.start_task2(),
        )

        assert ctx.workspace.mapped_count() == 1
        assert ctx.workspace.prior_positions(WorkspaceObject.block("红"))
        assert robot.commands.count("MOVEJ") == 3

    @pytest.mark.asyncio
    async def test_mapping_results_equivalent_to_old_logic(self, tmp_path):
        """相同视觉输入下建图结果与旧逻辑口径一致：逐键断言 12 个基准坐标。"""
        ctx, _, _ = _make_opencv_ctx(tmp_path)
        _teach_distinct_stations(ctx)

        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        expected = {**_expected_mapped("B", ZH_TO_EN), **_expected_mapped("T", ZH_TO_EN)}
        assert ctx.workspace.mapped_count() == len(expected)
        for key, (ex, ey) in expected.items():
            mx, my = _mapped_xy(ctx.workspace, key)
            assert mx == pytest.approx(ex, abs=1e-9), key
            assert my == pytest.approx(ey, abs=1e-9), key

    @pytest.mark.asyncio
    async def test_outlier_sample_rejected_in_station_outer_loop(self, tmp_path):
        """退化治理仍生效：right 站位的发散样本（>5cm）被拒，该色基准 = obs+left 两样本平均。"""
        ctx, _, _ = _make_opencv_ctx(tmp_path, polluted=("source", "绿"))
        _teach_distinct_stations(ctx)

        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        expected = _expected_mapped("B", ZH_TO_EN, polluted_color="绿")["B_绿"]
        assert _mapped_xy(ctx.workspace, "B_绿") == pytest.approx(expected, abs=1e-9)
        # 其余颜色不受影响（抽查 B_红 与 T_绿 仍为三样本平均）
        assert _mapped_xy(ctx.workspace, "B_红") == pytest.approx(_expected_mapped("B", ["红"])["B_红"], abs=1e-9)
        assert _mapped_xy(ctx.workspace, "T_绿") == pytest.approx(_expected_mapped("T", ["绿"])["T_绿"], abs=1e-9)
        assert ctx.workspace.mapped_count() == 12

    @pytest.mark.asyncio
    async def test_duplicate_station_deduped_in_station_outer_loop(self, tmp_path):
        """退化治理仍生效：right 与 left 同位姿 → 去重只去一次，goto/detect_colors 各 4 次。"""
        ctx, robot, backend = _make_opencv_ctx(tmp_path)
        home = RobotPose(x=-0.643, y=-0.208, z=0.440, qw=1.0)
        for area in ("source", "target"):
            ctx.robot._waypoints.set(f"{area}_area_left", home)
            ctx.robot._waypoints.set(f"{area}_area_right", home)

        await AssemblyPositionPriorBuilder(ctx).build(motion=await ctx.motion.start_task2())

        assert robot.commands.count("MOVEJ") == 4  # 每区 obs+left（right 去重）
        assert len(backend.multi_calls) == 4
        assert ctx.workspace.mapped_count() == 12  # 建图结果仍完整（去重而非关闭，issue #187）
