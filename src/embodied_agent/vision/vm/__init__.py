# SPDX-License-Identifier: Apache-2.0
"""VisionMaster 协议族子包：TCP 客户端、检测结果适配器与任务拍照阶段展示端口。

消费方一律直连子包模块文件路径（零转发层，同 calibration 子包口径）。
"""

from embodied_agent.vision.vm.adapter import VmDetectAdapter
from embodied_agent.vision.vm.client import VmClient
from embodied_agent.vision.vm.task_image import (
    TaskImagePresentationPort,
    TaskImageStage,
    image_stage_scope,
)

__all__ = [
    "TaskImagePresentationPort",
    "TaskImageStage",
    "VmClient",
    "VmDetectAdapter",
    "image_stage_scope",
]
