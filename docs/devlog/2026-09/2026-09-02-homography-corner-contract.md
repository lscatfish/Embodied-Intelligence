# 2026-09-02 homography 角点验证退化分支删除、固化为「无对角点即拒绝」契约（issue #1295）

## 问题核实结论

- **属实**。`scanner.py::_fit_steps_to_frame`（约 286-290 行）存在「无对角点形状」退化分支：取不到对角点时退到单轴极值点并集（边中点）做角点验证。
- 该分支唯一的历史消费者 cross5 已随 #1042 修复（PR #1260 把每档点数下限前移到 `sweep.start`，cross5/grid2x2 进不了 homography 流程）退出本流程。当前及可预见的形状体系（矩形网格族）必有对角点——退化分支当前**无实际消费者**，仅以「服务 GridShape 开放扩展」名义保留，且无测试锁定（全仓 grep 确认）。
- **关键风险**：若只删 `if not corners` 分支，未来有人注册「≥6 点且无对角点」的新形状时，corners 为空列表 → 验证循环零次执行直接 return，标定块出画无人察觉——兜底网漏洞。所以删除必须同时把「homography 形状必须有对角点」固化为显式契约，并照 #1042 先例把闸前移到 start 0 成本报错。

## 结论：选方案 2（删除），删除姿势 = 「显式报错」而非「静默拿掉」

不选「保留 + 补测试」的理由：为未来假设形状保留死代码 + 维护锁定测试违反「少兼容」纪律；显式契约下未来扩展者得到的是清晰的报错与单一扩展点（`has_diagonal_corners`），比一段无覆盖的静默兜底更健康。

## 改动内容

- `calibration/homography/grid_shapes.py`：`GridShape` 新增公开方法 `diagonal_corners() -> list[tuple[float,float]]`（角点坐标推导唯一声明地）与公开谓词 `has_diagonal_corners() -> bool`（`bool(self.diagonal_corners())`，start 闸消费）——对角点契约的唯一声明点，sweep 闸与 scanner 共用；模块 docstring 补对角点契约一句（homography 要求、plane 不要求）。
- `calibration/homography/sweep.py`：`_start` 在点数闸（#1042）之后新增对角点闸（`not shape.has_diagonal_corners()` → 400，文案含「对角点」「请改选矩形网格形状（如九点、十六点）」「请先扩展角点选取契约」）。与点数闸同语义：「本求解流程的属性」而非「形状的属性」，不写进注册表；正常顺序下 cross5 先被点数闸拦，本闸只为未来「≥6 点无对角点」形状服务。
- `calibration/homography/scanner.py`：`_fit_steps_to_frame` 删退化分支（退边中点）与内联角点推导（改消费 `session.shape.diagonal_corners()`），`if not corners` 原位换不可达防御（显式报错，注明公开接口不可达、start 已拦）；docstring 补「形状须有对角点（start 闸拦截，issue #1295）」。
- 文档同步（强制纪律）：`calibration/AGENTS.md`（scanner 条目补角点验证契约、sweep 条目补对角点闸、grid_shapes 条目补 `diagonal_corners`/`has_diagonal_corners`）、`grid_shapes.py` 模块 docstring。

## 测试

- 先证伪后修复：新增用例在实现前跑红（`has_diagonal_corners` 未定义 / start 未拦），实现后转绿。
- 新增用例：
  - `test_grid_shapes.py`：`test_has_diagonal_corners_registered_shapes`（grid3x3/ring8/grid4x4→True、cross5→False——注册表现状自证，cross5 无对角点是 plane 合法消费者的正常语义）；`test_has_diagonal_corners_parametric_grids`（grid2x3/grid6x6→True）；`test_has_diagonal_corners_false_for_cross_family`（测试局部定义 ≥6 点无对角点十字族→False）。
  - `test_homography_sweep.py`：`test_start_rejects_shape_without_diagonal_corners`（monkeypatch 注册表注入 ≥6 点无对角点十字族，`service.start` 抛 `HomographySessionError` 且文案含「对角点」，拒绝发生在建会话之前）。
- scanner 层防御行**不写**测试（公开接口不可达，强写只能戳私有或塞不可注册形状，违反测试纪律）；无既有测试锁定退化分支（全仓 grep 确认），无测试随删；既有 `test_sweep_corner_fit_persistent_out_of_frame_raises`（grid3x3 路径）不受影响，断言不动。
- 门禁（CI 临时关闭，本地等效 `.github/workflows/ci.yml` python job）：
  - `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：378 files already formatted ✓
  - `uv run ruff check ...`：All checks passed ✓
  - `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：**1847 passed, 17 skipped**（98s）✓

## 遗留问题

- 无。改动前后业务行为对比：现有全部形状（grid3x3/ring8/grid4x4/gridNxM）标定行为完全一致（退化分支本就不可达）；cross5/grid2x2 仍被点数闸先拦；plane 网格扫点流程不消费该谓词与验证，选 cross5 仍合法可用。

## 评审修正（双轴评审）

- **硬违规（Standards，同一功能禁止重复实现）**：首版 scanner 仍内联推导角点条件（`abs(dx)==max_index_x and abs(dy)==max_index_y`），与 `has_diagonal_corners` 逐字重复，且 docstring/AGENTS.md 声称「scanner 共用本谓词、唯一声明点」与实现不符。修正：角点坐标推导收敛进 `grid_shapes.py::diagonal_corners`（唯一声明地），`has_diagonal_corners` = `bool(self.diagonal_corners())`（start 闸消费），scanner 消费 `diagonal_corners` 取逐角点 + 防御 `if not corners` 显式报错——谓词与 scanner 真正共用单一推导，文档措辞同步。
- 判断项（未采纳）：`CrossFamily` 测试形状在 test_grid_shapes.py 与 test_homography_sweep.py 各局部定义一份（spec 明确「测试局部定义」，跨 vision/calibration 两目录共享需引路径 hack，收益低，属轻度）；长行（E501 仓库显式忽略交评审把关，ruff format 规范输出）。
- 验证：修正后 `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4` 全绿（1847 passed, 17 skipped）；ruff format --check / ruff check 通过。
