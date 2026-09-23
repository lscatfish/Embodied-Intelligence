# 2026-09-23 sim 默认 FOV 改实机实测口径（#1904）

## 背景

sim 相机默认水平视场角 60° 是「真机 HFOV 未实测暂按」的历史占位
（`render/camera.py` 注释原话）。2026-09-23 任务二实机数据链（见
`2026-09-23-task2-sim-chain.md`）从实机 `runtime_config/calibration/camera_model.json`
反推实测：fx = 3458.3603824982224px → HFOV = 2·atan(1536/3458.36) = **47.896°**。
实机 FOV 下场景几何与 60° 差异显著（托盘板几乎充满目标位视野，角落槽块顶贴帧缘，
见 #1905/S6 实测）——默认口径不改，新增场景按 60° 验证出的几何对真机不成立。

## 改动

- `src/simulator/render/camera.py`：`CAMERA_HORIZONTAL_FOV_DEG` 60.0 →
  **47.895948124067424**（实机 fx 精确反推值，sim 默认 fx 与实机标定文件位级对齐）；
  注释改写实测来源与换算公式（实机重标定焦距变化时同步更新）。
- `src/embodied_agent/config.py`：`camera_focal_px` 缺省 2660.4 →
  **3458.3603824982224**（与 sim 内参成对契约，issue #640；仅作标定求解归一化初值，
  finish 活读不受影响）。
- 注释/文档同步：`config/mount.py`（默认值注释）、`src/simulator/AGENTS.md`
  （三处 60° 现状描述）、`tests/.../calibration_replay.py`（扫点步长注释——
  sim 默认 FOV 与真机同口径后，自动步长行为已与真机一致）。
- 测试断言跟进（默认值单源原则，60° 字面量收敛到常量/实机值锚）：
  - `test_renderer.py`：独立 oracle `EXPECTED_FX` 2660.4300404257956 →
    3458.3603824982224（锚 = 实机 camera_model.json 实测焦距，不复刻生产公式）；
  - `test_panel_camera_fov.py` / `test_panel_profiles.py` / `test_profile_store.py`：
    `approx(60.0)` → `approx(DEFAULT_CAMERA_FOV_DEG)`（API/档案行为锁默认值本身，
    不锁第二份字面量）；`test_default_profile_matches_current_defaults` 保留实机值
    硬锚一行；缺键兼容测试改名 `..._uses_default`；
  - `test_camera_intrinsics.py`：合成 oracle 焦距 60° → 47.896° 同源；
  - webgl/optix 契约测试注释（行为契约不变：缺省 = 构造期内参，覆盖传导）。

## 不变量

- FOV 可调范围 40~80° 不变（47.896° 在量程内）；帧级 `fov_deg=` 覆盖、面板旋钮、
  档案 save/load/缺键兼容行为全部不变——只换默认值。
- task2 实机数据链（feat/task2-sim-chain）显式传 fov_deg 从实机文件反推，
  与本默认天然一致（fx 断言 abs=60px 余量内位级相等）。

## 60° 时代场景几何的回归修复（全部按实机 FOV 重调场景，不回退默认值）

首跑全量 9 失败，逐个归因修复（均为测试场景/数据重调，零业务逻辑改动）：

1. **渲染契约三件套**（webgl raster/pathtrace/optix）：契约悬停位 z 0.40→0.46
   （47.9° 下四块越帧缘 −51px；0.46 全块余量 ≥99px，距基座 0.882m 贴工作半径
   上限）；畸变节摆位从世界初始位预偏 −x 0.08m（原位块整体出左缘 u=−323，
   预偏后针孔余量 172px、warp 最大位移 140px 仍远超块半宽 93px）。
2. **bj1-3 fixture 青/粉/棕重排**（`fixtures/sim_layouts/bj1-3/layout.yaml`）：
   60° 时代定位的 cyan/pink 在实机 FOV 出帧 111px。cyan 定 (−0.200,−0.004)、
   pink (−0.197,0.033)、brown (−0.165,0.018)——青色受托盘板（+x）与 pink（+y）
   双向夹挤，该组合同时满足 rig 示教位四角在帧、九色锁色探位 150px 帧缘闸、
   互距 ≥ 半边和+2mm、不压板/卡矩形。
3. **标定回放扫点步长**（`calibration_replay.py`）：60° 时代手填 68mm（可达性
   上限）在 47.9°+15° 倾斜下远侧角点出帧（每档 7 点 < 留出验证 8 点闸 → 焦距
   估计 unobservable 拒发布）；改 min(可达性上限, 55mm 帧内上限)。生产自动档
   （X77/Y126mm）在实机 FOV 下反而超工作半径（0.8932m > 0.8865m），真机同理
   会走预检报错指引手填的路径——测试与生产行为一致。
4. **linked_rig 源观察位**（`linked_rig_testkit.py` SOURCE_OBS_POSE）：z 0.40→
   0.46——0.40 下 red/yellow/green/purple 四角越帧缘 −109px；0.50 虽视野最宽
   但最远块（青）归中位距基座 0.906m 超半径 IK_FAIL（finals seq4 实证）；
   0.46 是视野/可达性交集（九块全帧内 + 青归中 0.884m 贴限）。
5. **parsed_flow 重示教宽位**（_WIDE_Z_M 0.35→0.45）：源区九块余量 246px <
   300px 闸 → 抬高恢复（与真机「视场收窄往高示教」同一动作）。
6. **parsed_flow 裁判蓝块搬位**（_JUDGE_BLUE_OFFSET_BASE (+0.031,+0.021)→
   (+0.070,−0.030)）：原偏移在 fixture 历次重排后落点距紫块中心仅 5~9mm
   （块体重叠，蓝只剩一条可见边，60° 低机位靠缘分检出、47.9° 高机位低于面积门
   → block_not_found）。新偏移落净空位（最近块 50mm、帧内余量 447px），恢复
   注释里「≥ 半边长和+2mm」的原始设计意图。
7. **linked_flow 中畸变精度场景**：随源观察位抬高自愈（同根因 4）。

## 测试结果

- 全量：`uv run pytest tests/ -q` → **2914 passed, 12 skipped, 0 failed**（462s），
  与 final 基线（PR #1901 CI 同数）一致。
- ruff check/format：全过。
- 首跑 9 失败 → 按上节七项场景重调后归零；无业务逻辑改动（src 仅默认值与注释）。

## 遗留

- 实机重标定后 fx 变化需同步常量（注释已写明换算公式与来源文件）。
- 源观察位 0.46m 是「视野 ∪ 可达性」的交点，余量薄（青归中距半径上限 2.2mm）；
  真机示教时源区机位高度需同样核算最远块归中可达性。
- 生产自动扫点步长（铺满视野）不感知可达性，预检报错指引手填——真机 47.9°
  FOV 下该路径会被真实走到（本链已按指引口径接入 55mm 手填）。
