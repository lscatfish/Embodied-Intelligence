"""vision-error 工具 CLI 入口（issue #255，issue #257 迁移至 tools/vision_error/）。

用法（仓库根目录下）：

    # 视觉误差自一致性测量（现场调试用，需机械臂 + VM 在线）
    uv run python tools/vision_error/main.py measure [--waypoint source_area_obs] [--shape grid3x3] \
        [--step-mm 25] [--ring-bounds 0.333,0.667] [--min-samples 5] [--output-root data/vision_error]

    # 视觉误差离线重算（算法 A/B，对存盘会话重新解算出对比报告）
    uv run python tools/vision_error/main.py recompute data/vision_error/<时间戳> \
        [--algorithm minarect] [--ring-bounds 0.333,0.667] [--min-samples 5]

原 CLI（embodied-agent debug vision-error / vision-error-recompute）的全部参数原样保留。
依赖 embodied_agent 公共能力（检测管线/单应/运动边界），经 uv 环境安装解析；
本工具按顶层模块导入同包文件（直接脚本运行与同包测试均适用）。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from error_analysis import DEFAULT_RING_BOUNDS  # noqa: E402
from error_recompute import ErrorRecomputeService, RecomputeError, resolve_algorithm  # noqa: E402
from error_session import DEFAULT_OUTPUT_ROOT, VisionErrorSessionError, VisionErrorSessionService  # noqa: E402


def _parse_ring_bounds(raw: str) -> tuple[float, float]:
    """解析 "内界,外界" 环界参数；格式非法显式报错。"""
    try:
        inner, outer = (float(part.strip()) for part in raw.split(","))
    except ValueError:
        raise SystemExit(
            f"环界格式非法（应为 内界,外界 如 0.333,0.667）: {raw!r}，默认 {DEFAULT_RING_BOUNDS}"
        ) from None
    if not 0 < inner < outer:
        raise SystemExit(f"环界必须满足 0 < 内界 < 外界: {raw!r}")
    return (inner, outer)


def _echo_station_outcome(outcome) -> None:
    """站位结果回显（网格/手调两段共用）。"""
    if outcome.status == "rejected":
        print(f"  [{outcome.label}] 已拒绝：{outcome.reject_reason}")
    else:
        print(
            f"  [{outcome.label}] 检出 {len(outcome.detected_colors)} 色"
            + (f"，缺失 {','.join(outcome.missing_colors)}" if outcome.missing_colors else "")
        )


async def _measure_main(args: argparse.Namespace) -> int:
    """视觉误差自一致性测量：网格走位拍照 + 手调补点，六色同帧采样。"""
    from embodied_agent.calibration.homography_catalog import HomographyCatalog
    from embodied_agent.config import AppConfig
    from embodied_agent.motion.configuration import LegacyMotionProfiles, MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.client import RobotClient
    from embodied_agent.robot.service import RobotService
    from embodied_agent.robot.waypoint import WaypointManager
    from embodied_agent.runtime_config import prepare_runtime_config
    from embodied_agent.transform.coordinate import CoordinateTransform
    from embodied_agent.vision.opencv.backend import CalibrationNotReadyError, OpenCVDetectBackend
    from embodied_agent.vision.opencv.detection_service import DetectionService
    from embodied_agent.vision.protocol import create_protocol
    from embodied_agent.vision.vm_client import VmClient

    config = AppConfig()

    # 零兜底：机械臂/VM 连接失败显式报错退出（现场快速排查）
    robot_client = RobotClient(host=config.robot_host, port=config.robot_port)
    if not await robot_client.establish():
        print(f"无法连接机械臂 {config.robot_host}:{config.robot_port}", file=sys.stderr)
        return 1
    vm_client = VmClient(
        host=config.vision_host,
        port=config.vision_port,
        timeout=config.vision_timeout,
        image_dir=config.image_dir,
        protocol=create_protocol(config.vm_protocol),
        capture_cmd=config.vision_capture_cmd,
    )
    if not await vm_client.connect():
        print(f"无法连接 VisionMaster {config.vision_host}:{config.vision_port}", file=sys.stderr)
        return 1

    # 测量口径与生产一致：DetectionService 单例 + OpenCV 后端全量加载标定层
    runtime_paths = prepare_runtime_config(
        legacy_motion=LegacyMotionProfiles(
            hover=config.speed_gear_hover,
            descend=config.speed_gear_descend,
            ascend=config.speed_gear_ascend,
            travel=config.speed_gear_travel,
            calibration=config.speed_gear_calibration,
        )
    )
    config.waypoint_file = str(runtime_paths.waypoints)
    robot = RobotService(robot_client, WaypointManager(config.waypoint_file), config, CoordinateTransform(config))
    backend = OpenCVDetectBackend.load_all(
        HomographyCatalog(), image_dir=config.image_dir, vm_client=vm_client, detection=DetectionService()
    )
    # 走位必须跨运动边界（MotionManager → HomographyMotion），与九点标定扫点同语义
    motion = await MotionManager(
        MotionConfigurationRepository(runtime_paths.motion_assignments), robot
    ).start_homography()
    session = VisionErrorSessionService(
        robot=robot,
        backend=backend,
        motion=motion,
        waypoint=args.waypoint,
        shape_name=args.shape,
        step_mm=args.step_mm,
        output_root=args.output_root or DEFAULT_OUTPUT_ROOT,
        ring_bounds=_parse_ring_bounds(args.ring_bounds),
        min_samples=args.min_samples,
    )
    try:
        info = await session.start()
    except (VisionErrorSessionError, CalibrationNotReadyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"输出目录: {info['output_dir']}")
    print(f"开始网格走位：{info['shape']} {info['grid_points']} 点，步长 {info['step_mm']:.0f}mm")
    await motion.return_to_observation(args.waypoint)  # 先回观察位，网格偏移以观察位为基准
    for outcome in await session.run_grid():
        _echo_station_outcome(outcome)

    print("网格完成。手调补点：jog 到位后回车拍照，输入 q 结束。")
    while True:
        answer = await asyncio.to_thread(input, "回车拍照 / q 结束: ")
        if answer.strip().lower() == "q":
            break
        _echo_station_outcome(await session.capture_manual())

    report_path = await session.finalize()
    print(f"\n报告已生成: {report_path}")
    print(report_path.read_text(encoding="utf-8"))
    await vm_client.disconnect()
    await robot_client.disconnect()
    return 0


async def _recompute_main(args: argparse.Namespace) -> int:
    """视觉误差离线重算：对存盘会话用注入算法重新解算并出对比报告。"""
    try:
        algorithms = [resolve_algorithm(name) for name in args.algorithm]
        result = await ErrorRecomputeService().recompute(
            args.session_dir,
            algorithms,
            ring_bounds=_parse_ring_bounds(args.ring_bounds),
            min_samples=args.min_samples,
        )
    except RecomputeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"对比报告: {result.compare_path}")
    print(result.compare_path.read_text(encoding="utf-8"))
    return 0


def build_argument_parser() -> argparse.ArgumentParser:
    """构建参数解析器：measure（现场测量）/ recompute（离线重算）两条子命令。"""
    parser = argparse.ArgumentParser(
        prog="vision_error",
        description="视觉误差测量工具（issue #255/#257）：自一致性测量 + 离线重算 A/B 对比",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    measure = sub.add_parser(
        "measure",
        help="视觉误差自一致性测量（现场，需机械臂+VM 在线）：网格走位拍照 + 手调补点，六色同帧采样",
        description="色块固定不动，臂在观察平面内 XY 平移采样；同一色块世界坐标散差即视觉链路误差。"
        "网格走完后进入手调补点（回车拍照、q 结束），全部原图/位姿/样本落盘。",
    )
    measure.add_argument(
        "--waypoint", default="source_area_obs", help="观察位点位名（默认 %(default)s，需已示教并完成标定）"
    )
    measure.add_argument(
        "--shape",
        default="grid3x3",
        help="网格形状（GridShape 注册名：grid3x3/ring8/cross5/grid4x4，默认 %(default)s）",
    )
    measure.add_argument("--step-mm", type=float, default=25.0, help="网格步长 mm（默认 %(default)s）")
    measure.add_argument("--output-root", default=None, help="输出根目录（默认 data/vision_error）")
    measure.add_argument(
        "--ring-bounds", default="0.333,0.667", help="环带内/外界，归一化半径逗号分隔（默认 %(default)s）"
    )
    measure.add_argument("--min-samples", type=int, default=5, help="单色样本不足警示线（默认 %(default)s）")

    recompute = sub.add_parser(
        "recompute",
        help="视觉误差离线重算：对存盘会话用注入算法重新解算并出对比报告",
        description="用完全相同的输入（原图 + 站位位姿 + 标定层）做算法 A/B，无需二次现场测量。",
    )
    recompute.add_argument("session_dir", type=Path, help="存盘会话目录（含 samples.json 与原图）")
    recompute.add_argument(
        "--algorithm",
        action="append",
        default=None,
        help="解算算法（可多次指定做 A/B；当前注册：minarect=生产 minAreaRect，默认 minarect）",
    )
    recompute.add_argument(
        "--ring-bounds", default="0.333,0.667", help="环带内/外界，归一化半径逗号分隔（默认 %(default)s）"
    )
    recompute.add_argument("--min-samples", type=int, default=5, help="单色样本不足警示线（默认 %(default)s）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_argument_parser().parse_args(argv)
    if args.command == "measure":
        return asyncio.run(_measure_main(args))
    if args.algorithm is None:
        args.algorithm = ["minarect"]
    return asyncio.run(_recompute_main(args))


if __name__ == "__main__":
    raise SystemExit(main())
