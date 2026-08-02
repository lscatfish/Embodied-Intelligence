# gui 模块指导

Web GUI：FastAPI + Socket.IO 后端（本目录 Python）+ Vue 3 前端（`frontend/`），供现场人员控制 Agent、查看日志、做标定与放置校正。

## 结构地图

| 路径 | 说明 |
| --- | --- |
| `server.py` | `GuiServer`：Socket.IO 事件注册、`push_*` 推送、五项服务状态条看门狗 |
| `routes.py` | REST API 兼容入口，仅重导出 `api.router.create_router` |
| `api/` | REST 路由 adapter：`router.py` 组合根（`prefix="/api"`）；按 agent、speech、media、eai、zones、calibration、homography、color_calibration、placement_correction 分领域注册，请求体 Pydantic 模型与路由闭包随领域模块放置 |
| `logger.py` | `AgentLogger`：JSONL 落盘 `data/logs/` + `gui.push_log()` |
| `log_reader.py` | 日志历史读取/归一化；`SOURCE_PREFIXES` = agent/speech/eai_box 三源 |
| `log_visibility.py` | `VisibilityPolicy`：Web 可见性裁决（debug 隐藏 + info 节流），单一拥有点 |
| `log_tail.py` | `FileLogTail`：tail 日志文件增量推 GUI（支持轮转） |
| `log_ingest.py` | `LogIngestServer`：WS 接收 EAI_BOX bridge 推送（`log_ingest_port`，默认 8081） |
| `ops/` | 主机侧操作：语音服务生命周期、`.env` 读写、本机 IP 发现、EAI_BOX SSH 部署 |
| `frontend/` | Vue 3 + Vite 前端（详见下节） |

## 前后端通信（根 AGENTS.md「前后端必须严格对应」在此的具体化）

- REST：公开入口仍是 `routes.py::create_router`，实际由 `api/router.py` 组合各领域 adapter（`/api/*`）；前端封装在 `frontend/src/api.js`（`BASE='/api'`，逐方法对应）。**改任一 adapter 的路径/请求体模型/响应字段，必须同步改 `api.js` 及调用它的组件。**
- Socket.IO 推送（后端 → 前端）：事件名定义在 `server.py` 的 `push_*`——`state.update`、`log.entry`、`robot.progress`、`image.new`、`waypoint.update`；前端在组件中 `socket.on(...)` 监听（连接封装 `frontend/src/socket.js`）。
- Socket.IO 上行（前端 → 后端）：`task_abort`、`precheck_run`，见 `server.py::_register_events`。
- 字段名以后端 Pydantic 模型与 `push_*` 的 payload 为单一事实来源，前端照抄。
- 例外：`/api/debug/*` 路由不在本目录，在 `src/embodied_agent/debug/`（`create_debug_router`）；前端同样在 `api.js` 中。

## 构建 / 运行

- 后端：仓库根 `embodied-agent serve`（`cli.py::serve`），组装 FastAPI + Socket.IO，挂 `frontend/dist/` 为静态站，监听 `web_port`（默认 8080）。
- **前端是构建产物生效**：改 `frontend/src/` 后必须 `cd frontend && npm run build` 才会出现在 8080 页面。
- 前端热开发：`cd frontend && npm run dev`（vite 5173 端口，`vite.config.js` 已配 `/api` 与 `/socket.io` 代理到 8080）。

## 注意事项

