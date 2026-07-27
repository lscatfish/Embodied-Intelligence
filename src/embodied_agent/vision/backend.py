"""检测后端接缝：完成「拍照 → 检测 → 绝对坐标解算」全链路，输出世界系。

视觉的唯一检测接缝。两个对等适配器：
- VmDetectAdapter（vision/vm_adapter.py）：VM 协议检测 + CoordinateTransform 解算；
- OpenCVDetectBackend（vision/opencv/backend.py）：CAPTURE 拍照 + 本地 cv2 检测 + homography 解算。

VisionService 按 vision_backend 配置路由到其一，任务对象/Debug 页不关心后端差异。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.models import VisionObject


@runtime_checkable
class DetectBackend(Protocol):
    """检测后端接口。实现者负责完成「拍照 → 检测 → 绝对坐标解算」全链路。"""

    async def detect(
        self, color: str, waypoint: str, capture_pose: RobotPose, *, layer: str | None = None
    ) -> list[VisionObject]:
        """检测指定颜色目标，返回绝对坐标候选（x/y/z 米，angle 度，世界系逆时针正）。

        waypoint: 观察位名（OpenCV 据此选标定层；VM 忽略）。
        capture_pose: 拍照位姿（VM 据此相机→基坐标解算；OpenCV 据其做位移补偿）。
        layer: 标定层名；None 时用该观察位默认层（无标定概念的后端忽略）。
        """
        ...

    def reload(self, waypoint: str) -> None:
        """热更新指定观察位的标定（九点标定完成/删层/切默认后调用）。无标定概念的后端空实现。"""
        ...

    def remove(self, waypoint: str) -> None:
        """移除指定观察位的标定。无标定概念的后端空实现。"""
        ...
