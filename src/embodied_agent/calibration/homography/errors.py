# SPDX-License-Identifier: Apache-2.0
"""homography 域会话错误与依赖守卫（issue #841：从 sweep.py 拆出，sweep/scanner 两用）。"""

from __future__ import annotations

from typing import Any


class HomographySessionError(Exception):
    """会话层错误：路由转换为 HTTPException（status_code + detail 保持 API 契约）。"""

    def __init__(self, detail: Any, status_code: int = 400):
        super().__init__(str(detail))
        self.detail = detail
        self.status_code = status_code


def require_robot(robot):
    """robot 未注入时统一 503（anchor/tip/sweep 都需要真实位姿 I/O）。"""
    if robot is None:
        raise HomographySessionError("机器人服务未注入", status_code=503)
    return robot


__all__ = ["HomographySessionError", "require_robot"]