- `frontend/dist/` 是构建产物，**禁止手改**（已被 .gitignore 忽略）；`frontend/node_modules/` 同理。
- 依赖注入在 `cli.py::serve`：`GuiServer` 经 `set_orchestrator()` 回接 `AgentOrchestrator`（避免循环依赖）；routes 只能走 `GuiServer` 的 Facade 方法，不穿透私有字段。
- `create_router(gui, config, calibration=None, *, homography_dir=None, robot=None, image_dir=None, detection=None, placement_correction=None)`：生产由 `cli.py::serve` 注入共享 `DetectionService` 与 `PlacementCorrectionService`；未注入 `detection` 时现场创建供测试/独立使用。
- **放置校正独立流程**：旧固定偏移校核服务与原面板已退役；现场在 `/placement-correction` 页面完成“自动抓取并贴近托盘 → 键盘六轴点动 → 确认样本”。可创建任意数量样本，逐条启用/停用，当前补偿由所有有效且启用的样本平均得到；异常样本默认停用，必须二次确认并强制启用。主要接口严格对应 `frontend/src/api.js`：`GET /api/placement-correction`、`PUT /api/placement-correction/settings`、`POST /api/placement-correction/session/{start|jog|confirm|cancel|continue|end}`、`POST /api/placement-correction/samples/{sample_id}/activation`、`DELETE /api/placement-correction/samples/{sample_id}`。
- **颜色标定依赖**：`/api/calibration/color/*` 路由直接使用组合根注入的共享 `DetectionService` 读取 `ColorProfileStore` 并执行 `find_candidates`；拍照与标定写入后的后端热更新仍通过 VisionService 的 `capture_task_card` / `reload_calibration` 完成，是否允许颜色标定由 `VisionService.color_calibration_available()` 按当前实际接线检查。路由不再从 VisionService 取出具体 OpenCV 后端，既有 REST 路径、请求体与响应字段保持不变。
- 九点标定扫点 `POST /api/calibration/homography/sweep` 统一走 `DetectionService.detect`：OpenCV 模式策略为 `PROFILE_THEN_DEFAULT`（有档案用档案，无档案回退默认），VM 模式为 `DEFAULT_ONLY`（保持旧行为）。响应 `color_profile` 字段取值为 `calibrated` | `default` | `fallback`，日志同步带档案状态；当次检测为空且档案状态为 `calibrated`（有档案但未检出）时，路由用 `SearchPolicy.UNION`（档案∪默认阈值并集）重试一次，重试命中则该点状态标 `fallback`，日志附带「建议到颜色标定页检查颜色档案」的引导语，重试仍空或无档案时按原逻辑报错：有档案未检出→引导重采该观察位该颜色样本；无档案未检出→引导先做颜色标定；`fallback` 仅当次兜底、不改档案本身，命中后仍需到颜色标定页重采。设计动机：旧档案失效时「仅档案」策略会把本来可用的默认阈值路堵死，导致九点重扫全灭；九点标定有人工 review/剔除兜底，召回优先的误检代价可控。新会话流程（issue #125）：用户先用示教器把吸盘对准物块，`start`（不移动机器人）→ `anchor`（GETPOSE 记录物块世界坐标 F，臂自动回观察位）→ `sweep` 逐点自动扫（物块全程不动，点对按平移恒等式合成）→ 9 点扫完进入 `review` 复核（可剔除误识别点/重扫失败点）→ `finish` 求解保存。扫点会话编排已提取为 `HomographySweepService`（`calibration/homography_sweep.py`，issue #127）：路由只做参数校验 + 转发，会话状态为 dataclass（`HomographySession`），`HomographySessionError` 统一转 HTTP；标定层的作用域、默认选择、schema v2 JSON 持久化与写后热更新由 `HomographyCatalog`（`calibration/homography_catalog.py`）统一拥有。旧 Homography schema 会被严格拒绝且不允许回退，路由不直接操作文件。issue #128 N 点标定：`start` 请求体新增 `shape` 字段（网格形状注册名，默认 `grid3x3`）；形状集合 `grid3x3`（9点）/`ring8`（8点去心）/`cross5`（十字5点）/`grid4x4`（16点），由 GridShape 对象体系注册表管理（`calibration/grid_shapes.py`）；新端点 `GET /api/calibration/homography/shapes` 返回全部形状（name/label/total_points）供前端建层表单下拉；会话视图 session 新增 `shape` 字段；`total_points` 由形状推导。旧端点 collect/nudge/confirm/skip 已删除。issue #190 anchor 校验链：anchor 端点新增 z 硬校验，GETPOSE 后当前 z 须比观察位 z 至少低 `anchor_min_drop_m`（默认 0.05m），否则路由返回 400 并提示"先把臂移到物块正上方"，会话停在 anchor 阶段不移动机器人，降臂后可重试；finish 响应新增 `warnings: list[str]` 字段，当 anchor_z 距观察位 z 不足 `anchor_min_drop_m` 或 confirmed 点占比低于 `sweep_min_confirmed_ratio`（默认 0.67）时给出警告并写入日志 action `homography_finish_warn`，但不阻断保存；两个阈值在 `AppConfig`（`anchor_min_drop_m` / `sweep_min_confirmed_ratio`）可配并出现在 GUI 配置面板「标定」分组；前端 `HomographyView` 的 anchor 确认弹窗与阶段提示文案已强化"必须先把臂降到物块正上方"，finish 结果面板展示 warnings 列表并在存在 warnings 时 toast 第一条。
> **实现演进说明（issue #159，2026-08-01）**：#132 的 `_meta.json` 用途指针已退役，改为**用途文件夹隔离存储**；下段已按 #159 重写，targets/layers/status/detect 等契约同步变更。

