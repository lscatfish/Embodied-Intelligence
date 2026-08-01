"""VM 冒烟服务 CLI 入口。"""

from __future__ import annotations

import argparse
import threading
from pathlib import Path
from typing import Sequence

_TOOL_DATA = Path(__file__).resolve().parent / "data"

try:
    from .control import ControlHTTPServer
    from .scene import MoveSpecError, Scene, parse_moves
    from .server import VmSmokeServer
except ImportError:
    import sys
    from pathlib import Path as _Path

    sys.path.insert(0, str(_Path(__file__).resolve().parent))
    from control import ControlHTTPServer
    from scene import MoveSpecError, Scene, parse_moves
    from server import VmSmokeServer

# re-export（兼容现有测试 `from main import ...`）
try:
    from .capture import MAX_CAPTURE_IMAGES, capture_image, write_capture_image
    from .scene import BLOCK_POSES, COLORS, TRAY_POSES, Pose
    from .server import format_error, format_response
except ImportError:
    from capture import MAX_CAPTURE_IMAGES, capture_image, write_capture_image
    from scene import BLOCK_POSES, COLORS, TRAY_POSES, Pose
    from server import format_error, format_response

# 显式 re-export：这些符号供测试 `from main import ...` 使用，ruff 据此不报 F401。
__all__ = [
    "BLOCK_POSES",
    "COLORS",
    "ControlHTTPServer",
    "MAX_CAPTURE_IMAGES",
    "MoveSpecError",
    "Pose",
    "Scene",
    "TRAY_POSES",
    "VmSmokeServer",
    "build_argument_parser",
    "capture_image",
    "create_scene_from_args",
    "format_error",
    "format_response",
    "parse_moves",
    "write_capture_image",
]

DEFAULT_HOST = "192.168.0.200"
DEFAULT_PORT = 8000


def port_number(value: str) -> int:
    try:
        port = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("端口必须是整数") from exc
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口必须在 1 到 65535 之间")
    return port


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="模拟 VisionMaster 的有状态 TCP 服务端，用于总控冒烟测试。")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"监听 IP（默认：{DEFAULT_HOST}）")
    parser.add_argument("--port", type=port_number, default=DEFAULT_PORT, help=f"监听端口（默认：{DEFAULT_PORT}）")
    parser.add_argument(
        "--backend",
        choices=("vm", "opencv"),
        default="vm",
        help="后端模式：vm=完整 VM 协议（默认），opencv=仅 CAPTURE（颜色检测返回 ERROR）",
    )
    parser.add_argument(
        "--region",
        choices=("block", "tray"),
        default="block",
        help="VM 模式固定观察区域（默认 block）；OpenCV 模式通过 HTTP 动态切换",
    )
    parser.add_argument("--http-port", type=port_number, default=9090, help="HTTP 场景控制页端口（默认：9090）")
    parser.add_argument(
        "--scene-image-base",
        default=str(_TOOL_DATA / "smoke_images"),
        help="按场景组织的图像池根目录（默认：tools/vm_smoke_server/data/smoke_images）",
    )
    parser.add_argument(
        "--image-dir", default="./data/images", help="CAPTURE 拍照保存目录（CLI 启动时由 .env IMAGE_DIR 传入）"
    )
    parser.add_argument("--capture-fail", action="store_true", help="模拟拍照失败")
    parser.add_argument(
        "--replay-pool",
        default=None,
        metavar="数据集目录",
        help="回放模式：从管线测试集目录（timeline.json + photos/）装载一次性图片队列，CAPTURE 按时间线序喂图",
    )
    parser.add_argument(
        "--initial-scene",
        default=None,
        choices=("scene_obs", "task_card_obs", "source_area", "target_area", "full_area"),
        help="初始场景（覆盖 --region 推导）",
    )

    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("initial", help="初始模式：六个物块均未移动")
    moved = modes.add_parser("moved", help="移行模式：按物块:托盘指定已完成的移动")
    moved.add_argument("moves", nargs="+", metavar="BLOCK:TRAY", help="例如 YELLOW:RED")
    return parser


def create_scene_from_args(args: argparse.Namespace) -> Scene:
    if args.mode == "initial":
        return Scene({})
    return Scene(parse_moves(args.moves))


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        scene = create_scene_from_args(args)
    except MoveSpecError as exc:
        parser.error(str(exc))

    backend_label = "VisionMaster（完整协议）" if args.backend == "vm" else "OpenCV（仅 CAPTURE）"
    print("VisionMaster 冒烟测试模拟服务端", flush=True)
    print(f"后端：{backend_label}", flush=True)
    print(f"模式：{args.mode}；已移动物块数：{len(scene.moves)}", flush=True)
    for block_color, tray_color in scene.moves.items():
        print(f"  {block_color} 物块 -> {tray_color} 托盘", flush=True)
    print(f"TCP 监听：{args.host}:{args.port}", flush=True)
    print(f"HTTP 控制页：http://{args.host}:{args.http_port}", flush=True)
    print(f"拍照目录：{args.image_dir}{'（模拟失败）' if args.capture_fail else ''}", flush=True)
    print(f"场景图像池：{args.scene_image_base}", flush=True)
    print("按 Ctrl+C 停止。", flush=True)

    try:
        with VmSmokeServer(
            (args.host, args.port),
            scene,
            args.region,
            image_dir=args.image_dir,
            capture_fail=args.capture_fail,
            backend=args.backend,
            scene_image_base=args.scene_image_base,
        ) as server:
            if args.initial_scene:
                server.switch_scene(args.initial_scene)
            if args.replay_pool:
                try:
                    from .replay import load_replay_pool
                except ImportError:
                    from replay import load_replay_pool
                state = load_replay_pool(server, args.replay_pool)
                print(f"回放池：{state['total']} 张（{args.replay_pool}，按时间线序喂图）", flush=True)
            http_server = ControlHTTPServer((args.host, args.http_port), server)
            http_thread = threading.Thread(target=http_server.serve_forever, daemon=True)
            http_thread.start()
            server.serve_forever()
    except KeyboardInterrupt:
        print("\n服务端已停止。", flush=True)
        return 0
    except OSError as exc:
        parser.error(f"无法监听 {args.host}:{args.port}：{exc}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
