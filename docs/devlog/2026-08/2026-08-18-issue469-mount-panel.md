# 2026-08-18 issue #469：仿真面板工具头安装参数实时调节机制（滑块调参）

## 背景与目标

工具头安装参数（相机五参 + 吸盘四参）此前只能手编 `simulator.yaml` + 重启生效。
#485 已交付 `rematerialize`（吸盘参数运行时重建引擎场景），本票把它接到面板上：
滑块实时调参 + 显式保存写回 YAML。设计定案见 issue #469 grilling（相机字段直写 +
吸盘 rematerialize；保存不自动落盘、显式按钮；运动中拒调 409）。

## 修改文件

- `src/simulator/motion_executor.py` — `MotionExecutor` 加 `busy` 只读属性
  （运动锁占用中为 True，`asyncio.Lock.locked()`；只增不改）
- `src/simulator/mount.py` — 新增 `save_toolhead_mount`（ruamel.yaml round-trip 写回，
  保留注释/格式/未知节，只写 camera/suction 两节合法键，文件缺失新建）；
  模块 docstring「手工编辑、重启生效」措辞改为「面板实时调节 + 显式保存写回」
- `src/simulator/web/app.py` — 新增 4 个 REST 端点（GET/POST /api/toolhead/mount、
  /api/toolhead/mount/save、/api/toolhead/mount/reload）+ pydantic 模型 +
  `_current_mount`/`_mount_dict` 助手；模块 docstring REST 一览同步
- `pyproject.toml` — 主依赖新增 `ruamel.yaml>=0.18.0`
- `src/simulator/web/static/panel_logic.js` — 调参纯逻辑：`MOUNT_GROUPS`（参数分组 +
  滑块宽松范围）、`mountRequest`（载荷组装）、`flattenMountResponse`（回显铺平）
- `src/simulator/web/static/index.html` — 「工具头安装参数」区块（滑块/数值输入/保存/
  重置按钮 + 状态条）+ 样式
- `src/simulator/web/static/app.js` — 工具头安装参数面板接线（建控件、回读、调参
  提交、保存/重置、错误透出后回读复位）
- `tests_simulator/test_panel_mount.py` — 新增 14 例端点测试
- `tests_simulator/panel_js/panel_mount.test.mjs` — 新增 4 例 node 纯逻辑测试
- 文档：`docs/adr/0018-simulator-toolhead-mount-geometry.md`（决策 3 措辞 +
  Considered Options 面板滑块条目改为「已采纳」）、`src/simulator/AGENTS.md`
  （一键启动/mount.py 条目/web 条目/重物化关键语义/测试小节）、
  `src/simulator/web/README.md`（端点/面板操作/纯逻辑/测试覆盖）、
  `simulator.yaml`（顶部注释）

## 功能点

- `POST /api/toolhead/mount`：九参数全量或部分。吸盘参数 → `world.rematerialize`
  重建引擎场景；相机参数 → 字段直写（活参数不重建）。`MotionExecutor.busy`（运动中）
  → 409「运动中拒调」；非法吸盘倾角（SuctionSpring 构造校验）→ 422；空请求体 → 400
- `POST /api/toolhead/mount/save`：`save_toolhead_mount` 写回 simulator.yaml
  （ruamel round-trip 保留注释/格式/未知节），只持久化不改运行态
- `POST /api/toolhead/mount/reload`：`load_toolhead_mount` 重读重置运行态，
  吸盘同样走 rematerialize；busy → 409
- `GET /api/toolhead/mount`：当前九参数回显（滑块回显源；视图载荷的 suction 段只有
  安装几何派生，原始倾角 tilt_sx/tilt_sy 不在此列）
- 前端：滑块 + 数值输入双控（数值为权威、不预设硬边界，滑块给宽松范围；非法值经
  409/422 透出显示，失败后回读权威值复位）；调参即时生效不落盘；保存/重置按钮
- 纯逻辑分层：#487 基建——参数分组/载荷组装/回显铺平抽 panel_logic.js，node 单测

## 测试结果

- `uv run pytest tests_simulator/ -v`：164 passed（含新增 test_panel_mount.py 14 例）
- `node --test "tests_simulator/panel_js/*.test.mjs"`：24 pass（含新增 4 例）
- `uv run ruff check src/ tests_simulator/` 与 format：干净
- TCP 协议零改动（既有 test_robot_server 兜底）

## 遗留问题 / 下一步

- 相机 dx=0.10 占位值与 rx/ry 默认值待真机实测后回填——面板滑块落地后此流程变为
  「面板调节 + 保存」（issue #469 跟踪）
- 真浏览器手动验证（滑块拖动/数值输入/保存/重置/运动中 409 提示）待用户按
  web/README.md 清单执行
