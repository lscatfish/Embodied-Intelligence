# SPDX-License-Identifier: Apache-2.0
"""离线模型偏移探针：给定相机模型 + 观察图 + 拍照位姿，跑生产检测链算块位，
与面板真值对比——量化候选模型在黑盒世界上的 XY 常量偏移（不改任何生产代码）。

用法（在仓库根）：
    uv run python tools/task2_verify/probe_model_offset.py <camera_model.json> <图像> \
        [--color RED] [--x 0.3279 --y -0.1361 --z 0.3211] [--qw .. --qx .. --qy .. --qz ..]
        [--plane 0.0626] [--truth-x 0.3688 --truth-y -0.0319]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))

import cv2  # noqa: E402

from embodied_agent.camera.store import CameraModelStore  # noqa: E402
from embodied_agent.vision.opencv.detection_service import DetectionService  # noqa: E402
from robot_protocol.pose import RobotPose  # noqa: E402


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("image", type=Path)
    parser.add_argument("--color", default="RED")
    parser.add_argument("--waypoint", default="source_area_obs")
    parser.add_argument("--x", type=float, required=True)
    parser.add_argument("--y", type=float, required=True)
    parser.add_argument("--z", type=float, required=True)
    parser.add_argument("--qw", type=float, required=True)
    parser.add_argument("--qx", type=float, required=True)
    parser.add_argument("--qy", type=float, required=True)
    parser.add_argument("--qz", type=float, required=True)
    parser.add_argument("--plane", type=float, required=True, help="plane_touch_z（米）")
    parser.add_argument("--truth-x", type=float)
    parser.add_argument("--truth-y", type=float)
    args = parser.parse_args()

    stored = CameraModelStore(args.model).load()
    if stored is None:
        print(f"模型加载失败（指纹不符）: {args.model}", file=sys.stderr)
        return 2
    model = stored.model
    image = cv2.imread(str(args.image))
    if image is None:
        print(f"图像读取失败: {args.image}", file=sys.stderr)
        return 2

    detection = DetectionService()
    from embodied_agent.calibration.homography.capture_utils import detect_frame

    detections, status = await detect_frame(detection, image, args.color, args.waypoint, vision_backend="opencv")
    print(f"检测 {len(detections)} 个候选（档案状态 {status}）")
    if not detections:
        return 1
    pose = RobotPose(x=args.x, y=args.y, z=args.z, qw=args.qw, qx=args.qx, qy=args.qy, qz=args.qz)
    for det in detections:
        wx, wy = model.transform(det["center_u"], det["center_v"], capture_pose=pose, plane_touch_z=args.plane)
        line = f"候选 像素=({det['center_u']:.0f},{det['center_v']:.0f}) → 世界 ({wx / 1000:.4f},{wy / 1000:.4f})m"
        if args.truth_x is not None:
            line += f"  偏差 e=({wx / 1000 - args.truth_x:+.4f},{wy / 1000 - args.truth_y:+.4f})"
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
