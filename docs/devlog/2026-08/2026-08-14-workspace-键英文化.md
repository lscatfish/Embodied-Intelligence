# 2026-08-14 workspace 内部建图键统一为英文（issue #391）

## 修改文件

- `src/embodied_agent/agent/workspace.py`
- `tests/agent/test_board_follow.py`
- `tests/agent/test_board_pose.py`
- `tests/agent/test_vision_service.py`

## 变更功能点

- `WorkspaceObject._key` 私有属性退役：产中文键（"T_红"）的历史实现删除，`_mapped` / `_mapped_frame_angles` 全部读写点（record_mapping / prior_positions / prior_frame_angle）改走 `constellation_key`（#390 确立的英文缝键唯一生产者）。
- `tray_constellation()` 简化：`_mapped` 键已是英文缝键，直接透传为 constellation 键（原"中文键 → 构造 WorkspaceObject → 再转英文"的转译层删除）；产出键值与落盘格式逐位不变。
- `WorkspaceObject` / `constellation_key` docstring 同步：中文只留在展示/语音层。
- 测试 fixture 键语言同步（断言零改动）：`test_board_follow.py` 的 `_TRAY_PRIORS` 六槽键改英文（"T_RED" 式），检测口径辅助函数经 `to_zh` 恢复中文色（fake 按任务中文色查询，口径不变）；`test_board_pose.py` 施加器键无关测试的占位键改英文；`test_vision_service.py` 注释同步。

## 行为变化声明

- 对外接口不变：`record_mapping` / `prior_positions` / `prior_frame_angle` 仍接受 `WorkspaceObject`；`tray_constellation` / 落盘字符串逐位不变。
- 内部语义变化：workspace 内存建图键从中文（"T_红"）变为英文（"T_RED"）。`_mapped` 与 `_mapped_frame_angles` 是内存字典，不落盘、不上 TCP/WS、不进文件，无兼容性风险（issue #391 背景核实）。

## 测试结果

- `uv run pytest tests/agent/ -q`：629 passed（workspace 行为锁三件套 test_workspace / test_board_follow / test_mapping_single_station 断言未动）
- `uv run pytest tests/ -q`：1517 passed, 16 skipped
- `uv run ruff check src/ tests/ tools/` 与 `ruff format --check`：通过

## 遗留问题

- 无。后续如有代码仍手拼 "T_红" 式键或直接读写 `_mapped`，应统一走 `WorkspaceObject.constellation_key`。
