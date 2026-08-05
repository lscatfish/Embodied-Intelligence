# 2026-08-05 规范角估计器与 place-verify 消歧四件套（issue #260/#261）

本分支做两件事：

1. `src/embodied_agent/vision/opencv/homography.py` 的 `transform_angle` 重写为正方形规范角估计器（issue #261）：四角点经 homography 投到世界系 → 两对平行边向量平均（`v01 − v23`、`v12 − v30`）→ mod 90 折叠 → 4θ 圆平均，输出恒在 `[-45°, 45°)`，从源消灭 `minAreaRect` w/h 交换导致的 θ/θ+90° 跳变。
2. `tools/place_verify` 四件套（issue #260 工具侧）：位置先验消歧 `select_nearest_object`（20 mm 容差显式失败 + 侦察无先验多候选歧义显式报错）、`PlaceSample` 新增 `pick_angle_deg`、报告 yaw 列改 `wrap90(复检角 − 抓取角)` 折到 `[-45°, 45°]`（无 pick 角的旧样本显示 `-`）、每轮源区抓取照片落盘 `r{轮}_pick_source.<后缀>`；并新增离线 A/B 脚本 `tools/place_verify/angle_ab_recheck.py` 对旧会话复检照片做新旧估计器对比，报告写 `data/place_verify/angle_ab_recheck.txt`。

## 本次修改了哪些文件

- `src/embodied_agent/vision/opencv/homography.py`：`transform_angle` 重写为规范角估计器；新增 `_fold_square_angle` 折叠函数。`models.py` docstring 已由主会话同步更新，此处不重复。
- `tools/place_verify/analysis.py`：新增 `select_nearest_object` 位置先验消歧、`wrap_square_angle_deg` 折叠函数、`PlaceSample.pick_angle_deg` 字段、yaw 差 `复检−抓取 mod 90°` 口径、`GroupStats` yaw 统计量、报告 yaw 列渲染。
- `tools/place_verify/verify_session.py`：侦察与每轮现测/复检/抓取全面使用 `select_nearest_object`；无先验多候选显式报错；记录 `pick_angle_deg`；落盘 `r{轮}_pick_source` 源区抓取照片。
- `tools/place_verify/angle_ab_recheck.py`：新增，旧会话复检照片离线 A/B 对比脚本。
- `tools/place_verify/tests/test_analysis.py`：补充消歧、yaw 折叠、旧样本 yaw 渲染 `-`、字段落盘等测试。
- `tools/place_verify/tests/test_session.py`：补充 `pick_angle_deg` 采样、源区抓取照片落盘等断言。
- `tests/vision/test_opencv_tracer.py`：补充 `transform_angle` 规范角/跳变不变性/输出区间/噪声稳健性测试。
- `docs/design/coordinate-system.md`：重写「角度变换（homography.transform_angle）」节，更新「符号一致性验证」表，补注规范角口径。
- `src/embodied_agent/vision/AGENTS.md`：坐标系约定行补充 mod 90 规范角说明。
- `tools/place_verify/README.md`：更新文件结构、落盘清单、功能清单、用法（含 A/B 脚本命令）。
- `tools/AGENTS.md`：工具清单地图 `place_verify` 行补充 #260/#261 说明。
- `docs/devlog/2026-08/2026-08-05-规范角估计器与place-verify消歧四件套.md`：本日志。

## 新增/变更的功能点

- **正方形规范角估计器（issue #261）**：
  - 世界系两对平行边向量相消平均：对边相消把角点噪声减掉，同时把 w/h 交换（即角点起点平移 90°）在数学上消去。
  - mod 90 折叠：把方向折到 `[-45°, 45°)`。
  - 4θ 圆平均：在 4 倍角上做向量平均，避免 `±45°` 边界回绕污染均值。
  - 输出恒在 `[-45°, 45°)`；例如真实转角 100° 输出 +10°。
- **位置先验消歧（issue #260 故障一）**：
  - 全部有预期位置的场景（源区抓块、托盘框现测、槽内复检、源区复检）改用 `select_nearest_object`：离预期最近 + 20 mm 容差，超容差显式 `LookupError`。
  - 侦察阶段尚无先验时，同帧多候选直接显式报错，拒绝 `objects[0]` 沉默取最大面积。
