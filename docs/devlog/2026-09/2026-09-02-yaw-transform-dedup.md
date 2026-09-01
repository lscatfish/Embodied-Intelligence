# 2026-09-02 2D yaw 刚体变换收敛 coords.py 单一实现（#1090）

## 问题核实

issue #1090 复查结论为真问题：`coords.py`（#869 抽出）定位「工作台局部系 ↔ 基坐标系
纯 yaw 平面刚体变换唯一实现」，但 world/entities 内另有三处手写同式公式（旋转方向
逐一核对一致，无现行 bug，属规则违反 + 坐标系约定变更时的漂移风险）。独立核实结论：

- `Tray.slot_center` ≡ `coords.table_to_base(self.x, self.y, self.yaw, tx, ty)`（父位姿 =
  托盘位姿、子系点 = 槽心，逐字节同式）；
- `Tray.slot_at` 的 tx/ty ≡ `coords.base_to_table(...)`；
- 票面 `_rest_z_for_xy` 的公式实际在 `_points_on_plate`（`_rest_z_for_xy` 已是薄委托），
  同为 `base_to_table` 同式 + 矩形判定；
- 额外发现两处票面未点名的同式手写：`_rest_z_for_block` 内方块四角 corners 与板四角
  plate_corners，均为 `table_to_base` 同式——一并收敛才达成「yaw 变换只此一处」；
- 不并入（语义不同，与复查结论一致）：`set_tray_pose` 的 Δyaw 相对向量旋转（向量旋转
  非帧变换，coords 无对应函数）、`randomize_layout` 极坐标采样、render/optix 参数映射、
  motion_executor 四元数 slerp。
- **复查结论④含一处错误建议**：slot_at 槽内判建议复用
  `coords.xy_within_square(c, s, tx-cx, ty-cy, half)` 是双重旋转——(tx−cx, ty−cy) 已在
  托盘局部系，再乘 (c,s) 会错；且 `_points_on_plate` 为矩形判定（half_x ≠ half_y），
  `xy_within_square`（单一 half）不适用。本 PR 收敛方式 = 判定式保持、坐标变换委托。

## 改动

- `src/simulator/world/entities.py`：`slot_center`/`slot_at` 委托 coords（table_to_base /
  base_to_table），删除不再使用的 `import math`；
- `src/simulator/world/world.py`：`_points_on_plate` 与 `_rest_z_for_block` 的
  corners/plate_corners 委托 coords；
- `src/simulator/world/coords.py` + `src/simulator/AGENTS.md`：docstring 同步消费面
  （Tray 槽位几何与板面判定亦委托本模块）。

行为逐位不变：收敛前先跑 20000 组随机采样逐位对比（旧内联公式 vs 新生产实现，
`==` 严格相等），slot_center / slot_at / points_on_plate / corners / plate_corners 全部
一致；纯重构、不新增行为，未新增测试（`test_world_coords.py` 已锁 coords L0 层，
按分层模型同一数学不重复锁层）。

## 测试结果

- `uv run ruff check src/simulator/ tests/simulator/`：通过；
- `uv run ruff format --check src/simulator/ tests/simulator/`：100 文件已格式化；
- `uv run pytest tests/simulator/ -n 4`：**526 passed, 0 failed**（213.75s，含 GPU 用例，
  无偶发失败）。CI 临时关闭，以上为本地跑通的 sim job 等效门禁。

## 遗留

无。`set_tray_pose` 的 Δyaw 向量旋转如未来出现第二处消费，可再评估在 coords 增设
向量旋转纯函数（本票不动）。
