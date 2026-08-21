# 2026-08-18 issue #507 布局持久化：多份命名布局存档

分支：`feat/507-sim-layout-store`（基于 sim，PR 回 sim）。Issue：#507。

## 修改文件

- `src/simulator/entities.py`：新增布局 DTO——`LayoutBlock`（color + 基系完整 3D pose3d）、`LayoutCard`（slot_index/x/y/yaw + image bytes|None）、`LayoutData`（workbench 基系 / tray 工作台局部系 / blocks / cards），坐标口径写进 docstring
- `src/simulator/layout_store.py`（新）：布局存档存取服务对象（唯一文件 I/O 层）——`sniff_image_ext`（全仓库唯一魔数嗅探）、`LayoutStore`（snapshot/save/load_data/apply/list_layouts/delete + last 指针 read/write/clear）、`_NAME_RE` 命名白名单、严格校验（非法 YAML/未知键/bool 非数/颜色非法/卡片缺 slot 重复/图片引用非纯文件名/方块缺色/slot 越界 → SimulatorError 带路径）
- `src/simulator/world.py`：新增 `apply_layout(data)` 纯数据应用（持有中拒绝 → 写 workbench/tray/卡片 → `_sync_fence_to_engine`+`_sync_plate_to_engine` 重镜像（不调 sync_entities_to_engine，防缓存重镜像毁翻倒）→ 方块基系 3D set_pose 直写 → 沉降 RANDOMIZE_SETTLE_STEPS → 落槽 state 由 tray.slot_at 几何再推导）；模块 docstring 补布局应用说明
- `src/simulator/runner.py`：`run_sim` 新增 `layout_root` 参数；世界构造后、服务拉起前经 `LayoutStore.read_last` 恢复 last 布局（损坏 → 警告 + 回默认）；面板工厂注入同一 `layout_store` 实例（消除面板与启动恢复两 store 分叉）
- `src/simulator/web/app.py`：新增 GET /api/layouts + POST save/load/delete 四端点 + `_LayoutActionRequest`；`create_panel_app` 增 `layout_store` 参数（缺省自建）；`_sniff_image_media_type` 重构为基于 `sniff_image_ext` 映射（删本地魔数常量）；模块 docstring REST 一览补四行
- `src/simulator/web/static/index.html`：侧栏「裁判模式」之后加「布局存档」区（输入名 + 保存 / 下拉 + 载入/删除）；`input[type="text"]` 与 number 同款样式
- `src/simulator/web/static/app.js`：`fetchLayouts`（last 标注「当前」）、save/load/delete 三 handler（load 成功 → pollView(force) + 刷新两张卡贴图 + 刷列表）、`initPanel` 首帧接入
- 测试：`tests_simulator/test_layout_store.py`（新）、`test_panel_layouts.py`（新）、`test_sim_cli.py`（增 3 个启动恢复用例）
- 文档：`src/simulator/AGENTS.md`（文件地图/工厂签名/一键启动/测试段）、`src/simulator/README.md`（面板操作补「布局存档」区）、根 `AGENTS.md`（data/ 行备注追加 sim_layouts/）

## 新增/变更功能点

1. 多份任意命名布局存档：每份 = `data/sim_layouts/<布局名>/`（layout.yaml + 卡片图片文件 `card<slot>.<ext>`），`data/` 已整体 gitignore 不进 git
2. 面板三操作：保存（输入名，同名覆盖）/ 载入（列表选择）/ 删除；`GET /api/layouts` 回列表 + last 指针
3. `run_sim` 启动自动恢复 last 布局（指针缺失/失效/存档损坏 → 警告日志 + 回默认布局，#507 定案语义非兜底）
4. 存档 = 静止世界快照：workbench（基系）/tray（工作台局部系）/卡片 + 六方块基系完整 3D 位姿（翻倒四元数忠实还原，不经 upright 重镜像）+ 卡片图片字节无损 round-trip
5. 持有中禁止保存与载入（明确「先放下」原因）；运动中保存/载入 409（executor.busy）；场景锁只锁载入（场景级重摆），保存/删除不受锁影响
6. `load_data` 严格校验 + schema 完整性前移：方块恰为六色各一、任务卡恰为 slot {1,2} 各一——缺一/多一/越界在载入层拒绝，杜绝 apply_layout 中途抛错留下半应用世界
7. 魔数嗅探全仓库唯一（`sniff_image_ext`，web 媒体类型映射基于它）；`_NAME_RE` 命名白名单防路径穿越；卡片图片引用限定同目录纯文件名（防 `..` 逃逸）

## 测试结果

- `uv run pytest tests_simulator/ -q`：基线 208 → 最终 243 全绿（新增 35：test_layout_store 22、test_panel_layouts 10、test_sim_cli 恢复 3）
- `node --test tests_simulator/panel_js/`：37 全绿（前端改动无回归）
- `ruff check/format src/simulator tests_simulator`：通过

## 遗留问题或下一步

- 无遗留代码问题。面板「布局存档」区交互为浏览器人工验证项（headless 无法覆盖），真机接入后按需人工冒烟。
- 已按双轴评审修复：B1（runner 传 layout_store）、S1（图片文件名逃逸）、F2（schema 完整性前移）、S2/S3（损坏存档 e2e/面板层测试）、F3（yaml.safe_dump 取舍注释）、F4（本日志）。S4（Windows 保留名 CON/NUL 等）与 F5（重复魔数嗅探）为非强制项，未处理。
