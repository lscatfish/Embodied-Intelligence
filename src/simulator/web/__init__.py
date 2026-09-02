# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板子包（issue #407）。

`app.create_panel_app(world, renderer)` 返回 FastAPI 应用：REST 快照/裁判操作 +
腕部相机 JPEG + 无构建纯静态 three.js 前端（static/）。uvicorn 启动归 CLI（issue #408）。
"""
