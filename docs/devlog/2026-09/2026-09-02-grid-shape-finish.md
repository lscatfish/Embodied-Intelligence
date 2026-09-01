# 2026-09-02 低点数网格形状 homography start 即拒绝（issue #1042）

## 问题核实结论

- **属实**。`#590` 重写为全局相机模型会话后，求解器（结构化 DLT，12 未知量跨档共享）每档需 ≥6 点（`camera/model.py::calibrate` 硬闸 + docstring），而形状注册表原样保留：
  - `cross5`：中心 + 四边中点 = **每档 5 点**（`offsets` 几何推导，`r==0 or c==0`）；
  - 参数化 `grid2x2`：2×2 = **每档 4 点**（前端「自定义 2×2」拼名可达）。
- `_start` 只查形状名合法性不查点数 → 会话可建、三档可全部扫完（`__post_init__` 按 `shape.total_points` 建 records，上限即封死），finish 时 `_collect_tiers` 第一档即抛「确认点不足（5/6）」，且无追加点语义、会话不可挽救，只能 cancel 换形状重开整场。
- 两处注释反向背书错误语义：`grid_shapes.py` 「grid2x2 下限与 finish 每档 ≥6 点约束兼容」（4 < 6，写入即自相矛盾）与 Cross5 docstring「finish 最低 4 点」（#590 前单档单应时代语义）。
- **最小点数口径推导**：每档 ≥6 是「全局相机模型求解流程的属性」而非「形状的属性」——从形状几何定义推导点数（5/4），与求解数学下限 6 矛盾时不能放宽求解器（欠定/不可辨识），唯一解 = 该形状不适用此流程 → start 拒绝；每档恰 6 点（grid2x3/grid3x2）是最小合法形状。`plane/session.py` 共用注册表只扫点不解算，cross5/grid2x2 在 plane 流程仍合法，故不删形状、不把下限写进注册表。

## 改动内容

- `camera/model.py`：新增公开常量 `MIN_POINTS_PER_TIER = 6`（求解下限唯一声明地），`calibrate` 入口校验同源引用，加入 `__all__`。
- `calibration/homography/sweep.py`：删私有 `_MIN_POINTS_PER_TIER = 6`（消灭两份字面量）；`_start` 形状解析成功后追加流程级校验（`shape.total_points < MIN_POINTS_PER_TIER` → 400，带换形状引导文案，发生在 anchor 记录/建会话之前）；`_collect_tiers` 既有闸保留（防检测失败/人工剔除导致确认点不足，语义与形状下限不同）。
- `calibration/homography/grid_shapes.py`：修正 `PARAMETRIC_MIN` 注释与 Cross5 docstring 的两处错误语义表述。
- `calibration/homography/scanner.py`：角点验证退化分支注释的举例更新（cross5 已退出本流程，分支保留服务 GridShape 开放扩展）。
- 文档同步：`calibration/AGENTS.md`（sweep/grid_shapes 条目）、`camera/AGENTS.md`（model 条目）、`gui/AGENTS.md`（start 请求体行为）。

## 测试

- 先证伪后修复：新增 cross5/grid2x2 start 拒绝用例在修复前跑红（HTTP 200 放行实锤），修复后转绿。
- 新增/迁移用例：
  - `test_cross5_start_rejected` / `test_grid2x2_start_rejected`（路由层 400 + 文案 + 未建会话）；
  - `test_grid2x3_full_flow_finishes`（每档恰 6 点 = 下限边界，start → 18 点扫完 → finish 求解发布成功，锁定边界不误伤 6 点形状）；
  - `test_ring8_cursor_and_bounds`（原 cross5 游标泛化用例迁移至 ring8，per-tier 越界/重扫/续扫语义不变）；
  - `test_start_validations` 补服务层 cross5/grid2x2 拒绝断言；
  - 删除 `test_sweep_corner_fit_covers_cross5_edge_midpoints`（锁 cross5 扫点行为，随 cross5 退出 homography 流程退役；测试与模块同生共死）。
- 门禁（CI 临时关闭，本地等效 `.github/workflows/ci.yml` python job）：
  - `uv run ruff format --check ...`：376 files already formatted ✓
  - `uv run ruff check ...`：All checks passed ✓
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：**1732 passed, 21 skipped**（148s）✓

## 遗留问题

- 前端下拉仍展示 cross5（`shapes_info()` 全量返回属设计：防线必须且只在后端 start）——如需隐藏不可选形状属体验优化，另行决策（票面改进方向 4）。
- `_fit_steps_to_frame` 的无对角点退化分支当前无合法形状可触发（所有 ≥6 点注册形状均有对角角点），无测试覆盖，保留理由：GridShape 开放扩展点的通用几何适配（新增 ≥6 点无对角点形状时适用）。

## 评审修正（PR #1260 双轴评审 P1/P2）

PR 评审数值验证后修正「数学下限/欠定」口径：**4/5 点/档的结构化 DLT 并非欠定**（12 未知量跨档共享，秩 11/零空间 1，唯一解 up to scale；无噪数据重投影残差 ~1e-10 px），真实数学下限是 4 点/档（一般位置）；**6 点是工程鲁棒性阈值**（噪声均化 + 畸变可辨识 + 每档一致性检验冗余所需的保守点数，grid2x2 含噪泛化劣化明显），而非求解器的硬数学下限。行为与阈值不变。

- 措辞修正（仅注释/docstring/文案，零行为改动）：
  - `camera/model.py`：`MIN_POINTS_PER_TIER` 声明注释与 `calibrate` docstring 由「求解下限」改为「工程鲁棒性阈值」（点明 4 点/档即唯一可解、4/5 点对噪声敏感）。
  - `calibration/homography/sweep.py`：start 闸注释与 400 引导文案同步改口径（「扫完也无法求解」→「难以保证可靠的求解质量」），引导示例补 2×3 / 3×2 最小合法形状（P2-1）；`_collect_tiers` 闸注释同理。
  - `calibration/homography/grid_shapes.py`：`PARAMETRIC_MIN` 注释与 Cross5 docstring 同步。
  - `camera/AGENTS.md` 文件地图同步；相关测试注释/docstring 同步口径。
- 新增 plane 流程回归（P2-2）：`test_plane_session.py` 补 `cross5` 建平面会话 + 网格扫 5 点全部放行并 `grid_done` 的断言，锁定「plane 流程低点数形状仍合法、不受 homography start 闸影响」。
- 未采纳 P2-3（scanner 退化分支删除）——保持现状，devlog 已记录保留理由。
- 验证：`uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4` 全绿；`ruff format --check` / `ruff check` 通过。
