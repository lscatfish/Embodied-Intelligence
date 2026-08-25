# 2026-08-24 sim S1：web/app.py 拆分 web/routes/ 路由子包（issue #868）

## 背景

`src/simulator/web/app.py` 是 1033 行单工厂：模块常量 + 14 个 pydantic 请求模型 +
`_SceneLock` + 4 个模块级辅助 + `create_panel_app`（内含 `_surface_materials`/`_view`/
`_simulator_error_handler`/`_distortion_dict` 四个嵌套函数与 37 个路由 handler，全部
闭包在工厂内）。域边界只有「文件内注释分区」，新增/维护端点都要读 1033 行。

本票（#868）把域边界兑现到文件系统：`web/app.py` 收敛为组合根（~300 行含 docstring），
新建 `web/routes/` 子包 6 个域路由模块。纯 relocation，HTTP 面零变化，既有测试零改动。
母 issue #867，评审方案见母票。

## 变更

目标结构：

```
web/
├── app.py                  # 组合根：create_panel_app 签名一字不改
│                           #   = 构造 PanelContext + 注册 6 路由 + SimulatorError 全局 handler
│                           #     + /materials/ 与 / 静态挂载
│                           #   保留常量 PANEL_DEFAULT_HOST/PORT、STATIC_DIR、MATERIALS_DIR
│                           #   保留 _SceneLock 与新增 PanelContext
├── yaw_animator.py          # 不动
└── routes/
    ├── __init__.py          # 纯 docstring 子包声明（#530 无门面，不 re-export）
    ├── scene.py             # 视图/画面/裁判拖拽/随机重置/任务卡/场景锁（14 端点）
    ├── layouts.py           # 布局存档（4 端点）
    ├── render.py            # 环境光档/表面材质/镜头畸变（8 端点）
    ├── panel.py             # 吸盘按钮/扶正/yaw 步进（5 端点）
    ├── arm.py               # 机械臂点动/直达（2 端点）
    └── mount.py             # 工具头安装参数（4 端点）
```

- `web/app.py`（1033 → ~330 行）：删掉 14 个请求模型、4 个模块级辅助、37 个 handler；
  `create_panel_app` 签名与返回 FastAPI 完全等价；新增 `PanelContext` dataclass
  （world/renderer/executor/layout_store/capture_renderer/scene_lock/yaw_animator +
  `view()` 方法 = 原 `_view()` 闭包，附加字段顺序 scene_locked/lighting/wrist_light/
  materials 不变）；`_SceneLock` 保留在组合根；6 个 `register_xxx_routes(router, ctx)`
  经 `app.include_router` 注册；材质目录校验 + `/materials/`（先于 `/` 根挂载）静态
  挂载 + SimulatorError 全局 handler（→409）留在组合根。挂载/注册顺序保证
  `/materials/` 不被根 StaticFiles 吞掉。
- 符号迁移（按迁移表）：`_view`→`PanelContext.view()`；`_find_card`/`_sniff_image_
  media_type`/`_IMAGE_MEDIA_TYPES`→scene.py；`_surface_materials`/`_distortion_dict`
  →render.py；`_current_mount`/`_mount_dict`/`_CAMERA_FIELD_ATTRS`/`_SUCTION_FIELD_
  ATTRS`→mount.py；`JOG_TRANS_AXES`/`JOG_ROT_AXES`/`GEAR_NAMES`→arm.py；14 个请求
  模型按域归属；`_MoveRequest`/`_LockRequest`/`_RandomizeRequest`→scene、
  `_LayoutActionRequest`→layouts、`_LightingRequest`/`_MaterialActivateRequest`/
  `_DistortionRequest`→render、`_RightBlockRequest`/`_RotateYawRequest`→panel、
  `_JogRequest`/`_GotoRequest`→arm、`_CameraParams`/`_SuctionParams`/`_MountRequest`
  →mount。
- 关键实现细节：test_panel_mount.py / test_panel_distortion.py 对
  `simulator.web.app.save_toolhead_mount` 等 4 个配置函数的 monkeypatch 是既有测试
  零改动的前提——组合根保留这 4 个导入（`# noqa: F401` 注释说明），render.py/mount.py
  经 `import simulator.web.app as _app` 在调用时 `_app.save_camera_distortion(...)` 等
  解析，monkeypatch 才生效；直接 `from config.mount import` 会导致调用绑定原始函数、
  测试写真实 simulator.yaml 的隐患。
- `src/simulator/AGENTS.md`：web 段增量追加（web/ 条目改为「组合根」描述 + 新增
  `web/routes/` 子包条目含域名与端点归属表），未重排/改写其他行。

## 测试结果

- `uv run pytest tests/simulator/ -v`：全绿（WebGL 真实出图测试无浏览器自动 skip，属
  正常；面板端点 test_panel_app/arm/ux/layouts/lighting/materials/distortion/mount
  全部走 create_panel_app 公开入口通过）。
- `node --test "tests/simulator/panel_js/*.test.mjs"`：全绿。
- `uv run ruff check src/ tests/`、`uv run ruff format src/ tests/`：通过。
- 自查：`grep -c "@app\." src/simulator/web/app.py` == 0（app.py 无任何路由装饰器）；
  `grep -rn "@router\." src/simulator/web/routes/` == 37（6 域合计 37 个路由装饰器，
  与拆分前端点数一致）。

## 遗留问题 / 下一步

- `web/README.md:89` 「app.py — FastAPI 工厂与全部 REST 端点」表述随拆分略过时
  （app.py 已是组合根，handler 在 routes/）。该文件不在本票编辑白名单内（#868 文件面
  白名单仅 app.py/routes/AGENTS.md/devlog），未改动；建议后续票或主会话顺手同步为
  「组合根 + routes/ 子包」。
- routes 子模块直接 import（不经 app.py）会触发 app.py ↔ routes 的循环 import 地雷
  （app.py 顶部 import routes、routes/render|mount 顶部 `import simulator.web.app`）。
  当前仓库内没有任何代码直接 import routes 子模块（全走 app.py 公开入口），属理论
  风险；后续新增消费方应从 `simulator.web.app` 或经 app.py 导入。
- 后续 #871/#872 若继续动 web 段，注意 AGENTS.md 第 31 行超长 web/ 条目仍是单行，
  追加时勿重排。
