# 2026-09-02 issue #1091：set_block_pose 拖拽翻倒方块静默扶正修复

## 问题核实（真问题，中严重度）

`set_block_pose`（`src/simulator/world/world.py`）是裁判拖拽（`web/routes/scene.py`
`POST /api/blocks/{color}/move`）的唯一写入路径，但它恒经 `_sync_block_to_engine`
以直立四元数 `rpy_to_quaternion(0,0,yaw)` 镜像引擎——翻倒方块（引擎 roll/pitch 非零）
被拖拽即被静默扶正，且彩色贴纸面朝向由引擎四元数投影出的半任意 rz 决定。与仓库自测
锁定的「翻倒保持」语义直接矛盾：`set_tray_pose`（#549，姿态四元数保引擎值、禁止扶正）、
`apply_layout`（#507，翻倒走 pose3d 直写、不得 sync_entities_to_engine 缓存重镜像）、
`test_rotate_yaw_tray_tipped_block_stays_tipped` 均确立该语义。`set_block_pose` 是最老
（#444 票 03）的位姿写入路径，先于翻倒成为一等状态，属路径间遗漏而非有意分歧。
无活跃测试锁定「拖拽即扶正」，修复不破坏既有测试。

## 改动

- `world.py`：新增常量 `TIP_ROLL_PITCH_EPS = 1e-3`（翻倒判定容差）；`set_block_pose`
  先读引擎位姿：直立块（roll/pitch ≈ 0）走既有 `_sync_block_to_engine` 直立镜像（语义
  不变，yaw 生效）；翻倒块保持引擎四元数、只平移 XY（yaw 参数不生效，投影 rz 无独立
  意义；扶正是 `right_block`/`right_all_blocks` 显式职责），底高仍按 footprint 与板矩形
  相交判定重算（`_rest_z_for_block`，落面贴台面 0 / 板面 thickness）。
- 前端/web 路由无需改动（提交体仍传 x/y + 投影 rz，翻倒姿态由引擎权威读取）。

## 测试

- 新增 `tests/simulator/test_world_ops.py`：
  - `test_set_block_pose_tipped_block_stays_tipped`：拖拽翻倒方块位置可平移、姿态不被
    静默扶正、四元数与翻倒前一致、底高贴台面；
  - `test_set_block_pose_tipped_block_rest_z_recomputed_on_plate`：从台面拖上板面，
    底高重算为 thickness、姿态保持翻倒。
- 先红后绿：修复前两用例分别因「被扶正（up_z≈1）」与「位置漂移」失败，修复后通过。

## 门禁结果

- `uv run ruff format --check src/simulator/ tests/simulator/`：通过
- `uv run ruff check src/simulator/ tests/simulator/`：通过
- `uv run pytest tests/simulator/ -n 4`：**531 passed**（144.46s），无 GPU 偶发失败

## 遗留

- 无。`right_block`/`right_all_blocks` 显式扶正语义保持不动。
