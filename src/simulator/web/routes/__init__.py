# SPDX-License-Identifier: Apache-2.0
"""web/routes/ — 仿真 Web 面板路由子包（issue #868）。

`web/app.py` 组合根构造 `PanelContext` 后逐个注册的 6 个域路由模块：

- `scene.py` — 视图/画面/裁判拖拽/随机重置/任务卡/场景锁（14 端点）
- `layouts.py` — 布局存档（4 端点）
- `render.py` — 环境光档/表面材质/镜头畸变（8 端点）
- `panel.py` — 吸盘按钮/扶正/yaw 步进（5 端点）
- `arm.py` — 机械臂点动/直达（2 端点）
- `mount.py` — 工具头安装参数（4 端点）

每域一个 `register_xxx_routes(router: fastapi.APIRouter, ctx: PanelContext) -> None`；
符号经定义模块全路径导入，不 re-export（issue #530 无门面惯例）。
"""
