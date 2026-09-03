# SPDX-License-Identifier: Apache-2.0
"""VM 冒烟服务 CLI 入口。

颜色检测命令已随 issue #1333 退役——本服务只模拟采图链路（CAPTURE 拍照 +
其余命令 ERROR 回执）与 HTTP 自定义图像池。
"""

from __future__ import annotations

import argparse
import threading
from pathlib import Path
from typing import Sequence

_TOOL_DATA = Path(__file__).resolve().parent / "data"

try:
    from .control import ControlHTTPServer
    from .server import VmSmokeServer
except ImportError:
    import sys
    from pathlib import Path as _Path

    sys.path.insert(0, str(_Path(__file__).resolve().parent))
    from control import ControlHTTPServer
    from server import VmSmokeServer

# re-export（兼容现有测试 `from main import ...`）
try:
    from .capture import MAX_CAPTURE_IMAGES, capture_image, write_capture_image
    from .server import format_error
except ImportError:
    from capture import MAX_CAPTURE_IMAGES, capture_image, write_capture_image
    from server import format_error

# 显式 re-export：这些符号供测试 `from main import ...` 使用，ruff 据此不报 F401。
__all__ = [
    "ControlHTTPServer",
    "MAX_CAPTURE_IMAGES",
    "VmSmokeServer",
    "build_argument_parser",
    "capture_image",
    "format_error",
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
    parser = argparse.ArgumentParser(description="模拟 VisionMaster 的有状态 TCP 服务端（仅采图链路），用于总控冒烟测试。")
    parser.add_argument("--host", default=DEFAULT_HOST, help=f"监听 IP（默认：{DEFAULT_HOST}）")
    parser.add_argument("--port", type=port_number, default=DEFAULT_PORT, help=f"监听端口（默认：{DEFAULT_PORT}）")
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
        "--capture-no-save",
        action="store_true",
        help="模拟回执成功但图片未落盘（CAPTURE 回 SUCCESS 不写图，测总控等待新图超时）",
    )
    parser.add_argument(
        "--initial-scene",
        default=None,
        choices=("scene_obs", "task_card_obs", "source_area", "target_area"),
        help="初始场景（CAPTURE 图像池按场景取图）",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    print("VisionMaster 冒烟测试模拟服务端（仅采图：CAPTURE + PING ERROR 回执）", flush=True)
    print(f"TCP 监听：{args.host}:{args.port}", flush=True)
    print(f"HTTP 控制页：http://{args.host}:{args.http_port}", flush=True)
    print(
        f"拍照目录：{args.image_dir}{'（模拟失败）' if args.capture_fail else ''}{'（回执成功不落盘）' if args.capture_no_save else ''}",
        flush=True,
    )
    print(f"场景图像池：{args.scene_image_base}", flush=True)
    print("按 Ctrl+C 停止。", flush=True)

    try:
        with VmSmokeServer(
            (args.host, args.port),
            image_dir=args.image_dir,
            capture_fail=args.capture_fail,
            capture_no_save=args.capture_no_save,
            scene_image_base=args.scene_image_base,
            initial_scene=args.initial_scene,
        ) as server:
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
