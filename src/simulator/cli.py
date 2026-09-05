# SPDX-License-Identifier: Apache-2.0
"""仿真三件套一键启动入口（issue #408 / #449）：独立命令 `embodied-sim`。

从 `embodied_agent/cli.py` 的 sim 子命令平移而来（issue #449：sim 不再寄生在
Agent CLI 组合根）。端口/image_dir 默认值不再取 AppConfig，改由 `SimSettings`
从 `.env` 实时加载（优先级：CLI 显式参数 > .env > 内置默认 8888/8000/./data/images）。
日志初始化（stdlib logging）在本入口完成，不依赖 `embodied_agent.logging_utils`
（sim 无 JSONL/GUI 消费者，不需要 loguru sink）。
"""

from __future__ import annotations

import asyncio
import logging

import click

from simulator.config.mount import load_toolhead_mount
from simulator.config.settings import SimSettings
from simulator.runner import run_sim
from simulator.web.app import PANEL_DEFAULT_HOST, PANEL_DEFAULT_PORT


@click.command()
@click.option("--host", default=PANEL_DEFAULT_HOST, show_default=True, help="三件套监听地址")
@click.option("--robot-port", default=None, type=int, help="仿真机械臂 TCP 端口（默认取 .env 的 ROBOT_PORT=8888）")
@click.option("--vision-port", default=None, type=int, help="仿真视觉 TCP 端口（默认取 .env 的 VISION_PORT=8000）")
@click.option("--panel-port", default=None, type=int, help="Web 面板端口（默认取 PANEL_DEFAULT_PORT=8090）")
@click.option("--seed", default=None, type=int, help="世界布局/渲染噪声种子（不传为真随机；同种子完全复现）")
@click.option("--image-dir", default=None, metavar="PATH", help="CAPTURE 拍照图保存目录（默认取 .env 的 IMAGE_DIR）")
@click.option("--time-scale", default=1.0, show_default=True, type=float, help="运动时间加速因子（1.0 = 真机速度）")
@click.option("--capture-fail", is_flag=True, help="故障注入：CAPTURE 一律回 FAILED 不写图")
@click.option(
    "--nine-blocks",
    is_flag=True,
    help="九块模式（#1421）：六块基础上追加青/粉/棕 28mm 台面散块；默认关（六块行为不变）",
)
def main(
    host: str,
    robot_port: int | None,
    vision_port: int | None,
    panel_port: int | None,
    seed: int | None,
    image_dir: str | None,
    time_scale: float,
    capture_fail: bool,
    nine_blocks: bool,
) -> None:
    """一键启动全量仿真三件套：仿真机械臂 TCP + 仿真视觉 TCP + Web 面板。

    三件套共享同一个 SimWorld：机械臂 TCP 全真 AUBO 协议（真运动时长 + 真物理），
    视觉 TCP 兼容 VmClient（CAPTURE 按当前法兰位姿出真渲染图），Web 面板供观察与
    裁判操作。端口默认值同真机，.env 只需把 ROBOT_HOST/VISION_HOST 改为 127.0.0.1
    即完成对接。
    """
    settings = SimSettings()
    robot_port = robot_port if robot_port is not None else settings.robot_port
    vision_port = vision_port if vision_port is not None else settings.vision_port
    panel_port = panel_port if panel_port is not None else PANEL_DEFAULT_PORT
    image_dir = image_dir if image_dir is not None else settings.image_dir
    # 工具头安装参数（ADR 0018）：仓库根 simulator.yaml，缺失时取内置默认
    mount = load_toolhead_mount()

    # 日志：TCP 服务走 stdlib logging（sim 无 JSONL/GUI 消费者，不引入 loguru）
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
    click.echo("仿真三件套启动中（Ctrl+C 退出）：")
    click.echo(f"  仿真机械臂 TCP : {probe_host}:{robot_port}（time_scale={time_scale}）")
    click.echo(f"  仿真视觉 TCP   : {probe_host}:{vision_port}（image_dir={image_dir}）")
    click.echo(f"  Web 面板       : http://{probe_host}:{panel_port}")
    if nine_blocks:
        click.echo("  方块布局       : 九块模式（六色 30mm + 青/粉/棕 28mm，#1421）")
    click.echo("对接指引：.env 把 ROBOT_HOST / VISION_HOST 改为 127.0.0.1 即完成对接（端口同真机默认）。")
    click.echo(
        f"工具头安装参数：相机偏移 ({mount.camera_dx}, {mount.camera_dy}, {mount.camera_dz})m "
        f"+ 姿态角 ({mount.camera_rx}, {mount.camera_ry}, {mount.camera_rz})rad；"
        f"吸盘下垂 {mount.suction_mount_drop}m "
        f"+ 倾角 ({mount.suction_tilt_sx}, {mount.suction_tilt_sy})rad + 静止长 {mount.suction_rest_length}m"
        "（simulator.yaml，缺失为内置默认）"
    )

    asyncio.run(
        run_sim(
            host=host,
            robot_port=robot_port,
            vision_port=vision_port,
            panel_port=panel_port,
            seed=seed,
            image_dir=image_dir,
            time_scale=time_scale,
            capture_fail=capture_fail,
            mount=mount,
            nine_blocks=nine_blocks,
        )
    )
    click.echo("仿真三件套已退出。")


if __name__ == "__main__":
    main()
