# SPDX-License-Identifier: Apache-2.0
"""GUI 静态前端托管（构建产物固定文件名，见 frontend/vite.config.js）。"""

from __future__ import annotations

from starlette.responses import Response
from starlette.staticfiles import StaticFiles


class NoCacheStaticFiles(StaticFiles):
    """所有静态响应带 Cache-Control: no-cache。

    前端构建产物固定文件名（无 content hash），浏览器缓存失效由本头
    + ETag revalidate 承担；去掉此头会退回启发式缓存，页面更新后仍跑旧 JS。
    """

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response
