# 2026-09-02 issue #1041：homography sweep 带 index 重扫不再改写会话游标

## 背景

`homography/scanner.py::SweepPointScanner.scan` 在 L82 无条件写 `session.tier_index = tier_index`。
缺省路径（`index is None`）该句恒为 no-op（idx 本身由游标算出，divmod 回来的 tier_index 必等于
当前档），只在 index 路径（显式重扫）生效——而 index 路径恰恰是 docstring 承诺「重扫不动游标」
的路径。sweep 期跨档重扫会把档位游标带到目标档：跨档前跳后缺省扫点从错误档继续、前档残留
pending，流程提前 done，finish 被「确认点不足」闸拦截恒败；跨档后跳则已扫点被重复执行（机械臂
重复运动、collected 计数回退）。

「不动游标」契约出处共四处：`scanner.py` docstring（L49-51）、`sweep.py` SweepStep docstring、
`gui/api/homography.py` REST 端点 docstring、领域文档 `docs/design/08-gui.md:487`。

## 核实结论

真问题。唯一改动点是 scanner.py L82 无条件写点；该写点的唯一合法消费是固定倍率分支
`session.tier_step_xy(...)`（内部读 `self.tier_index`），实测步长分支 `_resolve_tier_steps`
显式收档参数、不依赖该写点。`session.tier_index =` 在 calibration 全包仅此一处（另 L127 是
缺省路径换档的正常推进）。issue 复查「修复不与任何既有测试冲突」一处有误：`test_grid_shapes.py`
的 `test_ring8_cursor_and_bounds` 断言了旧行为（重扫后缺省游标从重扫档续扫、8 点即 review），
本次一并修正为契约语义。

## 变更

- `homography/scanner.py`：删 L82 无条件写点；固定倍率分支改为显式传档直接调
  `reachability.tier_step_m(base_mm, base.z, anchor_z, raises_m, tier_index, scale)`——
  该函数本就是 `tier_step_xy` 委托的唯一实现且档位已是显式参数，「重扫按目标档取步长」
  语义保住、不再借道游标（不扩 `tier_step_xy` 接口）。档位推进保留在缺省路径换档时机。
- 新增回归测试 `test_homography_sweep.py`：
  - `test_sweep_index_rescan_keeps_cursor[scale_config0/1]`：跨档前跳/后跳重扫后
    `session.tier_index`/`point_index` 不变（档首实测与固定倍率两条步长裁决路径一并锁定）；
  - `test_sweep_cross_tier_rescan_then_full_finish`：跨档重扫后缺省扫点全档扫完进 review
    且 finish 发布成功（失败链回归）。
- `test_grid_shapes.py::test_ring8_cursor_and_bounds`：修正旧行为断言（重扫后 24 点全扫完
  才进 review，游标不被重扫带跑）。

## 测试

- 新测试先红后绿：修复前 `session.tier_index` 跨档重扫后变 2（断言失败），修复后全过。
- `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/
  tests/robot_protocol/ tests/conftest.py` → 全过；`ruff check` 同口径 → 全过。
- CI 等效全量（python job 三件套）：`uv run pytest tests/embodied_agent/ tests/robot_protocol/
  -n 4` → **1789 passed, 17 skipped**。
- 局部：`test_homography_sweep.py + test_sweep_reachability.py` → 62 passed；
  calibration/camera/homography 相关 → 413 passed；`test_grid_shapes.py` → 21 passed。
- 说明：全量首跑曾有 `vm/test_vm_client.py::test_capture_returns_new_image` 失败，单跑两连过、
  干净基座单跑也过——#1177 已登记的假失败模式（8 worker 并行 + 冷字节码编译，CAPTURE 冷成本
  击穿 VM deadline），与本改动无关。

## 遗留

- 对照面 `plane/collector.py` grid_sweep 同类疑点在 #1050（方向相反：重扫仍推进游标），本票不展开。