- **yaw 新口径（issue #260 故障二 + #261）**：
  - 样本新增 `pick_angle_deg` 记录抓取时视觉规范角。
  - yaw 差 = `wrap90(复检角 − 抓取角)`，折叠到 `[-45°, 45°]`；同一视觉链、同一规范角约定，帧间偏置相消。
  - 旧会话样本无 `pick_angle_deg` 时，报告逐轮明细 yaw 显示 `-`，不凑数、不崩溃。
- **源区抓取照片落盘（issue #261 实锤链）**：每轮源区抓块前保存 `r{轮}_pick_source.<后缀>`，作为抓取角原始证据可回溯。
- **离线 A/B 脚本 `angle_ab_recheck.py`**：
  - 读取 `data/place_verify/` 下旧会话的复检原图与 `samples.json`。
  - 同一组角点分别用旧估计器（第一条边方向）与新估计器重新出角。
  - 统计旧估计器 90° 跳变次数、折叠残差 std，新估计器残差 std。
  - 输出 `data/place_verify/angle_ab_recheck.txt`，纯离线，无需硬件。

## 决策链

issue #261 的触发来自 place-verify 离线分析：抓取对正 yaw 在正方形 w/h 歧义下逐次“掷 90° 硬币”，吸盘不对称贴合把落点偏置随机旋转 90°。

1. **治本优先干预实验即实锤**：先改工具侧加 `pick_angle_deg` 与抓取照片落盘，下一轮上机直接看“偏差向量 vs 抓取角 mod 90°”相关性；同时重写估计器从源消灭跳变。
2. **无条件折叠**：正方形 90° 旋转对称是物理事实，不依赖 w/h 哪条更长，因此规范角输出必须恒在 `[-45°, 45°)`，不与 `minAreaRect` 的 [-90,0) 口径妥协。
3. **出口单点收口**：只改 `HomographyModel.transform_angle` 一处，OpenCV 后端所有调用方自动获得规范角，无需在 detector/service 层再折叠。
4. **四角点平均**：用两对平行边平均而不是单条边，既消去 w/h 跳变，又把角点噪声通过对边相消降低。

## 验证

- **单元测试**：
  - `uv run pytest tests/vision/test_opencv_tracer.py -q`：规范角值、w/h 翻转不变性、输出区间、噪声稳健性通过。
  - `uv run pytest tools/place_verify/tests -q`：23 passed（消歧、yaw 折叠、旧样本渲染、字段落盘等）。
  - `uv run pytest tests/ -q`：996 passed, 8 skipped。
- **离线 A/B（issue #261 第 2 步实锤）**：
  - 4 组旧会话共 76 张复检照片：新估计器输出与旧折叠值逐轮一致，差值 <0.2°；新估计器序列稳定，残差 std 显著小于旧估计器折叠残差。
  - 旧估计器在复检照片上 90° 跳变共若干次——这反而证明跳变真实存在。
  - **诚实边界**：复检照片角度恒定在意料之内，因为块自身不转、放置 yaw 恒定（观察位 rz + ΔT_mean），w/h 掷硬币只发生在抓取瞬间；旧会话未落抓取照片，抓取角跳变的直接证据待下一轮上机。新估计器生效后，抓取角序列应稳定、放置偏差奇偶振荡应消失。

## Code-review 修复记录

- **侦察歧义显式化**：`_detect_tray` / `_detect_block` 在 `_tray_prior` / `_source_original` 尚未建立时，若多候选直接抛 `PlaceVerifySessionError`，避免 `objects[0]` 沉默误选。
- **yaw 差 = `-` 渲染**：`render_report` 对 `yaw_diff_deg is None` 显示 `yaw差=-`（而非 `yaw差=-°` 或崩溃）。
- **lambda 清理**：`angle_ab_recheck.py` 中按 review 要求把不必要的 lambda 改为普通函数，提高可读性。

## 关联 issue

- #260：place-verify 位置先验消歧 + yaw 口径修复。
- #261：正方形规范角估计器，消灭 minAreaRect w/h 交换导致的抓取 yaw 跳变。

## 遗留问题或下一步计划

- 下一轮上机跑 place-verify，验证：
  1. 抓取角序列（`pick_angle_deg`）是否稳定；
  2. 放置偏差是否不再出现奇偶 90° 振荡；
  3. 若振荡消失，即可确认 issue #261 修复生效。
- 若现场仍发现与 yaw 无关的系统性偏置，再按判定树分流：系统偏置走补偿参数调整，随机扰动走硬件/流程优化。
