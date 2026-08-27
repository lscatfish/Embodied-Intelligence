# SPDX-License-Identifier: Apache-2.0
"""逐检测面积口径估平面接触 z（#639：掩码像素面积 + 质心二分反解）。

原属 `calibration/capture_utils.py`（issue #717 迁入 vision：估高是
GlobalCameraModel.estimate_plane_touch_z 的逐检测批处理包装，随解算消费方
归属 vision；平面标定会话经合法单向 calibration→vision 引用）。

平面标定会话（跨帧聚合）与 OpenCV 后端解算（估高后继续 transform）共用
此单点实现，防跨模块复制「逐检测估高循环」。
"""

from __future__ import annotations

import asyncio


async def estimate_touch_zs(model, detections: list[dict], capture_pose, size_mm: float) -> list[float | None]:
    """逐检测估平面接触 z，与 detections 平行返回。

    估高越界（ValueError，个别误识别轮廓）的检测返回 None——调用方跳过该检测、
    不中止整帧。
    """
    estimates: list[float | None] = []
    for det in detections:
        try:
            estimates.append(
                await asyncio.to_thread(
                    model.estimate_plane_touch_z,
                    float(det["area"]),
                    (float(det["center_u"]), float(det["center_v"])),
                    capture_pose=capture_pose,
                    size_mm=size_mm,
                )
            )
        except ValueError:
            estimates.append(None)
    return estimates


__all__ = ["estimate_touch_zs"]
