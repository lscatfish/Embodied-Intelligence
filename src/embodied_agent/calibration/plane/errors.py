# SPDX-License-Identifier: Apache-2.0
"""平面标定会话业务错误（issue #842 自 ``plane/session`` 下沉独立成件）。"""

from typing import Any


class PlaneCalibrationError(Exception):
    """平面标定会话业务错误：路由转换为 HTTPException（status_code + detail 保持 API 契约）。"""

    def __init__(self, detail: Any, status_code: int = 400, reason: str | None = None):
        super().__init__(str(detail))
        self.detail = detail
        self.status_code = status_code
        self.reason = reason


__all__ = ["PlaneCalibrationError"]
