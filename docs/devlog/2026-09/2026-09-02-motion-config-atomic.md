# issue 1032：motion/configuration.py `_write_document` 自建原子写未复用 atomic_io 且缺 fsync

## 背景

`MotionConfigurationRepository._write_document`（`src/embodied_agent/motion/configuration.py`）自建「同目录临时文件 + 读回领域校验 + `replace` + `finally` 清理」的原子写骨架，与 `atomic_io._atomic_write`（issue #282 收编的全仓唯一崩溃安全落盘原语）逐语义重合，但缺 `flush + os.fsync`：

- **重复实现违规**：`src/embodied_agent/AGENTS.md` 明文「跨模块原子写与 marker 一律复用它，不得各抄一份」；本函数是 #282 收编 calibration 簇时漏网的平行实现（git blame 始于 173d0bb0，2026-08-03，此后 d166e672/#813、80ee0c50/#581、4ff5bb88/#240 多次触碰均未迁移）。
- **耐久缺口**：无 fsync 时 rename（目录项替换）可能先于数据块回写持久化，断电窗口内 assignments.json 可为空/半截。启动链 `serve()` → `prepare_runtime_config` → `_validate_motion_assignments` → `load()` 抛 `MotionConfigurationError` → 包成 `RuntimeConfigError` → Agent 与 GUI 整机拒绝启动，现场只能 SSH 删文件重做全部分配。

## 溯源（独立核实结论）

- 属实。骨架四段（mkdir/同目录 tmp/replace/finally）与 `_atomic_write` 全同，多出领域读回校验（`_snapshot_from_document(read_back)`），缺的恰是 fsync。
- `_write_document` 调用方仅两处：`create()`（首建 revision=1 文档）与 `save()`（文档由已完成字段级校验的 normalized assignments + revision+1 + 排序 confirmations 组装）。领域读回校验对这两类恒通过，属同数据重复校验，收敛后去掉无行为变化。
- 排版影响零：assignments.json 无任何 SHA/指纹消费方；快照经 `_validate_assignments` 恒按 `ACTION_CATALOG` 序归一，GUI `_configuration_view` 与前端均按解析语义消费（`json.loads` + 按 action id 取值），无字节锁 → `sort_keys=True` 布局变化零测试迁移（与 #1030 waypoints.json 前端吃键序的情形不同，本案无此约束）。
- `atomic_io.py` 纯标准库、无 `embodied_agent` 内部 import，新增 import 无循环依赖。

## 变更

- `src/embodied_agent/motion/configuration.py::_write_document`：物理落盘收敛为 `atomic_io.write_json_verified(self._path, document, error_message=...)`；`write_json_verified` 在 replace **之后**读回等值比对，「写坏当场知道」且连替换落错也能兜住，比现状的 replace 前领域校验更完整。移除 `uuid4` import（不再使用），`json` 保留（`_read_document` 仍用）。保留 `RLock`、私有方法签名与仓库持久化知识边界，不加自愈、不加兜底；atomic_io 保持唯一物理写实现地。
- `src/embodied_agent/motion/AGENTS.md`：文件地图补「落盘一律走 `atomic_io.write_json_verified`（issue #1032，断电位不留半截文件）」契约。
- `tests/embodied_agent/agent/test_motion_configuration.py`：新增 `TestAtomicPersist` 四用例（先证伪后修复）——
  - `test_create_writes_sorted_keys_with_trailing_newline` / `test_save_writes_sorted_keys_with_trailing_newline`：锁定原子写排版（sort_keys + 尾换行），旧自建写（保插入序、无 fsync）下**先红**，证伪成立；
  - `test_save_roundtrip_matches_committed_document`：写后回读等值，损坏当场知道的完整性契约；
  - `test_create_and_save_leave_no_temporary_files`：无残留临时文件契约。

## 测试结果

- 证伪：新增 sort_keys 两用例在修复前（旧 `_write_document`）红，修复后全绿。
- `tests/embodied_agent/agent/test_motion_configuration.py`：16 passed。
- 受影响链路 `test_runtime_config.py` + `test_motion_configuration_routes.py` + `test_route_contract.py` + `tests/embodied_agent/cli/`：30 passed。
- CI 等效门禁（对照 `.github/workflows/ci.yml` python job，本地全绿）：`ruff format --check`、`ruff check` 通过；`pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：**1735 passed, 21 skipped**（144s）。

## 遗留

- 附带观察（非本票范围）：`vision/service.py::_publish_preview` 存在同类临时文件 + replace 的图片发布（`shutil.copyfile`，非 JSON/文本写，atomic_io 无对应原语），`runtime_config.py::_prepare_initial_root` 为整目录原子替换（`shutil.rmtree` 清理），语义不同不入本票；如需收编可另开 issue。
