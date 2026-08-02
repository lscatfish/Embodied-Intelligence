"""检测后端接缝：完成「拍照 → 检测 → 绝对坐标解算」全链路，输出世界系。

两层 Protocol，诚实表达后端能力不对称：
- DetectBackend：基础检测（detect/reload/remove）。VmDetectAdapter 与 OpenCVDetectBackend 都实现。
- EvidenceBackend：富证据检测（图像证据/像素检测/标定层/颜色档案/就绪检查），仅 OpenCVDetectBackend 实现。

VM 无图像证据与标定层概念，不实现 EvidenceBackend。VisionService.evidence_backend 返回
EvidenceBackend | None（isinstance 判能力），调用方面向 Protocol 而非具体类，不再 isinstance 下转 OpenCVDetectBackend。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from embodied_agent.robot.pose import RobotPose
from embodied_agent.vision.models import VisionObject

if TYPE_CHECKING:
    from embodied_agent.vision.opencv.backend import OpenCVDetectionBatch
    from embodied_agent.vision.opencv.color_profile import ColorProfileStore


@runtime_checkable
class DetectBackend(Protocol):
    """检测后端接口。实现者负责完成「拍照 → 检测 → 绝对坐标解算」全链路。"""

    async def detect(
        self, color: str, waypoint: str, capture_pose: RobotPose, *, layer: str | None = None, purpose: str | None = None
    ) -> list[VisionObject]:
        """检测指定颜色目标，返回绝对坐标候选（x/y/z 米，angle 度，世界系逆时针正）。

        waypoint: 观察位名（OpenCV 据此选标定层；VM 忽略）。
        capture_pose: 拍照位姿（VM 据此相机→基坐标解算；OpenCV 据其做位移补偿）。
        layer: 标定层名；None 时用该作用域默认层（无标定概念的后端忽略）。
        purpose: 用途文件夹作用域（issue #159；无标定概念的后端忽略）。
        """
        ...

    def reload(self, waypoint: str) -> None:
        """热更新指定观察位的标定（九点标定完成/删层/切默认后调用）。无标定概念的后端空实现。"""
        ...

    def remove(self, waypoint: str) -> None:
        """移除指定观察位的标定。无标定概念的后端空实现。"""
        ...


@runtime_checkable
class EvidenceBackend(DetectBackend, Protocol):
    """富证据检测后端接口。仅 OpenCVDetectBackend 实现；VmDetectAdapter 不实现。

    需图像证据（detect_with_evidence）、像素检测（detect_pixels）、标定候选扫描
    （find_candidates）、颜色档案（color_profiles）、就绪检查（runtime_readiness）的调用方
    经 VisionService.evidence_backend 取此接口；返回 None 表示当前后端无证据能力。
    """

    @property
    def color_profiles(self) -> ColorProfileStore: ...

    def runtime_readiness(self, required_colors: dict[str, set[str]]) -> list[dict]: ...

    async def detect_with_evidence(
        self, color: str, waypoint: str, capture_pose: RobotPose, *, layer: str | None = None, purpose: str | None = None
    ) -> OpenCVDetectionBatch: ...

    async def detect_colors(
        self, colors: list[str], waypoint: str, capture_pose: RobotPose, *, layer: str | None = None, purpose: str | None = None
    ) -> dict[str, OpenCVDetectionBatch]:
        """一次拍照、同帧多色检测（issue #208 站位外循环建图）：返回各色检测批次（共用同一张图）。

        检测输入是已拍照片的后端（OpenCV）天然支持；VM 协议裸颜色命令即触发一次拍照，
        无同帧多色能力，故本接口只挂在 EvidenceBackend（VM 适配器不实现）。
        """
        ...

    def detect_pixels(self, image, color: str, waypoint: str | None = None) -> tuple[list[dict], str]: ...

    def find_candidates(self, image, waypoint: str | None = None) -> list[dict]: ...

    def purpose_layer(self, waypoint: str, purpose: str) -> str | None:
        """用途文件夹的默认层名（issue #159）；文件夹为空返回 None（调用方显式报错，零回退）。"""
        ...

    def place_anchor_z(self, waypoint: str) -> float | None:
        """放置工作高度：槽内物块层文件夹默认层的 anchor_z（issue #159）；
        缺失返回 None——业务层必须显式报错，零跨用途回退。"""
        ...
