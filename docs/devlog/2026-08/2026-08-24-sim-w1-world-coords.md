# 2026-08-24 sim W1：world 坐标变换抽出 coords.py 纯函数模块 + 段落导航（#869）

## 背景

SimWorld 是聚合根（对象身份硬约束），1266 行里混着纯坐标变换（零状态）、引擎镜像投影、
语义操作三类。本票把「局部系 ↔ 基系」纯 yaw 平面刚体变换提升为独立纯函数模块
`simulator/world/coords.py`，对齐 11 号插拔规范与 #680 锚点（能力原子化 + 单一实现），
同时为 AI 导航补世界分区段落索引。**行为逐位不变，导入面零改动**（母 issue：#867）。

## 新增/变更的功能点

### 新模块 `src/simulator/world/coords.py`（纯函数、无 I/O、无 asyncio）

6 个公开纯函数，坐标约定同 `docs/design/coordinate-system.md`（yaw 逆时针为正）：

- `table_to_base(wx, wy, wyaw, x, y)` / `base_to_table(wx, wy, wyaw, bx, by)` —
  局部系 ↔ 基系点变换（原 SimWorld 方法体原样迁出，多出工作台位姿 3 参）
- `table_yaw_to_base(wyaw, yaw)` / `base_yaw_to_table(wyaw, yaw)` — 朝向纯加减法
- `table_upright_quaternion(wyaw)` — 工作台系直立四元数 = Rz(wyaw)（原
  `_table_upright_quaternion`）
- `xy_within_square(c, s, dx, dy, half)` — 吸附几何包含判定（原 `_xy_within_square`）

`clamp_point_to_fence` 本体留在 `world/world.py`（已公开纯函数，web/app 与 tests 深导入），
coords.py 不复制。

### `world/world.py` 侧（方法名/签名/行为不变，只改方法体）

- `table_to_base`/`base_to_table`/`table_yaw_to_base`/`base_yaw_to_table`/
  `_table_upright_quaternion` 五个方法体改为委托 `coords.*`（`(self, x, y)` 形式保留，
  对外调用面零改动，测试 15+ 处 `world.table_to_base(...)` 照旧）
- `_evaluate_suction` 内 `_xy_within_square(...)` 改 `coords.xy_within_square(...)`；
  模块级私有 `_xy_within_square` 定义删除（仅本文件内部使用，无外部导入）
- 顶部 `from simulator.world import coords`（纯模块间依赖，无环）
- 分区注释加区号 + 顶部「分区一览」表（7 区：引擎场景/重物化/坐标换算/运动抓放/
  姿态干预/布局/快照，含起始行，随代码移动同步更新）

## 测试结果

- 新增 `tests/simulator/test_world_coords.py`（L0 层直锁 `simulator.world.coords`
  纯函数，**数值权威**）：正变换/逆变换回代（x/y 与 yaw 各一组）、直立四元数
  = Rz(wyaw)（经 `quaternion_to_rotation_matrix` 独立 oracle 对拍闭式 Rz 矩阵）、
  xy_within_square 边界（含吸附判定式语义：half = 半边长 − 投影圆半径，尺寸走
  实体/弹簧常量）。
- 方法层回代（L1）：存量 `test_world_model.py` 的 `test_coordinate_transform_roundtrip`
  / `test_yaw_transform_roundtrip` **保留**（容差 1e-12 原值不降）——它们是 SimWorld
  方法对 coords.py **委托接线**的守卫（若委托参数序/工作台位姿传入错位，L0 纯函数
  拿不到 self.workbench 无法捕获），按 tests/AGENTS.md「接线锁」豁免并已加注释标明；
  同一回代数学的数值权威只锁在 coords L0 层。
- 全量 `uv run pytest tests/simulator/ -v` 通过（含 test_world_ops / test_world_model /
  test_yaw_animator / test_motion_executor / test_e2e_assembly 的变换断言，
  1e-9 级 approx 守护；WebGL 语义测试无浏览器 skip 属正常）。
- `uv run ruff check src/ tests/` 与 `uv run ruff format src/ tests/` 通过。

## 遗留问题与下一步

- 无行为遗留。后续 W 系列（母 issue #867）可继续把引擎镜像投影、语义操作拆段，
  本票只动纯坐标变换段，不扩大范围。
