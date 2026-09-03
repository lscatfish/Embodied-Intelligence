# 2026-09-03 agent/observation 基础（models + sites）+ AssemblyWorkspace 固连扩展（#1333 W2）

## 新增/变更功能点

- 新建 `src/embodied_agent/agent/observation/`（#1333 grilling 1/7 与类型归属决议）：
  - `models.py`：探索状态域不可变值对象——`RelationState`/`BlockOnSlotRelation`、`RegionStatus`/`SemanticRegionBinding`、`ExplorationFailure`、`ExplorationSnapshot`（公开查询 `binding_for`（状态秩 confirmed > candidate > unresolved/inconsistent > unknown，同秩取最后写入）/`entities_for`（tray_area→全部槽观测、block_area→全部块观测、其他 role 空）/`relations_for`/`relations_for_block`）；import `vision/models.py` 契约（M0 值对象只消费不改），依赖单向 agent → vision。
  - `sites.py`：观察点配置唯一真实实现——schema v2 平铺 sites 落 `runtime_config/observation_sites.json`；`ObservationSiteStore`（文件 backed：init 加载/变更即存/缺失写默认三主 site 文档）；`sites_for(role)`（enabled 过滤 + priority 升序、同秩保文件序）；`add_sub_site`/`remove_sub_site`/`site_label`/`base_site_id`；v1 `observation_stations.json` → v2 启动自动升级（升级代码注明删除时限：随 W3b 退役）；`eligible_waypoints` 站位过滤纪律公共函数（未示教跳过 + 20mm 去重，自 prior.eligible_stations 提取）；`OBSERVATION_SITES_CONFIG_ITEM` 配置项描述符（v1/v2 双注册过渡窗口）。
- `workspace.py`（#1333 grilling 4/7 全六条）：
  - 新状态：`_relations`（instance_id → `BlockOnSlotRelation`，frozen 演进=整条替换）、`_instance_colors`、`_tray_baseline`/`_tray_baseline_angles`、`_exploration`。
  - 新方法：`record_block_on_slot`/`mark_relation_anomalous`/`relation_for_block`/`relations_for_slot`/`tray_slot_state`（`SlotState` 三态纯派生）/`record_tray_baseline`（基线即建图先验，同步写 `_mapped`）/`publish_exploration`/`current_exploration`。
  - **`record_placement` 删除**（不留兼容包装）：`is_tray_occupied`/`placement_of`/`placed_exclusions`/`placed_blocks` 对外签名与语义不变，内部从固连关系+基线派生；`reset_game` 扩展清空关系/实例色/基线/快照；`_apply_board_transform` 传播基线槽位（排除圆心=CONFIRMED 关系对应基线槽坐标，板动自动跟随，`_placed_positions` 移除）。
- `step.py`：唯一调用点 `record_placement` → `record_block_on_slot(instance_id=多目测量实例, slot_id=槽键, reason="placement_action")`；复检 FAILED → 追加 `mark_relation_anomalous("placement_check_failed")`（ANOMALOUS 仍占槽不进排除集，播报语义留 W3b）。
- GUI/组合根改接：`GuiServer.sites = ObservationSiteStore`（`self.stations` 旧链过渡保留，W3b 退役）；新路由 `api/observation_sites.py`（`/api/observation-sites` GET 平铺站点 / POST sub / DELETE sub，area 口径→site/role 口径）替换旧 `api/observation_stations.py`；`api/agent.py` 点位删除保护改 `gui.sites.sub_waypoints()`；`config.py`/`config_committer.py`/`runtime_config.py`/`cli.py` 接入 `observation_sites.json`（双注册）；前端 `api.js`/`CalibrationView.vue`/locale/测试同步 sites 口径。
- 测试：新建 `tests/embodied_agent/agent/observation/`（`test_models.py` 快照查询/不可变 + `test_sites.py` v2 读写/升级/过滤排序/公式锁/validate/过滤纪律，共 41 项）；`test_workspace.py` 扩展 4/7 六契约（关系派生/固连建立/异常标记/SlotState 三态/旧查询等价/reset/板跟随传播基线）；`testkit_data.py` 加 `tray_baseline_snapshot`/`block_instance_snapshot` 快照工厂。

## 测试结果

- `uv run ruff format/check src/ tests/`：通过。
- `uv run pytest tests/embodied_agent/agent/ -q`：472 passed。
- `uv run pytest tests/embodied_agent/gui/ -q`：345 passed。
- `uv run pytest tests/embodied_agent/vision/test_observation_models.py -q`：6 passed。
- 前端 `npm test`（Vitest）：17 文件 88 passed（借主仓 node_modules junction 运行，运行后已清理）。

## 遗留问题 / 下一步（W3/W3b）

- `explorer.py`/`assessment.py`（ObservationExplorer 探索编排与单帧评估）按 #1333 目录结构决议属 `agent/observation/`，由后续批次接入；本批生产链路尚无 `publish_exploration` 调用方，任务流中实例色/基线登记是过渡缺口（测试侧按配对补装配，见交付报告偏离清单）。
- 叠放（target=block）场景槽键仍按 `WorkspaceObject.tray(target_color)` 派生（过渡近似，与旧 `record_placement` 行为等价），W3b 任务二全面接入时按承载块语义重新定义。
- v1→v2 升级代码与旧 `ObservationStationStore`/`StationProvider` 注入链待 W3b 随观察点旧实现一并退役。
