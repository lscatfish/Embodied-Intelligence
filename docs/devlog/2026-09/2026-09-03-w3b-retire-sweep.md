# 2026-09-03 W3b-B3：observation_stations 退役扫尾 + 文档/日志收口（#1333 最后批次）

## 新增/变更的功能点

- **observation_stations 整体退役（含校正链迁移）**：
  - `cli.py` 组合根新增 `_SitesStationProvider` 适配类：消费 `gui.sites`
    （ObservationSiteStore），`stations(area)` 按区角色（source→block_area、
    target→tray_area）返回轻量站位记录（`_CalibrationStation`：waypoint +
    calibration_owner）；calibration_owner = 该区主 site（`{area}_main`）的 waypoint
    名（子点复用主位标定层，与旧 v1 owner 语义一致），主位自身 owner = 自己 waypoint。
    放置校正/补偿会话代码一行不改（鸭子型只消费 `stations(area)`/`.waypoint`）。
  - 删除 `agent/tasks/observation_stations.py`、`tests/.../test_observation_stations.py`、
    `gui/server.py` 的 `self.stations` 实例与 import。
  - `vision/multiview.py::MainOnlyStationProvider` 独立存在，保留。
- **配置项退役**：`config.py` 删 `capture_positions`/`observation_stations_file` 字段及
  to_groups 引用；`config_committer.py` 删两处引用（live 的 capture_positions、
  restart 的 observation_stations_file）；`runtime_config.py` 删
  `RuntimeConfigPaths.observation_stations` 字段与构造；`cli.py` 删
  `OBSERVATION_STATIONS_CONFIG_ITEM` import/注册与 `config.observation_stations_file` 赋值。
  `agent/observation/sites.py` 的 v1→v2 文件迁移逻辑保留不动。
- **STEP_FAILED 去留**：全仓（含 gui 前端静态资源/JS/json）grep 无消费者（无生产者、
  无前端消费）→ 删枚举成员 + `task_activity.py` 渲染分支 + `gui/task_image_presentation.py`
  投影分支 + 相关测试（test_task_activity / test_task_image_presentation）。
- **前端同步**：`frontend/src/locales/{zh,en}.json` 删 `capture_positions` 配置面板翻译键
  （后端配置项已退役，前后端严格对应）。
- **测试残留清理**：`testkit_data.py` 子点位命名改经 `sites.sub_site_name` 派生、
  区主观察位改经 `robot_protocol.waypoint_names` 派生（AREA_MAIN_STATIONS 退役）；
  `test_runtime_config.py` 删 v1 站位生成/校验用例（`TestObservationStationsConfig`），
  新增 `TestObservationSitesConfig`（仅锁组合根注册表新根生成默认文档，v2 schema 校验
  在 observation/test_sites.py，不重复）；`gui/conftest.py` 删 observation_stations_file；
  `gui/payloads.py` 文档字符串改 sites 常量口径。
- **AGENTS.md 全量同步**：`agent/AGENTS.md`（tasks/assembly 文件地图删 prior/visual_search/
  observation_stations 条目、board_follow 条目改「触发裁决单职责」、step/task 条目按 v2
  链路改写、任务二装配位置先验节改写为 explorer bootstrap）；`tests/AGENTS.md`
  （step_testkit/testkit_data 条目按新替身族改写）；`vision/AGENTS.md`（service.py 条目
  删 confirm_placed 退役描述）；`tests/embodied_agent/agent/AGENTS.md`（删已退役测试文件
  词典条目、testkit 条目改写）。

## 测试结果

- ruff format/check：通过
- `pytest tests/ -q`：2453 passed, 17 skipped（环境在线性守卫：GPU/webgl/optix/LM Studio）

## 遗留问题 / 下一步

- B2f 并行批次（板跟随锚点修复，改 board_follow.py/step.py/test_board_follow.py/
  test_step_recheck_tiers.py/workspace.py）与本批清单无文件面冲突；合并期需确认
  step/board_follow 的 AGENTS.md 条目描述与 B2f 终态一致。
- 清单外记录（开 issue 候选）：`motion/AGENTS.md` 的 CenteredMeasurement 条目仍列
  confirm_placed 测量入口、`simulator/AGENTS.md` test_e2e_assembly 条目仍列 confirm_placed
  ——均为历史性文档残留，不影响运行，随后续模块文档修订一并处理。

---

# W3b 总览（#1333：任务二观察域 v2 接入与旧链路退役）

- **A（explorer）**：ObservationExplorer 运行时区域探索唯一 I/O 编排者接入，观察域
  models/assessment/sites 值对象与评估/归类纯函数落地。
- **B1（支撑）**：detect_observation 托盘点九色、颜色分工常量收敛 observation/models、
  锚点计数过滤纯块色、candidates_by_color 纯函数、workspace 基线/先验修订。
- **B2（接入 + 退役）**：任务二装配流程接入观察域 v2（单步槽侧 explorer 链路、复检四档、
  BoardPoseFollower 收缩为触发裁决、AssemblyTaskRunner bootstrap）；退役 assembly/prior.py、
  visual_search.py、VisionService.confirm_placed、首选观察位机制。
- **B2f（板跟随锚点修复）**：板跟随锚点口径修复（并行批次，未合入则注明并行中）。
- **已知偏离（评审补记，#1333 双轴评审 P2）**：`explorer.discover` 相对方案 §2
  签名增加 `motion` 参数（motion flow 生命周期绑定单局任务，与 `prior.build`/
  `measure_block` 模式一致；已在 explorer docstring 与 agent/AGENTS.md 记录）。
- **B3（扫尾，本批）**：observation_stations 整体退役（校正链迁移 sites 适配）、v1 配置项/
  字段/注册退役、STEP_FAILED 删除、测试残留清理、AGENTS.md 全量同步、devlog 收口。
