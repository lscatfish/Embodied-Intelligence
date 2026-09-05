# 静态托盘构型档案（src/embodied_agent/agent/tray_profile/）

**定位**：静态托盘六槽构型档案的唯一实现（#1339 W1 / issue #1376）。托盘模型分两层：
本子包的**静态档案**（托盘型号固定的六槽颜色身份、局部坐标、方向与构型指纹）与
每局**动态基线**（板跟随/局中重摆基线，归后续批次，不在此实现）。本子包不持有
运行时状态、不做板跟随、不做黑框检测、不做任务二动作链。

## 文件地图

- `models.py` — 数据契约与几何数学（无 I/O 纯函数域）：
  - `TraySlotLocal`（单槽局部坐标：slot_id/x_m/y_m/direction_deg，方向为 mod 90
    规范角 [-45°, 45°) 或 None=未建档）、`TrayConstellationProfile`（profile_id/
    revision ≥1 / model_id / 恰六槽 / created_at UTC ISO / evidence_ids /
    geometry_digest，不可变快照）；
  - `TRAY_PROFILE_SLOT_IDS` — 六色槽键（"T_RED"…"T_PURPLE"），键公式单点 =
    `robot_protocol.workspace_keys.constellation_key`；色集合与
    `observation.models.TRAY_SLOT_COLORS` 一致（测试锁定）；
  - `compute_geometry_digest` — 5mm 量化几何指纹（SHA-256 前 12 位）：完整性
    自校验专用，**禁止**用它做跨次建档相等断言（检测噪声 mm 级，精确相等无意义）；
  - `localize_world_slots` — 世界六槽 → 局部构型系（纯函数）：质心平移 + PCA
    长轴为 x 正向（population 协方差），长轴方向符号以「T_RED 局部 y ≥ 0」消歧
    （|y|<1e-9 时槽键序首个 y 非零槽），方向角随旋转角变换后
    `wrap_yaw_deviation_deg` 折叠到 [-45°, 45°)；
  - `pca_minor_axis_std` — 次轴标准差（人口口径），非共线校验共享实现。
- `store.py` — 档案持久化（`runtime_config/tray_profile/`）：
  - `TrayProfileStore`：`load()` 目录缺失/空 → None（NOT_READY 唯一来源，不抛错），
    逐个校验 rev-*.json（含 digest 重算，手改档案读取即暴露）；`save(profile)` 只
    接受 revision > 磁盘最新的档案（旧档案不可覆盖）、写前校验档案自洽
    （digest 与槽几何一致），原子写 `rev-{n:04d}.json`；`latest_revision()` 0=无档案；
  - `profile_to_json` / `profile_from_json`：schema_version=1；字段校验
    （revision ≥1 整数、恰六槽、slot_id 集合恰为六色、坐标有限）与 digest 重算比对；
  - `TRAY_PROFILE_CONFIG_ITEM`：runtime_config 配置项（key `tray_profile`，
    kind=dir，**create_default=None**——缺失合法，未建档 = NOT_READY，不补默认）。
- `builder.py` — `TrayProfileBuilder` 受控建档服务：空托盘完整六槽观测 →
  校验（恰六槽/六色键/无重复/坐标有限）→ PCA 非共线校验（次轴标准差
  < `TRAY_PROFILE_MIN_SPREAD_M`=0.005m 抛 ValueError）→ 局部化 → digest →
  revision=store 最新+1 → save → 返回档案。
- `build_session.py` — `TrayProfileBuildService` GUI 受控建档会话服务
  （issue #1401，sub #1383）：start/capture/commit/cancel 四操作 + 状态视图；
  capture 经 `VisionService.detect_trays_with_evidence` 逐色采帧累计（跨采帧
  集齐），commit 六槽齐 → builder 保存新 revision；**只允许调试阶段**（任务
  运行中一切操作 409 task_busy，判据 = 组合根 is_task_busy 回调，与
  verticality/tool 同款）、不接受部分槽（incomplete_slots）、失败不改旧档案。
- `__init__.py` — 公共符号导出（消费方按模块路径 import，不做大面积 re-export）。

## 数据契约要点

- 局部系：原点 = 六槽质心；x 正向 = 构型长轴（2D PCA 主方向）；y = 长轴逆时针
  90°；角度逆时针为正（docs/design/coordinate-system.md）。
- 六槽身份 = `TRAY_PROFILE_SLOT_IDS`（固定六键，slot_id 是唯一身份键，不按
  位置/序号推断颜色）。
- 指纹输入只有槽几何（x/y），方向角不参与。

## 修订纪律（强制）

- **revision 单调**：新档案 revision 必须严格大于磁盘最新值；`save` 拒绝覆盖
  旧 revision（ValueError）。
- **旧档案不可变**：save 只新增 `rev-{n:04d}.json`，绝不修改/删除旧档案
  （存档日志式，防误回滚）。
- **运行时禁学**：`build_from_observations` 只被「空托盘完整六槽观测」的受控
  校准流程调用；运行时（托盘被移动/部分遮挡）**禁止**调用本服务学习或覆盖
  档案。静态档案修改只能产生新 revision，每局动态基线归后续批次。
