"""Debug 子包：模块级调试 REST API（/api/debug/*）。

与业务路由（gui/routes.py）完全独立：只读调用各服务对象的公开方法，
不改任何业务状态。issue #21 / #67。

- arm_routes：机械臂手动 jog 调试（笛卡尔 6 自由度 + 点位快捷操作）
- vision_routes：视觉模块调试（从 gui/debug_routes.py 迁入）
"""