- **标定目标入口与用途层（issue #159）**：前端标定页拍照区下拉从 `/zones` 改为 `/targets`，后端下发可选标定目标。
  - 新端点 `GET /api/calibration/homography/targets`：返回建层标定目标列表。无用途观察位给一个标准层入口（`key="{waypoint}"`，`purpose: null`，label 从点位 note 与 `STANDARD_TARGET_DESCS` 组合，如 `source_area_obs` 后缀"物块上表面"）；`PURPOSE_WAYPOINTS`（当前仅 `target_area_obs`，定义在 `calibration/homography_catalog.py`）不再下发标准层入口，只追加两个用途入口：`key="{waypoint}:tray_floor"`、`key="{waypoint}:tray_block_top"`，label 从点位 note 与 `PURPOSE_LABELS` 组合。当前共 3 项。
  - `POST /api/calibration/homography/start` 请求体新增 `purpose` 字段（`tray_floor` / `tray_block_top` / `null`），并新增校验：无用途观察位带 `purpose` → 400；有用途观察位不带 `purpose` → 400。`HomographySession` 与 `finish` 按 `purpose` 把层存入对应用途子文件夹，不再写 `_meta.json` 的 `purpose_layers`。
  - `GET /api/calibration/homography/layers` 响应改为按作用域分组：`{"waypoint": ..., "groups": [{"purpose", "purpose_label", "default_layer", "layers": [...]}]}`；层项不再有 `purposes` / `purpose_labels` 字段。
  - `GET /api/calibration/homography/status`：有用途观察位返回 `{"calibrated": bool, "purposes": {purpose: {...}}}`，`calibrated` 仅当全部用途文件夹均有可用层时为 `true`；无用途观察位保持原结构。
  - `POST /api/calibration/homography/layers/default` 请求体加 `purpose`；`DELETE /api/calibration/homography/layers/{waypoint}/{layer}` 加 `purpose` 查询参数。
  - `POST /api/calibration/detect` 请求体加 `purpose`。
  - 前端：`frontend/src/api.js` 新增 `homographyTargets()`，`homographyStart` 增加第 7 参 `purpose`，`calibDetect` / `homographySetDefault` / `homographyDeleteLayer` 加 `purpose`；`frontend/src/views/HomographyView.vue` 层列表按文件夹分组展示（每组小标题=用途标签），删"用途"列，无"未分组"区，`?waypoint=` 预选兼容裸观察位；`frontend/src/views/CalibrationView.vue` 校核状态聚合用途分组；`ColorRecognitionView.vue` readiness 项显示用途作用域；`SelectionEvidencePanel.vue` 显示"解算层：purpose/layer"；`locales/zh.json` / `en.json` 删除 `homography.layerPurpose` 键。
- 日志三源格式与文件名前缀见 `log_reader.py` 头注；改格式需同步它。
- `AppConfig.to_groups()`「运动参数」分组已暴露 `release_settle_s` / `grip_settle_s`（issue #193），设置页可改、`POST /api/config` 保存即热更新（`RobotService` 每次调用实时读 `config`）；前端标签含"勿置 0"提示，置 0 会重新引入 #162 带块上移风险，见 `docs/adr/0002-suction-settle-python-configurable.md`。
- 路由实例每次 `routes.py::create_router()` 新建（由 `api/router.py` 组合，防测试间闭包残留），勿改回模块级共享实例；领域 adapter 只注册本域端点，不改变公开方法、路径、请求体或响应字段。
- 机械臂移动面板为共享组件 `frontend/src/components/ArmMovePanel.vue`（原 `ArmDebugPanel.vue`）：`compact` prop 控制模式——精简模式（`compact=true`，位姿/滑块/jog/键盘说明/拍照预览）嵌入 `/calibration`、`/homography`、`/color-calibration` 三个标定页顶部，全量模式在 `/debug`。拍照预览是独立自包含组件 `ArmSnapshot.vue`（面板内嵌：compact 模式放右栏，全量模式放左栏底部；320x200 固定容器 + 点击全屏放大）。键盘 jog 有焦点保护：焦点在 input/textarea/select/contentEditable 上时按键不触发。预览拍照走 `POST /api/camera/snapshot` → `VisionService.capture_preview()`（覆写固定名 `_preview.<扩展名>`，jpeg/jpg 跟随源文件，删 VM 原文件防堆积；失败返回空，路由转 502）；`/api/images` 列表排除 `_` 前缀内部文件、jpeg/jpg 都收。
