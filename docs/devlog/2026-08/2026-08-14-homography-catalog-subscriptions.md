# 2026-08-14 HomographyCatalog 单实例 + 订阅列表 + compensation 漏刷修复

issue #401（母 #375）。核心：「写入即通知」从布线约定升级为目录内置机制；进程内生产实例归一；顺带修复 homography 变更不刷新 placement_compensation 的漏刷缺陷。

## 修改文件

- `src/embodied_agent/calibration/homography_catalog.py`：`on_change` 单回调改订阅者列表——新增 `add_subscriber`/`remove_subscriber`，`_notify` 逐个广播 + 逐订阅者 try/except 异常保护（照 speech client `_connection_change_callbacks` 先例）；构造参数 `on_change` 保留为「注册首订阅者」便捷写法（向后兼容）。写入路径触发点（publish/choose_default/discard_layer/discard_waypoint）与持久化时机一字未动
- `src/embodied_agent/vision/opencv/backend.py`：`__init__`/`load_all` 改为收注入 `catalog`（必填），删除 `base_dir` 参数与自建兜底；`_calibrations` 快照与 reload/remove 逻辑保留
- `src/embodied_agent/gui/api/homography.py`：`create_homography_router` 加必填 `catalog` 参数，删除 router 内自建实例与 `_apply_catalog_change`/`_reload_vision_calibration`（订阅迁往组合根）；`homography_dir`/`placement_correction` 参数随之退役
- `src/embodied_agent/gui/api/router.py`：`create_router` 加 `catalog` 参数透传；未注入时退化为无订阅者的默认实例（测试/独立用法），不承担通知布线
- `src/embodied_agent/calibration/homography_sweep.py`：删除兜底自建 catalog（`catalog` 改必填），删除随之失效的 `_reload_backend`
- `src/embodied_agent/cli.py`：组合根创建唯一生产实例（提前到检测后端构建前），`load_all`/校正服务/补偿服务/GUI 路由全部共享；三个订阅集中注册——vision 热更新（reload/remove）、placement_correction 刷新、**placement_compensation 刷新（新补，漏刷修复）**
- `src/embodied_agent/runtime_config.py`：启动校验瞬时实例保留（一次性、无通知需求，未动）
- 测试：`tests/vision/test_homography_catalog.py` 新增 4 个订阅机制锁定用例（不经 gui 路由的写入触发全部订阅者/on_change 便捷参数兼容/异常保护/注销）；`tests/vision/test_homography_layers.py` 新增 compensation+correction 刷新订阅覆盖用例，`calib_client` fixture 改组合根同构接线；`test_calibration_api.py` fixture 补同构订阅接线；backend 构造/路由创建相关 8 个测试文件适配注入签名
- 文档：`calibration/AGENTS.md`（订阅机制 + 实例归一 + sweep 必填注入）、`vision/AGENTS.md`（backend 注入、load_all 签名、订阅广播归属）、`gui/AGENTS.md`（路由只消费注入实例，通知归目录订阅 + 组合根）

## 新增/变更的功能点

- HomographyCatalog 订阅者列表：`add_subscriber`/`remove_subscriber`，异常隔离广播
- **行为修复（显式声明）**：homography 变更（发布/切默认/删层/删观察位）现在会刷新 placement_compensation（`refresh_state` 重解析指纹链 + 经验重读）。此前 `_apply_catalog_change` 只刷 placement_correction，compensation 侧靠指纹门控，漏刷 = 重标后补偿经验静默失效不报错；本票补上 ADR 0013 指纹失效链缺失的一环
- 生产进程内 HomographyCatalog 实例唯一（cli 组合根），任何新写入路径天然获得通知

## 测试结果

- 核心子集 105 通过：tests/vision/test_homography_*.py（catalog/layers/sweep/calibration/cancel）+ tests/gui/test_homography_frontend_contract.py + tests/agent/test_runtime_config.py
- 适配文件全绿：test_backend_color_profile / test_color_calib_api / test_calibration_api / test_grid_shapes / test_review_fixes / test_route_contract / test_opencv_smoke
- `uv run pytest tests/gui tests/vision tests/agent/test_runtime_config.py`：544 通过
- `uv run ruff check src/ tests/` 与 `ruff format` 通过
- 与 ei-374（#399）并行施工：本票未触碰 compensation_session.py / placement_session.py / pose.py / atomic_io.py

## 遗留问题 / 下一步

- PR base 为 `feat/issue-373-env-atomic-write`；#399 合并后若 compensation_session refresh_state 接线段有冲突，按本票语义（订阅注册在组合根，session 文件零改动）应无冲突
- 评审由主会话派双轴评审代理执行

## 评审处置（双轴评审后追加提交）

- H1（已修）：tools/place_verify/main.py 与 tools/vision_error/main.py 的 `load_all` 调用补注入 `HomographyCatalog()`（本 PR 签名变更的漏网调用点）
- H2/发现1（已修）：gui/AGENTS.md:88 `create_router` 签名条目同步为 `catalog` 必填注入
- 发现3/J1（已修）：`create_router` 删除「未注入退化默认实例」兜底，`catalog` 改必填；9 个不碰 homography 的测试调用点显式传临时目录实例
- 发现2/J6（已修）：三条订阅注册提取为 cli 模块级 `register_homography_catalog_subscribers`，serve 与三处测试夹具（layers/calibration_api/sweep harness）复用同一生产函数——生产漏注册 compensation 订阅时夹具同步变红
- J5（已修）：移除无效 `# noqa: BLE001`（BLE 不在本仓库 ruff select）
- J2/J3/J4（不处置）：评审均判可接受；J4(a) 无防重复注册守卫——列表语义直白、组合根只注册一次，刻意保持简单
- 回归：tests/gui+vision+deploy+runtime_config+compensation_session 622 通过；ruff check/format 全绿；tools/vision_error 33 通过；tools/place_verify 22 红为基线既有损坏（PlacementCorrectionStack 于 #331 移除 placement_correction 参数，该工具测试文件停在 #265 口径，非本 PR 引入）
