"""place-verify 放置后复检测量工具 CLI 入口（issue #258）。

用法（仓库根目录下，需机械臂 + VM 在线）：

    uv run python tools/place_verify/main.py --block-color RED --tray-color BLUE [--rounds 10] [--output-root data/place_verify]

机械臂自动循环「源区抓块 → 放托盘槽 → 复检 → 从槽抓回 → 放源区 → 复检」，
每轮产生一个槽内放置样本与一个空区放置样本，全部数据落盘
data/place_verify/<时间戳>/（samples.json + report.txt + 复检 JPEG）。

依赖 embodied_agent 公共能力（RobotService 抓放 / OpenCV 检测 / 单应目录 /
点位 / task2 运动挡位 / 放置校正 ΔT_mean），经 uv 环境安装解析；
本工具按顶层模块导入同包文件（直接脚本运行与同包测试均适用）。
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from verify_session import (  # noqa: E402
    DEFAULT_OUTPUT_ROOT,
    SOURCE_WAYPOINT,
    TARGET_WAYPOINT,
    PlaceVerifySessionError,
    PlaceVerifySessionService,
)


def _build_correction_provider(robot, catalog_root=None):
    """ΔT_mean + 自动补偿层读取器：与生产同一口径（指纹绑定 + 层启停）。

    生产经 PlacementCorrectionService / PlacementCompensationService 热路径读取
    内存快照；本工具不设会话，provider 现算（读盘，量级 ms），语义与生产一致。
    """
    from embodied_agent.calibration.compensation import ToolPushCorrection
    from embodied_agent.calibration.compensation_store import PlacementCompensationStore
    from embodied_agent.calibration.homography_catalog import CALIB_DIR, HomographyCatalog
    from embodied_agent.calibration.placement import PlacementCorrectionStore, resolve_layer_fingerprints
    from embodied_agent.robot.placement_composition import PlacementCorrectionStack

    catalog = HomographyCatalog(catalog_root or CALIB_DIR)

    try:
        fingerprints = resolve_layer_fingerprints(catalog, SOURCE_WAYPOINT, TARGET_WAYPOINT)
    except (LookupError, ValueError) as exc:
        raise PlaceVerifySessionError(f"三类默认标定未全部就绪，ΔT_mean 指纹绑定失败: {exc}") from exc
    store = PlacementCorrectionStore()
    placement_correction = store.current_correction(fingerprints)
    place_height_offset = store.load_place_height_offset()

    comp_state = PlacementCompensationStore().load_state()
    comp_bound = comp_state.is_bound_to(fingerprints)

    def _correction_stack(tray_key):
        if not comp_bound or not tray_key:
            return PlacementCorrectionStack(place_height_offset_m=place_height_offset)
        # 与生产 provider 同口径（v6 单层共享 yaw，ADR 0013）：共享学习 yaw 与板安全
        # yaw 随 yaw 通道安全阀一并关闭；工具推压随 XY 通道关闭
        learned_yaw = comp_state.estimator.yaw_deg if comp_state.yaw_active else 0.0
        board_yaw = comp_state.board_yaw_deviation().yaw_deg if comp_state.yaw_active else 0.0
        tool_push = comp_state.tool_push_estimator.correction if comp_state.xy_active else ToolPushCorrection()
        return PlacementCorrectionStack(
            place_height_offset_m=place_height_offset,
            learned_yaw_deg=learned_yaw,
            board_yaw_deg=board_yaw,
            tool_push_correction=tool_push,
        )

    robot.set_placement_correction_stack_provider(_correction_stack)
    return placement_correction, comp_state, comp_bound


def _task2_speeds(snapshot) -> dict:
    """task2 抓放三段挡位快照（目标位清单展示用）。"""
    from embodied_agent.motion.configuration import MotionActionId

    return {
        "pick": tuple(
            snapshot.profile_for(action)
            for action in (
                MotionActionId.TASK2_PICK_APPROACH,
                MotionActionId.TASK2_PICK_DESCEND,
                MotionActionId.TASK2_PICK_ASCEND,
            )
        ),
        "place": tuple(
            snapshot.profile_for(action)
            for action in (
                MotionActionId.TASK2_PLACE_APPROACH,
                MotionActionId.TASK2_PLACE_DESCEND,
                MotionActionId.TASK2_PLACE_ASCEND,
            )
        ),
    }


def _echo_plan(plan: dict, speeds: dict, correction, comp_state, comp_bound: bool) -> None:
    """双保险之一：启动前打印全部目标位清单，等回车确认后才动臂。"""
    tray = plan["tray_target"]
    source = plan["source_target"]
    print("=" * 50)
    print("place-verify 目标位清单（动臂前请过目）")
    print("=" * 50)
    print(f"块色 {plan['block_color']} → 托盘色 {plan['tray_color']} | 轮数 {plan['rounds']}（每轮 2 样本）")
    print(
        f"槽位目标（每轮现测，当前值）: ({tray['x_mm']:.2f}, {tray['y_mm']:.2f}) mm，"
        f"放置 Z {tray['z_mm']:.2f} mm（槽内物块顶层 anchor_z）"
    )
    print(
        f"源区目标（首轮实测原始位，固定）: ({source['x_mm']:.2f}, {source['y_mm']:.2f}) mm，"
        f"Z {source['z_mm']:.2f} mm，yaw {source['yaw_deg']:.2f}°"
    )
    print(f"task2 抓取三段挡位: 接近 {speeds['pick'][0]} / 下降 {speeds['pick'][1]} / 抬升 {speeds['pick'][2]}")
    print(f"task2 放置三段挡位: 接近 {speeds['place'][0]} / 下降 {speeds['place'][1]} / 抬升 {speeds['place'][2]}")
    translation_mm = [value * 1000.0 for value in correction.translation]
    print(
        f"ΔT_mean 生效值: 平移 ({translation_mm[0]:.2f}, {translation_mm[1]:.2f}, {translation_mm[2]:.2f}) mm，"
        f"旋转 {correction.angle_deg:.2f}°"
    )
    if comp_bound:
        estimator = comp_state.estimator
        push = comp_state.tool_push_estimator.correction
        print(
            f"自动补偿层（issue #265）: 共享学习 yaw {estimator.yaw_deg:+.2f}°（{estimator.sample_count} 样本），"
            f"工具推压 forward {push.forward_m * 1000.0:+.2f} / left {push.left_m * 1000.0:+.2f} mm，"
            f"XY 通道{'启用' if comp_state.xy_active else '停用'}，"
            f"yaw 通道{'启用' if comp_state.yaw_active else '停用'}"
        )
    else:
        print("自动补偿层（issue #265）: 未绑定当前标定指纹，本次测量不生效")
    print(f"输出目录: {plan['output_dir']}")
    print("=" * 50)


async def _run(args: argparse.Namespace) -> int:
    from embodied_agent.calibration.homography_catalog import HomographyCatalog
    from embodied_agent.config import AppConfig
    from embodied_agent.motion.configuration import LegacyMotionProfiles, MotionConfigurationRepository
    from embodied_agent.motion.executor import MotionManager
    from embodied_agent.robot.client import RobotClient
    from embodied_agent.robot.service import RobotService
    from embodied_agent.robot.waypoint import WaypointManager
    from embodied_agent.runtime_config import prepare_runtime_config
    from embodied_agent.transform.coordinate import CoordinateTransform
    from embodied_agent.vision.colors import to_en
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
    # 全部运动跨 task2 运动边界（生产同款三段挡位 + 最小运动日志）
    motion = await MotionManager(MotionConfigurationRepository(runtime_paths.motion_assignments), robot).start_task2()
    try:
        correction, comp_state, comp_bound = _build_correction_provider(robot)
    except PlaceVerifySessionError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    async def confirm(prompt: str) -> None:
        await asyncio.to_thread(input, f"{prompt}: ")

    session = PlaceVerifySessionService(
        robot=robot,
        backend=backend,
        motion=motion,
        block_color=to_en(args.block_color),
        tray_color=to_en(args.tray_color),
        rounds=args.rounds,
        output_root=args.output_root or DEFAULT_OUTPUT_ROOT,
        confirm=confirm,
    )
    try:
        plan = await session.start()
    except (PlaceVerifySessionError, CalibrationNotReadyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    _echo_plan(plan, _task2_speeds(motion.snapshot), correction, comp_state, comp_bound)
    await asyncio.to_thread(input, "确认目标位清单无误，回车开始测量（Ctrl+C 中止）: ")

    try:
        await session.run()
    except PlaceVerifySessionError as exc:
        print(f"\n{exc}", file=sys.stderr)
        print(f"已采样本与报告见: {session.output_dir}", file=sys.stderr)
        return 1
    report_path = await session.finalize()
    print(f"\n报告已生成: {report_path}")
    print(report_path.read_text(encoding="utf-8"))
    await vm_client.disconnect()
    await robot_client.disconnect()
    return 0


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="place_verify",
        description="放置后复检测量工具（issue #258）：执行端误差量化，槽内/空区分组统计",
    )
    parser.add_argument("--block-color", required=True, help="被测块颜色（中/英文均可，如 红 / RED）")
    parser.add_argument("--tray-color", required=True, help="托盘框颜色（中/英文均可，如 蓝 / BLUE）")
    parser.add_argument(
        "--rounds", type=int, default=10, help="往返轮数（默认 %(default)s；一轮=一次放槽+一次放源区=2 样本）"
    )
    parser.add_argument("--output-root", default=None, help="输出根目录（默认 data/place_verify）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_argument_parser().parse_args(argv)
    return asyncio.run(_run(args))


if __name__ == "__main__":
    raise SystemExit(main())
