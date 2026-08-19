# 2026-08-19 simulator 顶层 14 文件按领域下沉 6 子包（issue #527）

分支 `feat/527-sim-subpackages`（基线 sim @ 93c307f，即 #529 合入后），7 个功能提交 + 本日志。前置 #526（断环）已在 #529 落地。

## 修改文件（git mv 为主，42+ 文件）

- `config/`（mount、settings）、`world/`（entities、spring、errors、world、layout）、`render/`（camera、renderer）、`motion/`（motion_executor）、`net/`（robot_server、vision_server）、`store/`（layout_store）——六个新子包各带 `__init__.py` 门面；顶层仅剩 `__init__.py / cli.py / runner.py`
- 全部包内互引与 tests_simulator 深导入改**模块全路径**（`simulator.world.world` 等），旧模块路径消失不留 shim
- 根 `__init__.py`：54 符号门面不变，改从子包聚合；门面定性过渡态（#530 逐步消除）

## 新增/变更功能点（纯 relocation + 三处必要修正）

1. **CAMERA_DX_DEFAULT 归位 world/entities.py**（票面"顺手修"）：解开 entities→mount 倒挂；config.mount 反向 import 属过渡 re-export（#530）
2. **config⟲world 门面导入环消解**：world/world.py 与 world/layout.py 对 config.mount 的类型改 `TYPE_CHECKING` + 方法内延迟导入（与既有 default_world 延迟导入先例同款）；根门面恢复字母序、无 isort:skip
3. **路径深度**：mount.py 与 layout_store.py 的 `parents[2]`→`parents[3]`（MOUNT_CONFIG_PATH / LAYOUT_DIR_DEFAULT 仍锚仓库根）
4. **logger 名**：robot_server/vision_server 迁移后 `__name__` 变化，test_robot_server.py:329 断言同步（唯一断言改动）
5. 文档：README 目录树、AGENTS.md 文件地图按子包重排、根 AGENTS.md 行补子包句、评审报告 `docs/design/simulator-modularization-review.md` 入库、十余处 docstring/注释陈旧路径清理

## 测试结果

- `pytest tests_simulator/ -n 4`：248 passed（数量与基线一致）
- `pytest tests/protocol/`：5 passed；`pytest tests/`：1521 passed, 16 skipped
- `node --test panel_js`：37 pass；`ruff check/format`：全过；`embodied-sim --help` 正常
- 双入口冒烟：`import simulator.config.mount` / `import simulator.world.entities` 独立进程均 OK（解环验证）
- 双轴评审（Spec 3 条建议 0 阻断 / Standards 5 条建议 0 阻断）全部关闭，落档 `.scratch/reviews/feat/527-sim-subpackages-{spec,standards}.md`

## 遗留问题 / 下一步

- 门面 re-export（根 54 符号 + 六子包门面 + TABLE_HALF_EXTENT renderer 重导出 + CAMERA_DX_DEFAULT config.mount 重导出）全部定性过渡态，消除进度跟踪 #530（评审转来 3 项已登记）
- #528（tests 三大块重组、tests_simulator 并入 tests/）解除阻塞，建议下一步做
- config.mount → world.{errors,spring,entities} 的正向依赖是包级耦合的根（world 域类型被配置层消费），若未来想彻底单向化需把 SimulatorError 等中性化——暂不做，已在 #530 备注
