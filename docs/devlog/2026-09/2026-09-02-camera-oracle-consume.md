# issue1137：测试手工 oracle 复刻生产单应公式，生产预留原语 world_to_pixel 零消费

## 背景

全仓静态扫描（与 #1114 同主题同类）提出：`tests/embodied_agent/camera/test_camera_model.py`
的 `_manual_zero_distortion_reprojection` 自称「独立 oracle」，实际逐字复刻生产
`calibrate` 质量指标的单应投影公式——违反 tests/AGENTS.md 分层纪律 4（复刻生产公式
等于让测试给自己的副本背书）；同时生产侧 #626 spec 明确预留的公共重投影原语
`GlobalCameraModel.world_to_pixel`（model.py，docstring「标定残差与测试 oracle 共用」）
全仓库零消费，成死代码。owner 复查结论：真问题（测试设计/纪律类，量级中低）。

## 独立核实

- `world_to_pixel`（model.py:227-238）grep src/tests/tools 仅定义一处、零调用，确认零消费。
- 手工 oracle（test_camera_model.py 旧 246-264）与生产质量指标（model.py:483-491）
  **逐字同构**：`t = 档法兰Z − 基准Z（米）`、`hom = [h1, h2, h3_ref + t·w]`、
  `proj = (hom @ ptsᵀ)ᵀ; proj[:, :2]/proj[:, 2:3]`、`mean(L2(proj − raw))`——两边算的是
  同一个量，公式语义错时两边同错照绿，对该测试要背书的公式无独立验证力。
- 零畸变下 `cv2.undistortPoints(..., 零, ...)` 恒等，rectified == raw，故 cross-check
  数值口径成立；公式独立背书实由 testkit `project`（cv2.projectPoints + DIST_TRUE
  真值路径，`test_clean_calibration_recovers_geometry_exactly`）承担，无需新增。

## 修复内容

`tests/embodied_agent/camera/test_camera_model.py`（生产代码零改动）：

- `_manual_zero_distortion_reprojection` → `_reprojection_via_world_to_pixel`：
  逐点调用生产共用原语 `world_to_pixel`（拍照位姿取基准 XY、平面取锚定面接触高度
  `ANCHOR_TOUCH` → Δx=Δy=0、t = 档法兰Z − 基准Z，与生产质量指标聚合口径逐位一致），
  删除手抄公式第三副本；docstring 修正为「交叉验证而非独立 oracle」，并标注
  `world_to_pixel` 即 #590 预留的测试 oracle 消费方（防 calibrate 内部向量化重投影
  与公开原语双实现分叉）。
- 调用侧变量名 `manual` → `cross_check`，用例 docstring 同步改为「经生产原语
  world_to_pixel 的重投影值」。
- 生产侧保持现状：#593 决策 5 内部求值顺序系性能形态不强行合并；`world_to_pixel`
  单点非向量化，生产热路径不改走它。

## 测试结果

CI 临时关闭，本地跑通 CI 等效门禁（对照 .github/workflows/ci.yml python job）：

- `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：377 files already formatted
- `uv run ruff check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：All checks passed!
- `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1801 passed, 17 skipped, 4 warnings（skip 为环境在线性例外，正常）

单测 `tests/embodied_agent/camera/test_camera_model.py`：11 passed（含目标用例
`test_solve_distortion_false_zeroes_distortion_and_keeps_metrics`，cross_check 与原
手工值 rel=1e-6 一致，确定性保持）。

## 遗留

无。`world_to_pixel` 首消费方落位，docstring「标定残差与测试 oracle 共用」由愿望变为事实。
