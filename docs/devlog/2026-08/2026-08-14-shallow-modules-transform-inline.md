# 浅模块处置：transform 包内联消灭 + get_pose/read_pose 合并（issue #424，母 #380）

## 修改文件

**源码（transform 包内联消灭）**

- `src/embodied_agent/transform/`（整包删除：`__init__.py`、`coordinate.py`）
- `src/embodied_agent/vision/vm_adapter.py` — `camera_to_robot` 三行算术（拍照位姿 + 偏移 mm→m + 相机→吸盘平移，Z=work_z）内联进 `detect`；构造签名 `VmDetectAdapter(vm, transform)` → `VmDetectAdapter(vm, config)`
- `src/embodied_agent/vision/models.py` — VisionObject docstring 中 CoordinateTransform 提法同步更新
- `src/embodied_agent/robot/service.py` — 删除构造死参数 `transform`（收了从未使用）与对应 import
- `src/embodied_agent/cli.py` — 删除 `CoordinateTransform` 构造与注入，VM 后端直接 `VmDetectAdapter(vm_client, config)`，`RobotService` 去掉 transform 实参

**源码（get_pose/read_pose 合并）**

- `src/embodied_agent/robot/service.py` — `get_pose(*, logged: bool = True)`；`read_pose` 删除（合并）
- `src/embodied_agent/logging_utils.py` — `@logged` 新增保留参数约定：调用方传 `logged=False` 时本条调用完全静默（不打调用/结果/异常日志）
- `src/embodied_agent/debug/arm_routes.py` — `/arm/pose` 250ms 轮询改 `get_pose(logged=False)`（刷屏防护语义保留）

**测试**

- `tests/vision/test_vm_adapter.py` — 适配新构造；新增 `test_solve_uses_capture_pose_origin` 承接原 `TestCoordinateTransform.test_camera_to_robot` 行为锁（pose(0.3,-0.2)+(100,-50)mm→(0.4,-0.25)m）
- `tests/agent/test_core_modules.py` — 删 CoordinateTransform import 与 `test_camera_to_robot`；类更名 `TestTargetComposition`（余下目标合成/均值测试），`_robot_service` 构造去 transform
- `tests/agent/test_robot_service.py` / `tests/agent/test_vision_service.py` / `tests/agent/test_agent_flow.py` / `tests/e2e/test_assembly_smoke.py` / `tests/replay/conftest.py` — 构造点适配
- `tests/debug/test_arm_routes.py` — 三处 read_pose 适配（mock 删除、`assert_awaited_once_with(logged=False)`、502 用例改 get_pose）
- `tests/infra/test_logging.py` — 新增 `test_logged_false_skips_logging` / `test_logged_true_by_default` 锁定 @logged 静默约定

**工具**

- `tools/place_verify/main.py`、`tools/vision_error/main.py` — `RobotService` 构造去 `CoordinateTransform(config)` 实参与 import

**文档（同 commit）**

- `docs/design/09-transform.md` 删除（transform 包退役；归档区/devlog 中的历史提及保留不动）
- `docs/design/coordinate-system.md` — VM 公式段改内联表述；文件索引表 transform 行换成 vm_adapter 行
- `docs/design/03-vision.md` — 坐标系说明改内联表述；文件结构图补 `vm_adapter.py`、删已不存在的 `transformer.py` 行
- `docs/design/04-robot.md` — `RobotService.__init__` 签名去 transform；`get_pose` 签名补 `logged`
- `docs/design/07-agent.md` — AgentContext 文档快照删除过时 `transform: CoordinateTransform` 行
- `AGENTS.md`（根） — 模块导航表顶层文件定位去 "transform"
- `src/embodied_agent/AGENTS.md` — 删 `transform/coordinate.py` 条目
- `src/embodied_agent/vision/AGENTS.md` — vm_adapter 条目与"后端注入"约定改内联表述

## 新增/变更的功能点

1. VM 相机→基坐标解算内联进 `VmDetectAdapter.detect`，全库不再有 `CoordinateTransform`/transform 包；`camera_to_suction_dx/dy`、`work_z` 配置字段保留（手工配置，config_committer 分类不变）
2. `RobotService` 构造无死参数；`read_pose` 零残留
3. `@logged` 保留参数约定 `logged=False` 完全静默；`get_pose(*, logged=True)` 缺省打业务日志不变，调试轮询传 `logged=False`

## 测试结果（全部通过）

- `tests/vision/test_vm_adapter.py` + `tests/agent/test_core_modules.py` + `tests/agent/test_robot_service.py` + `tests/debug/test_arm_routes.py`：172 passed
- `tests/agent/test_agent_flow.py` + `tests/agent/test_vision_service.py` + `tests/e2e/test_assembly_smoke.py`：42 passed
- `tests/replay/`：40 passed
- `tests/infra/test_logging.py` + `tests/gui/test_log_visibility.py`：20 passed（含新增 2 例）
- `uv run ruff check src/ tests/ tools/`：All checks passed；`ruff format --check`：通过
- grep 锁：`CoordinateTransform` / `embodied_agent.transform` / `read_pose` 在 src/tests/tools/docs 活文档零残留（仅历史归档与"退役说明"注释保留）

## 遗留问题 / 下一步

- 全量 `uv run pytest tests/` 由 PR 评审阶段与合并前在主会话统一执行（本票按文件面零重叠约定只跑受影响子集）
- ADR 0009 按票面决议不动（VM 协议层照旧）
