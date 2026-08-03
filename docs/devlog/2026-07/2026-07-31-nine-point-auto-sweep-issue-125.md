# 九点标定自动扫点重构（issue #125）

> Web 九点标定流程重构：旧「每点人工挪块 + collect/confirm 9 次循环」废弃，改为「示教器对准物块一次（anchor）+ 臂按 3×3 网格自动扫点（sweep）+ 复核剔除/重扫（review）」，点对按相机纯平移恒等式合成，与旧挪块方案严格等价。

## 背景

旧 Web 九点标定每个点都要：人工把物块挪到视野中心 → `collect` 拍照检测 → 示教器把吸盘对准物块 → `confirm` 记录世界坐标，9 次循环。现场痛点是 **9 次示教对准耗时**且依赖人工对准精度；对齐环节的 nudge 也只是为这套人工流程服务。

issue #125 的核心观察：物块固定、相机纯平移（同 Z 同姿态）时，**像素(臂在 Pᵢ 拍固定块) ≡ 像素(观察位拍「块 + (P_obs − Pᵢ)」)**——因此物块全程不动、只人工对齐一次，其余 8 个位置由臂按已知位姿自动走完，世界坐标直接合成 `world = F + (P_obs − Pᵢ)`，Pᵢ 取移动后实测位姿（GETPOSE，消除到位误差）。

## 设计决策

- **平移恒等式合成点对**：与旧挪块方案严格等价（数学上只是参考系平移），但物块不动、零重复示教。
- **anchor 一次对齐**：用户用示教器把吸盘对准物块顶面中心（系统不参与）；`anchor` 端点 GETPOSE 记录物块世界坐标 F，臂自动回观察位进入扫点。`F.z` 即该层 `anchor_z`（≈物块顶面）。
- **全自动扫点**：`sweep` 缺省按游标顺序扫 3×3 网格（以观察位为中心、±`grid_step_mm`、同 Z 同姿态纯平移），可指定 `index` 重扫失败点；检测失败不报错，该点自动 `skipped` 并带 `fail_reason` 分案引导文案（有档案未检出→引导重采样本；无档案未检出→引导先做颜色标定）。
- **复核剔除/重扫**：9 点扫完进入 `review` 阶段，`exclude {index}` 人工剔除误识别点（置 `skipped`，`fail_reason="人工剔除（误识别）"`），失败点一键重扫；`finish` 语义不变（≥4 个 confirmed 点对求解、首层自动默认、热更新）。
- **`anchor_z` 改名兼容**：`HomographyModel` 的 `height` 字段更名为 `anchor_z`（构造参数/属性/层 json 键；纯元数据不参与解算），load 回退读取旧 json 的 `height` 键；层列表 API 响应字段同步为 `anchor_z`。
- **检测复用 DetectionService**：sweep 与颜色标定/业务识别同一检测管线——OpenCV 模式 `PROFILE_THEN_DEFAULT`、VM 模式 `DEFAULT_ONLY`（issue #94 语义不变），响应与日志带 `color_profile`。
- **N 点标定留扩展未实现**：网格偏移集中在 `_grid_offsets()` 一处，扩展 N 点标定只动这里，本期未实现。
- **旧端点删除**：`collect`/`nudge`/`confirm`/`skip` 全部删除（对齐全程用示教器，nudge 不需要了）。

## 修改文件

| 文件 | 改动 |
|------|------|
| `src/embodied_agent/gui/routes.py` | `HomographyStartRequest` 参数改为 `{waypoint, layer_name, color="RED", grid_step_mm=40, force=false}`（删 height）；新增 `anchor`/`sweep`/`exclude` 端点，删除 `collect`/`nudge`/`confirm`/`skip`；会话状态机 `phase: anchor→sweep→review`；`_session_view()` 新增 `grid_step_mm/anchor/point_index/total_points/records`（每点含 `status/pixel_xy/world_xy/image_filename/detection/fail_reason`）；层列表响应字段 `height`→`anchor_z`。 |
| `src/embodied_agent/vision/opencv/homography.py` | `HomographyModel` 字段 `height`→`anchor_z`（构造参数/属性/json 键，纯元数据）；load 回退兼容旧 json 的 `height` 键。 |
| `src/embodied_agent/gui/frontend/src/api.js` | 端点封装同步：删 collect/nudge/confirm/skip，新增 anchor/sweep/exclude，start 参数更新。 |
| `src/embodied_agent/gui/frontend/src/views/HomographyView.vue` | 建层表单 = 层名 + 颜色 + 网格步长（不再填高度）；开始时弹窗确认 anchor 后自动 anchor → 自动逐点扫（每点实时显示图像 + 识别框）；复核表格点击行预览识别框、可剔除/重扫；失败点一键重扫。 |
| `src/embodied_agent/gui/frontend/src/locales/{zh,en}.json` | 新流程文案（anchor 确认弹窗、扫点/复核状态、fail_reason 引导等）。 |
| `tests/vision/test_homography_layers.py` | 适配新会话状态机与 anchor_z 改名。 |
| `tests/vision/test_calibration_api.py` | 适配 start 新参数与新端点。 |
| `tests/vision/test_review_fixes.py` | 复核剔除/重扫语义适配。 |
| `tests/vision/test_homography_calibration.py` | `HomographyModel` anchor_z 构造/持久化兼容适配。 |
| `docs/design/08-gui.md` | homography API 表格：start/collect/nudge/confirm/skip 五行替换为 start（新参数）/anchor/sweep/exclude，session 视图字段同步，finish 行保留。 |
| `docs/design/03-vision.md` | SearchPolicy 列表「九点标定采集」→「九点标定扫点（sweep）」。 |
| `docs/calibration/nine-point-calibration-guide.md` | 「本项目代码对应」标定采集（Web）行改为新流程；层 json 字段 `height`→`anchor_z`（含旧键兼容）；新增「Web 自动扫点流程（issue #125）」小节（流程 + 平移恒等式原理 + 与旧方案等价性说明）。 |
| `src/embodied_agent/gui/AGENTS.md` | collect 条目改为 sweep 条目（DetectionService 策略与分案语义不变），补 anchor→sweep→review 新会话流程说明。 |
| `docs/devlog/2026-07/2026-07-31-nine-point-auto-sweep-issue-125.md` | 本文档。 |

