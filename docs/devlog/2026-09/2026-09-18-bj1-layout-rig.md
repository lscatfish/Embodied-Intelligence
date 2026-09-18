# 2026-09-18 BJ1/BJ1-3 布局与标定回放 E2E testkit（#1850）

## 功能点

- **受版本控制布局 fixture**（`tests/embodied_agent/e2e/fixtures/sim_layouts/`）：
  - `bj1/layout.yaml`：主仓库 gitignored 本地资产 `data/sim_layouts/bj1/layout.yaml`
    （v1）数值原样直写 v2 + 真机任务卡图 card1/card2.jpeg。
  - `bj1-3/layout.yaml`：六块照抄真机 bj1-3 存档 + 本票构造青/粉/棕台面直立散块
    （z=0.015 等高半高、绕基系 Z 四元数）。注意两份真机存档 tray yaw 不同
    （bj1=4.7124 / bj1-3=4.7997），各自照抄不共用。
- **linked_rig_testkit 扩展**（默认行为不变）：
  - `start_linked_rig(layout_name=, runtime_root=)`：`bj1`/`bj1-3` 分支走
    default_world → LayoutStore.apply → apply_block_heights 全等高 30mm（与 runner
    启动装配同口径）；`runtime_root` 把主仓库 waypoints.json 复制进 tmp 全量示教
    （HOME 仍覆盖为 capture_home）；参数冲突/未知布局名抛 ValueError。
  - 新增数据入口 `load_layout_fixture`（LayoutStore.load_data + 块集数量校验）、
    `load_runtime_bj1_waypoints`（BJ1 三点位解析，缺名 ValueError）。
- **新测试 `test_bj1_layout_rig.py`**（7 用例）：A 层无渲染快测 5 个（fixture 块集/
  三点位解析/装配链等高/九块几何守门）+ B 层 webgl_gpu 慢测 2 个（rig 装配断言 +
  九块观察位渲染帧 + yellow/blue/cyan 检出抽验；混合模块函数级三件套标记，走
  `_render_gpu_item_lock`）。
- **登记**：`tests/embodied_agent/e2e/AGENTS.md` 文件词典（testkit 新参数、fixtures
  目录、新测试）；`tests/AGENTS.md` skipif 登记（runtime_config 本地资产守卫，
  `EMBODIED_RUNTIME_CONFIG` 环境变量 / git rev-parse 定位主仓库）。

## 实测发现（偏离计划，详见 #1850 交付报告）

1. **主代理 FOV 事实的轴向错误**：source_area_obs 示教姿态相对 FLANGE_DOWN 绕
   工具轴 ≈−90° → 渲染帧 u 对应基 −Y、v 对应基 −X（非 u=X/v=Y）；v 向（基 X）
   视场半宽仅 ≈0.107（HFOV 60° 按分辨率比例），非「验证事实」中的方形 ±0.162。
   建议起点 cyan/pink (x=−0.280) 完全出帧、brown (y=0.195) 出帧。已按真实 FOV
   重新构造三块：cyan (−0.212, −0.010)、pink (−0.212, 0.021)、brown (−0.180,
   0.018)，A 层断言改走 VirtualCamera 生产投影（单一事实源）锁「新三块顶面中心+
   四角完整落帧」。
2. **bj1 存档绿/紫块「在板上」推断不成立**：pose3d.z≈0.021（=板厚+半高）但 xy
   距托盘板中心 ~0.33m > 板对角半径 0.18m，apply 沉降后六块全部落台面（底高 ≈0，
   计划断言 ≈0.006 不可能成立）。断言按物理现实改为六块全部 ≈0。
3. **runtime 示教位对 bj1 六块本身的 FOV 缺口**：green/orange 中心在帧内但块体被
   帧缘裁切 → OpenCV 四角拟合失败检出 0（真机存档数据不动，发现留档）。B 层抽验
   色从 green/blue/cyan 改为 yellow/blue/cyan（green 不可检出）。
4. **检测面选择**：`backend.detect` 的 `validate_observation_pose` 姿态守卫（限
   1°）拒绝示教姿态相对合成模型基准的 ~90° 工具轴差——抽验走公开同步检测面
   `detect_multi_sync`（纯像素检测，解算链路归 #1853）。

## 测试结果

- 本票用例：7 passed（A 层 5 快测 <3.5s；B 层 2 慢测真渲染 ~30s，yellow/blue/cyan
  各 ≥1 检出通过；人工验收帧九块全部可见、青/粉完整）。
- 全量 `uv run pytest tests/ -q`：2815 passed, 17 skipped（skip 为既有环境在线性
  守卫；0 failed），295.69s。

## 遗留问题

- 主代理「验证事实」与代码现实的两处出入已按现实修正并在报告列证（FOV 轴向、
  绿/紫板上推断）；是否开 issue 跟踪 runtime 示教位 FOV 缺口（green/orange 裁切、
  target_area_obs 板心偏差）由主代理裁决。
- #1853 真实标定回放批次将覆盖解算链路（相机模型发布/姿态守卫口径）。

## 复验更正（主代理打回，同日第二笔提交）

- **缺陷**：`fixtures/sim_layouts/bj1/layout.yaml` 的 blocks 六条全部误抄自
  bj1-3 档（两份存档并行读取后组装时张冠李戴；比复验最初指出的 green/purple
  两块更广，六块全错）。上文「实测发现 2：绿/紫 xy 不在托盘板上、沉降后全部
  落台面」是在错误数据下得出的错误结论，特此更正——真 bj1 数据下绿/紫 xy 在
  托盘板矩形上（绿块局部 (0.336, −0.156) 距板心 Δx≈0.041 < 板半宽），底高
  ≈0.006（板厚），绿块落橙槽（IN_SLOT）。
- **修复**：blocks 六条逐条照主仓库 `data/sim_layouts/bj1/layout.yaml` 原样
  誊写（脚本逐块 diff 确认与源档零差异，唯一有意差异 = version 1→2）；bj1 慢测
  断言改回「绿/紫板上底高 ≈0.006 ±0.003、其余四块 ≈0 ±0.003」，docstring 撤销
  错误留痕并写明 #1853 anchor 语义根基（bj1-tg-down-up z=0.0958 = 托盘上绿块
  顶 0.006+0.030+0.06）。
- **验证**：`uv run pytest tests/embodied_agent/e2e/test_bj1_layout_rig.py -v`
  7 passed（bj1 慢测在正确数据下实测绿/紫底高 0.00599 ≈0.006）；无渲染预检
  apply 后绿/紫 state=in_slot（绿块 slot_at=ORANGE，trace 留痕）。
