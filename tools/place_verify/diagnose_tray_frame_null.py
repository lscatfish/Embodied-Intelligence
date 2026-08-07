"""复检托盘框 null 根因诊断（issue #268 前置调查，一次性脚本）。

对 20260806_132240 会话的 6 张复检图，逐张跑托盘色像素检测，
分别经块顶层/底板层单应映射，对比与 tray 指令位置的距离。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

import cv2

from embodied_agent.vision.opencv.detection_service import DetectionService, SearchPolicy

SESSION = (
    Path(__file__).resolve().parents[2]
    / "runtime_config/calibration/placement_compensation/sessions/20260806_132240_d951f8"
)
TARGET_WAYPOINT = "target_area_obs"

# (图片, 托盘色, 块色, tray.x/y mm) 取自 samples.json
CASES = [
    ("r01_RED_into_BLUE.jpg", "BLUE", "RED", (-651.208, -106.432)),
    ("r01_ORANGE_into_GREEN.jpg", "GREEN", "ORANGE", (-724.704, -191.946)),
    ("r01_YELLOW_into_ORANGE.jpg", "ORANGE", "YELLOW", (-723.443, -277.809)),
    ("r01_GREEN_into_YELLOW.jpg", "YELLOW", "GREEN", (-649.966, -191.068)),
    ("r01_BLUE_into_PURPLE.jpg", "PURPLE", "BLUE", (-725.673, -106.956)),
    ("r01_PURPLE_into_RED.jpg", "RED", "PURPLE", (-648.745, -276.280)),
]


def main() -> None:
    service = DetectionService()
    for image_name, tray_color, block_color, (tx, ty) in CASES:
        path = SESSION / image_name
        image = cv2.imread(str(path))
        if image is None:
            print(f"{image_name}: 读图失败")
            continue
        detections, status = service.detect(
            image, tray_color, TARGET_WAYPOINT, policy=SearchPolicy.PROFILE_THEN_DEFAULT
        )
        block_dets, _ = service.detect(image, block_color, TARGET_WAYPOINT, policy=SearchPolicy.PROFILE_THEN_DEFAULT)
        print(f"{image_name} 托盘={tray_color}(档案={status}):")
        for det in detections:
            print(
                f"  候选 center=({det['center_u']:.0f},{det['center_v']:.0f}) "
                f"area={det.get('area', 0):.0f} keys={sorted(det.keys())}"
            )
        if not detections:
            print("  （像素级零候选）")
        print(f"  对照 块={block_color}: {len(block_dets)} 个候选")


if __name__ == "__main__":
    main()
