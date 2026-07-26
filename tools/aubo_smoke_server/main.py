"""AUBO 机械臂冒烟服务端入口（asyncio TCP + HTTP 控制页）。

用法：
    uv run embodied-agent debug robot
    python tools/aubo_smoke_server/main.py --port 8888 --http-port 9091
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from pathlib import Path

from .state import DEFAULT_POSE, ArmState

logger = logging.getLogger("aubo_smoke")

_PACKAGE_DIR = Path(__file__).resolve().parent
_DEFAULT_PRESETS = _PACKAGE_DIR / "data" / "presets.json"


def _parse_pose(value: str) -> tuple[float, ...]:
    """解析 'x,y,z' 或全量 'x,y,z,qw,qx,qy,qz' 启动位姿。"""
    try:
        parts = tuple(float(v) for v in value.split(","))
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"位姿格式错误：{value!r}（应为 x,y,z 或 x,y,z,qw,qx,qy,qz）") from exc
    if len(parts) == 3:
        return (*parts, 1.0, 0.0, 0.0, 0.0)
    if len(parts) == 7:
        return parts
    raise argparse.ArgumentTypeError(f"位姿需要 3 或 7 个分量，收到 {len(parts)} 个")


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AUBO 机械臂状态化 TCP 冒烟服务端（asyncio），用于离线联调。")
    parser.add_argument("--host", default="0.0.0.0", help="TCP 监听 IP（默认：0.0.0.0）")
    parser.add_argument("--port", type=int, default=8888, help="TCP 监听端口（默认：8888）")
    parser.add_argument(
        "--pose",
        type=_parse_pose,
        default=DEFAULT_POSE,
        metavar="X,Y,Z",
        help="启动/原点 位姿（默认：0.3,-0.2,0.15）",
    )
    parser.add_argument("--latency", type=float, default=0.0, help="运动命令响应前 sleep 秒数（默认：0）")
    parser.add_argument("--error-cmd", default=None, metavar="CMD", help="ERROR 注入：指定命令恒回 ERROR,INJECTED")
    parser.add_argument("--http-port", type=int, default=9091, help="HTTP 控制页端口（默认：9091）")
    parser.add_argument(
        "--presets", type=str, default=None, metavar="PATH", help=f"预设位姿 JSON 文件路径（默认：{_DEFAULT_PRESETS}）"
    )
    return parser


async def _run(args: argparse.Namespace) -> None:
    from .server import start_tcp_server

    state = ArmState(pose=list(args.pose), home=list(args.pose))
    state.latency = args.latency
    state.error_cmd = args.error_cmd

    tcp_server = await start_tcp_server(state, args.host, args.port)

    # HTTP 控制页（#48 实现后启用）
    http_runner = None
    try:
        from .web import create_web_app, start_web_server

        app = create_web_app(state, args.presets or str(_DEFAULT_PRESETS))
        http_runner = await start_web_server(app, args.host, args.http_port)
        logger.info("HTTP 控制页 http://%s:%d", args.host, args.http_port)
    except ImportError:
        logger.info("Web 控制页模块未就绪，跳过 HTTP 服务")

    print("AUBO 冒烟服务端（asyncio）", flush=True)
    print(f"  TCP：{args.host}:{args.port}", flush=True)
    if http_runner:
        print(f"  HTTP：{args.host}:{args.http_port}", flush=True)
    print(f"  启动位姿：{state.format_pose()}", flush=True)
    if args.latency > 0:
        print(f"  运动延迟：{args.latency}s", flush=True)
    if args.error_cmd:
        print(f"  ERROR 注入：{args.error_cmd}", flush=True)
    print("按 Ctrl+C 停止。", flush=True)

    stop_event = asyncio.Event()

    def _signal_handler() -> None:
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except NotImplementedError:
            # Windows 不支持 add_signal_handler
            pass

    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        tcp_server.close()
        await tcp_server.wait_closed()
        if http_runner:
            await http_runner.cleanup()
        print("\n服务端已停止。", flush=True)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s", datefmt="%H:%M:%S")
    args = build_argument_parser().parse_args(argv)
    try:
        if sys.platform == "win32":
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