## 测试结果

- `uv run pytest tests/vision/ tests/gui/`：**293 passed**（vision + gui 全量）。

## 遗留

- N 点标定（非 3×3 网格）留了扩展点（`_grid_offsets()`）但未实现。
- 旧 json 的 `height` 键仅 load 时回退读取，保存即写新键 `anchor_z`；存量层文件加载一次后自然迁移。

## code review 修复

重构合入后的 code review 修复（测试全过），共五项：

1. **finish 支持手动修正层高度**：`POST /api/calibration/homography/finish` 新增可选请求体 `{anchor_z?: float}`（米），缺省仍取 anchor 时刻法兰 Z（`src/embodied_agent/gui/routes.py` 的 `HomographyFinishRequest`）。前端标定页会话区显示可编辑的 anchor Z 输入框（mm），finish 时提交（`HomographyView.vue` 的 `anchorZMm`）。
2. **exclude 阶段校验**：`POST /api/calibration/homography/exclude` 仅 review（复核）阶段可用，其他阶段返回 400（`src/embodied_agent/gui/routes.py`）；前端剔除按钮同样只在 review 阶段显示（`HomographyView.vue`）。
3. **records 新增 `excluded` 字段**：会话每点带 `excluded` 布尔，标记人工剔除、与检测失败区分；前端"重扫失败点"判定改用此字段（`skipped && !excluded`），不再匹配 `fail_reason` 文案；sweep 重扫该点时复位为 false；`GET session` 会话视图 records 内含此字段（`src/embodied_agent/gui/routes.py` + `HomographyView.vue`）。
4. **前端进度不再硬编码 9**：改用 session 下发的 `total_points`（`HomographyView.vue` 的 `totalPoints`），为 N 点标定留扩展。
5. **ruff 行长不设限**：`pyproject.toml` 的 `[tool.ruff.lint]` 增加 `ignore = ["E501"]`（仓级偏好，长行交给评审把关）。

文档同步：`docs/design/08-gui.md`（homography API 表格 finish/exclude/session 行）、`AGENTS.md`（ruff 配置说明）、`docs/spec-homography-dedicated-page.md`（编者按，标注 collect 等端点已被取代）。

## 真机撞机修复（2026-07-31 下午）

### 撞机经过与根因

下午真机调试抓放时发生撞机。排查结论：**XY 识别本身正确**（红块像素 ≈(1230,1540) 经标定矩阵反算与检测输出 (-643.9, 74.5)mm 吻合，重投影误差 0.091px），问题全部出在 Z 向高度链：

1. **过期绝对高度配置**：标定层 `anchor_z=0.231m`（物块顶面），但 `.env` 的 `SAFE_HEIGHT=0.15` 是旧台面的过期绝对值，hover 目标比物块顶低 81mm。
2. **抓放通道绕过 Z 下限预检**：`pick_at` 直接调 `_client.movej`，不经 `_check_z_lower`（issue #120 时期的有意豁免），`.env` 里的 `Z_LOWER_M=0.22` 未生效。
3. **movej 关节空间曲线下落**：接近段用 `movej`（关节插值），轨迹是曲线而非直上直下，下降途中扫撞台面触发保护性停止（日志 6.3s 后 ConnectionError），臂停在非目标位置。

### 修复内容

1. **抓放高度改由 anchor_z 驱动**：OpenCV 后端 `detect_with_evidence` 返回的 `VisionObject.z` 由 0.0 改为标定层 `anchor_z`（≈物块顶面法兰 Z），成为抓放工作高度的唯一来源；VM 后端路径不变（z = `work_z` + offset dz）。配置层删除 `safe_height` / `descend_distance` 绝对值字段，新增 `hover_clearance`（默认 0.05，hover 相对工作高度的抬升余量）与 `pick_press_offset`（默认 -0.005，下降终点相对工作高度的偏移，负值=轻压弹簧），环境变量对应 `HOVER_CLEARANCE` / `PICK_PRESS_OFFSET`；`to_groups()` 的"运动参数"组同步换键。
2. **抓放 Z 预检收口**：`RobotService._grip_heights()` 对最低点 press_z 做 `_check_z_lower` Z 下限预检，抓放通道不再绕过软限幅。
3. **接近段 movej → movel**：`pick_at` / `place_at` 的接近段改为 `movel`（直线插值），保证直上直下（用户明确要求）。

### 文档同步

`docs/design/01-config.md`（字段与 .env 示例换键）、`docs/design/04-robot.md`（pick_at/place_at 机制描述）、`docs/启动指南.md`（.env 示例）、`docs/design/coordinate-system.md`（Z 来源说明）。
