"""九点标定：求解相机→吸盘偏移，确定 config 中的补偿参数。

用于确定 `camera_to_suction_dx/dy` 与 `compensation_dx/dy`，
使机械臂最终把吸盘（而不是相机）移动到目标方块/托盘上。

模型推导：
    transform 模块把相机移动到：
        move_target = camera_pose + vm_offset/1000 + camera_to_suction + compensation
    移动后吸盘位于 move_target + physical_offset，其中
    physical_offset = 吸盘位置 - 相机位置（固定物理量）。
    要让吸盘落在目标点上，必须满足：
        camera_to_suction + compensation = -physical_offset

测量方法（每个标定点）：
    1.（自动）相机看到参考目标，VM 返回目标相对相机的偏移，
       目标基坐标 target = camera_pose + vm_offset/1000
    2.（手动）用示教器把吸盘精确移动到目标正上方，记录此时相机位姿 C2，
       physical_offset = target - C2
    对 N 个点取平均后：
        camera_to_suction + compensation = mean(C2 - target)

用法：
    # 采集（交互式，逐个点采集，数据实时存盘）
    uv run python -m embodied_agent.calibration.nine_point collect --points 9 --color red

    # 求解（输出 .env 推荐值并保存）
    uv run python -m embodied_agent.calibration.nine_point solve

    # 查看已采集数据
    uv run python -m embodied_agent.calibration.nine_point show
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from embodied_agent.config import AppConfig
from embodied_agent.robot.client import RobotClient
from embodied_agent.vision.vm_client import VmClient

DEFAULT_DATA_FILE = "data/calibration_samples.json"


class NinePointCalibration:
    """九点标定。采集 (目标位置, 吸盘对准时相机位置) 样本并求解偏移。"""

    def __init__(self, config: AppConfig, data_file: str = DEFAULT_DATA_FILE):
        self._config = config
        self._data_file = Path(data_file)
        self._samples: list[dict] = self._load()

    # ─── 持久化 ───

    def _load(self) -> list[dict]:
        if self._data_file.exists():
            return json.loads(self._data_file.read_text(encoding="utf-8"))
        return []

    def save(self) -> None:
        self._data_file.parent.mkdir(parents=True, exist_ok=True)
        self._data_file.write_text(json.dumps(self._samples, ensure_ascii=False, indent=2), encoding="utf-8")

    # ─── 采集 ───

    async def collect(self, robot: RobotClient, vm: VmClient, color: str, points: int = 9) -> None:
        """交互式采集标定点。

        每个点：自动用 VM 测目标位置，然后提示用户把吸盘移到目标正上方并确认。
        """
        print(f"开始采集 {points} 个标定点（参考颜色: {color}）")
        print("请把参考方块放在工作区，确保相机能看到它。\n")

        for i in range(points):
            print(f"── 点 {i + 1}/{points} ──")

            # 1. 自动：读取相机位姿 + VM 检测目标
            pose = await robot.get_pose()
            result = await vm.detect_objects(color)
            if not result.objects:
                print(f"  未检测到 {color} 方块，跳过此点。请调整位置后重试。")
                continue
            det = result.objects[0]
            target_x = pose.x + det.x / 1000.0
            target_y = pose.y + det.y / 1000.0
            print(f"  相机测得目标: ({target_x:.4f}, {target_y:.4f}) m")

            # 2. 手动：用户把吸盘移到目标正上方
            input("  请用示教器把吸盘精确移动到目标正上方，完成后按回车记录...")
            touch_pose = await robot.get_pose()
            print(f"  记录吸盘对准时相机位置: ({touch_pose.x:.4f}, {touch_pose.y:.4f}) m")

            self._samples.append(
                {
                    "point": i + 1,
                    "target": [target_x, target_y],
                    "touch": [touch_pose.x, touch_pose.y],
                }
            )
            self.save()

        print(f"\n采集完成，共 {len(self._samples)} 个有效样本，已保存到 {self._data_file}")

    # ─── 求解 ───

    def solve(self) -> dict:
        """从样本求解 camera_to_suction + compensation，返回推荐配置。"""
        if not self._samples:
            raise ValueError("没有标定样本，请先运行 collect")

        offsets = [(s["touch"][0] - s["target"][0], s["touch"][1] - s["target"][1]) for s in self._samples]
        n = len(offsets)
        dx_mean = sum(o[0] for o in offsets) / n
        dy_mean = sum(o[1] for o in offsets) / n
        dx_std = (sum((o[0] - dx_mean) ** 2 for o in offsets) / n) ** 0.5
        dy_std = (sum((o[1] - dy_mean) ** 2 for o in offsets) / n) ** 0.5

        result = {
            "camera_to_suction_dx": round(dx_mean, 6),
            "camera_to_suction_dy": round(dy_mean, 6),
            "compensation_dx": 0.0,
            "compensation_dy": 0.0,
            "samples": n,
            "dx_std": round(dx_std, 6),
            "dy_std": round(dy_std, 6),
        }
        return result

    def print_env_lines(self, result: dict) -> None:
        """打印可直接粘贴到 .env 的配置行。"""
        print("\n=== 标定结果 ===")
        print(f"样本数: {result['samples']}")
        print(f"X 偏移: {result['camera_to_suction_dx']:+.6f} m (std={result['dx_std']:.6f})")
        print(f"Y 偏移: {result['camera_to_suction_dy']:+.6f} m (std={result['dy_std']:.6f})")
        print("\n请将以下行粘贴到 .env：")
        print(f"CAMERA_TO_SUCTION_DX={result['camera_to_suction_dx']}")
        print(f"CAMERA_TO_SUCTION_DY={result['camera_to_suction_dy']}")
        print("COMPENSATION_DX=0.0")
        print("COMPENSATION_DY=0.0")
        if result["dx_std"] > 0.003 or result["dy_std"] > 0.003:
            print("\n[警告] 标准差超过 3mm，样本一致性较差，建议重新采集。")


async def _build_clients(config: AppConfig) -> tuple[RobotClient, VmClient]:
    """构建并连接 RobotClient 与 VmClient。"""
    robot = RobotClient(host=config.robot_host, port=config.robot_port)
    print(f"等待机械臂连接 (端口 {config.robot_port})...")
    await robot.establish()
    for _ in range(600):  # 最长等 60s
        if robot.is_connected:
            break
        await asyncio.sleep(0.1)
    if not robot.is_connected:
        raise RuntimeError("机械臂连接失败")
    print("机械臂已连接")

    vm = VmClient(host=config.vision_host, port=config.vision_port, timeout=config.vision_timeout)
    if not await vm.connect():
        raise RuntimeError("VisionMaster 连接失败")
    print("VisionMaster 已连接")
    return robot, vm


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="九点标定")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_collect = sub.add_parser("collect", help="交互式采集标定点")
    p_collect.add_argument("--points", type=int, default=9)
    p_collect.add_argument("--color", default="red")
    p_collect.add_argument("--data-file", default=DEFAULT_DATA_FILE)

    p_solve = sub.add_parser("solve", help="求解并输出 .env 推荐值")
    p_solve.add_argument("--data-file", default=DEFAULT_DATA_FILE)

    p_show = sub.add_parser("show", help="查看已采集样本")
    p_show.add_argument("--data-file", default=DEFAULT_DATA_FILE)

    args = parser.parse_args()
    config = AppConfig()

    if args.cmd == "collect":
        calib = NinePointCalibration(config, args.data_file)

        async def _run() -> None:
            robot, vm = await _build_clients(config)
            try:
                await calib.collect(robot, vm, args.color, args.points)
            finally:
                await vm.disconnect()
                await robot.disconnect()

        asyncio.run(_run())

    elif args.cmd == "solve":
        calib = NinePointCalibration(config, args.data_file)
        result = calib.solve()
        calib.print_env_lines(result)
        out = Path(args.data_file).with_suffix(".result.json")
        out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n结果已保存到 {out}")

    elif args.cmd == "show":
        calib = NinePointCalibration(config, args.data_file)
        samples = calib._samples
        if not samples:
            print("暂无样本")
            return
        for s in samples:
            print(
                f"点{s['point']}: target=({s['target'][0]:.4f},{s['target'][1]:.4f}) "
                f"touch=({s['touch'][0]:.4f},{s['touch'][1]:.4f})"
            )


if __name__ == "__main__":
    main()
