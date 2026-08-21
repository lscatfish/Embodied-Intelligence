# gui 模块指导

Web GUI：FastAPI + Socket.IO 后端（本目录 Python）+ Vue 3 前端（`frontend/`），供现场人员控制 Agent、查看日志、做标定与放置校正。

## 结构地图

| 路径 | 说明 |
| --- | --- |
| `server.py` | `GuiServer`：Socket.IO 事件注册、`push_*` 推送；五项服务状态、预检与 EAI_BOX 活动委托 `SystemHealthMonitor` |
| `task_image_presentation.py` | `TaskImagePresentationService`：首页当前任务图片与当前工作状态的内存缓存、只读事件投影（TaskActivity 事件 + 结构化日志 + 状态迁移 + 图片阶段）、revision 与 Socket 推送单一拥有者；只保存公开展示状态，不参与视觉或任务决策 |
| `routes.py` | REST API 兼容入口，仅重导出 `api.router.create_router` |
| `api/` | REST 路由 adapter：`router.py` 组合根（`prefix="/api"`）；按 agent、speech、media、eai、zones、motion、calibration、homography、color_calibration、verticality、placement_correction、placement_compensation 分领域注册，请求体 Pydantic 模型与路由闭包随领域模块放置 |
| `api/motion.py` | 运动配置完整草稿读写、revision/超档冲突响应，以及 Lua 五档四参数实时只读查询 |
| `logger.py` | `AgentLogger`：JSONL 落盘 `data/logs/` + `gui.push_log()` |
| `log_reader.py` | 日志历史读取/归一化；`SOURCE_PREFIXES` = agent/speech/eai_box 三源 |
| `log_visibility.py` | `VisibilityPolicy`：Web 可见性裁决（debug 隐藏 + info 节流），单一拥有点 |
| `log_tail.py` | `FileLogTail`：tail 日志文件增量推 GUI（支持轮转） |
| `log_ingest.py` | `LogIngestServer`：WS 接收 EAI_BOX bridge 推送（`log_ingest_port`，默认 8081） |
| `ops/` | 主机侧操作：语音服务生命周期、推理位置切换事务（`speech_location.py`，含 location↔部署包↔服务名映射唯一登记处）、`.env` 读写、本机 IP 发现、EAI_BOX SSH 部署 |
| `frontend/` | Vue 3 + Vite 前端；`src/views/MotionConfigurationView.vue` 为 `/motion` 运动配置页 |

## 前后端通信（根 AGENTS.md「前后端必须严格对应」在此的具体化）

- REST：公开入口仍是 `routes.py::create_router`，实际由 `api/router.py` 组合各领域 adapter（`/api/*`）；前端封装在 `frontend/src/api.js`（`BASE='/api'`，逐方法对应）。**改任一 adapter 的路径/请求体模型/响应字段，必须同步改 `api.js` 及调用它的组件。**
- Socket.IO 推送（后端 → 前端）：事件名定义在 `server.py`——`state.update`、`log.entry`、`image.new`、`waypoint.update`、`health.snapshot`、`precheck.result`；`task_image.snapshot`/`upsert`/`activity` 三事件由 `task_image_presentation.py` 发出（载荷见下段「首页当前任务图片流」）。前端在组件中 `socket.on(...)` 监听（连接封装 `frontend/src/socket.js`）。`health.snapshot` 载荷为 `{"items":[{"name","ok","msg"}]}`，与 `GET /api/service_status` 保留的旧兼容结构一致，不暴露传输层差异。（`robot.progress` 已退役，issue #393：前端零消费，进度并入 TaskActivity `step_completed` 事件经 `task_image.activity` 投影。）
- 当前任务图片展示：`GET /api/task-image-preview` 返回当前内存会话快照，形状为 `{"session": null}` 或 `{"session": {"session_id", "task_kind", "revision", "started_at", "activity", "records"}}`，**不扫描图片目录**。`activity` 含 `code`、`params`、`step`、`total`、`last_result`、`updated_at`；`last_result` 为 `null` 或含稳定 `code` / `params` 的最近可继续单步结果。Socket.IO `task_image.snapshot` 载荷与该 REST 响应相同；每次任务会话创建及客户端连接时推送。`task_image.upsert` 载荷为 `{"session_id", "revision", "activity", "record"}`，其中 `record` 含 `record_id`、`sequence`、`revision`、`captured_at`、`image_url`、`stage`、`status`、`backend`、`overlay_available`、`detection_count`、`detections`、`notice`；`activity` 是该 upsert 同一 revision 下的完整当前工作状态，前端将其与 `record` 原子合并，避免 `task_image.activity` / `task_image.upsert` 异步乱序导致状态丢失。新增 `task_image.activity` 增量事件，载荷为 `{"session_id", "revision", "activity"}`；图片与当前工作状态统一以 `session_id` 和递增 `revision` 合并更新，内部原始图片路径不得出现在对外载荷中。
- Socket.IO 上行（前端 → 后端）：`task_abort`、`precheck_run`，见 `server.py::_register_events`。
- 字段名以后端 Pydantic 模型与 `push_*` 的 payload 为单一事实来源，前端照抄。
- 例外：`/api/debug/*` 路由不在本目录，在 `src/embodied_agent/debug/`（`create_debug_router`）；前端同样在 `api.js` 中。

### 统一健康监控与串行轮询（issue #322）

- `GuiServer.set_orchestrator()` 创建 `SystemHealthMonitor`，统一拥有机器人、视觉、语音、EAI_BOX、大模型五项健康快照；`GuiServer` 只做兼容结构投影、Socket.IO 推送和 REST adapter，不再各自实现探活算法。探活入口显式注入（issue #398）：`SystemHealthMonitor` 不收 AgentContext，构造时由 `set_orchestrator()` 从 ctx 适配出 robot/vision/ai 探活 callable 与 speech 连接判断 callable（lambda 迟绑定，服务对象热替换对后续探活生效）。看门狗生命周期归组合根：`cli.py::serve` 启动即经 `GuiServer.start_health_monitor()` 拉起，关停经 `close_health_monitor()` 释放；首个 `GET /api/service_status` 仅保留幂等兜底，不再惰性启动。服务名单（稳定 ID + 展示名 + 顺序）唯一来源是 `health.py` 的 `SERVICE_ORDER`/`SERVICE_LABELS`，状态条、关停日志与健康探活共用。
- `GET /api/service_status` 与预检继续返回 `[{name, ok, msg}]`，现有 `/api/*` 路径和响应字段不变。`health.snapshot` 只做变化推送：任一服务 ok 翻转才推送，首轮建基线不推，客户端首帧由连接事件与 REST 兜底；只有确认状态变化才写 `health.transition`，稳定探活不重复写业务日志。手动预检（decisive）与看门狗轮不共享同一探活轮，预检不会拿到防抖结果。
- 前端周期请求统一使用 `frontend/src/serial_poller.js` 的 `SerialPoller`：上一轮完成后才安排下一轮，慢请求绝不重叠；页面隐藏时暂停并中止当前请求，恢复可见后立即刷新；组件卸载时 `stop()` 通过 `AbortController` 取消在途请求，并用代次隔离旧响应。请求成功后按正常 `intervalMs` 调度，失败后按 `retryIntervalMs` 调度；`retryIntervalMs` 未配置时默认为 `intervalMs` 的两倍（失败退避），显式配置则按配置值。
- 当前已迁移机械臂位姿/状态 250ms 轮询、服务状态 5s REST 兜底轮询和放置补偿状态/预检 2s 轮询。机械臂实时位姿属于遥测，不作为健康探活证据。

### 首页当前任务图片流（issue #294 / #299 / #301）

- `HomeView.vue` 在挂载时通过 `api.getTaskImagePreview()` 恢复包含 `activity` 的快照，并监听 `task_image.snapshot` / `task_image.upsert` / `task_image.activity`，按会话与 revision 合并图片和当前工作增量；`ImagePreview.vue` 接收该会话，左侧显示当前原图与 canvas 框，右侧显示本轮图片历史和检测详情。默认跟随最新图片；人工选择历史项后暂停跟随，点击“回到最新”恢复，但顶部始终显示实时工作状态而非历史图片对应阶段。
- `ImagePreview.vue` 顶部状态栏横跨大图与历史栏，按稳定 `activity.code` / `params` 在前端提供中英文业务动作。任务二进入单条装配指令后，在明确的指令内动作集合期间，主行持续显示“当前指令：将{block_color}方块放到{tray_color}托盘”及 `step/total`，下方独立显示随 `activity.code` 变化的“当前小动作”；返回原点、`completed` / `failed` / `stopped` 终态以及建图、复述等非指令内阶段仍使用原来的单行动作，禁止挂住上一条指令。该分层只属于前端展示，不增加后端状态或业务回调。终态保留在本轮会话快照中，直到下一任务创建新会话；最近一次跳过原因仍单独显示。旧的独立 `TaskProgress.vue` 已删除，首页不再同时维护第二套进度状态。
- 当前工作状态由 `TaskImagePresentationService` 在 GUI 展示层只读投影：任务二步骤级状态（总起句/步首/跳过/失败/单步完成）消费任务层 TaskActivity 结构化事件（issue #393，经 `GuiServer.push_activity` → `observe_task_activity`，单一事实源，不再解析播报文案）；motion/ai/agent 结构化日志、Agent 状态迁移与视觉图片阶段仍走 `push_log` / `push_state` 既有通道。三事件（`task_image.snapshot/upsert/activity`）载荷形状不变，前端零改动；`align_failed`/`task_completed` 无对应前端 code 不投影，终态仍由 `observe_state` 收口。
- 每次 Agent 任务启动都会替换为新会话，旧会话记录不再出现在首页；任务结束后本轮记录保留到下一次任务启动。首页空闲时显示等待状态，不从 `/api/images` 或图片目录混入标定、调试或旧任务图片。
- 展示旁路复用同一次 OpenCV 已有 CAPTURE 和检测证据，不触发额外检测，也不影响定位、消歧、放置确认或异常语义。`detections` 的像素证据包含原检测的 `corners_px`、中心、面积、角度等字段，并增补 `color`、`selection`（`selected` / `candidate` / `excluded`）和 `reason`；单色定位检测的像素证据缺少 `color` 时，`TaskImagePresentationService` 从对应 `TaskImageStage` 的颜色字段补齐，阶段也没有颜色时使用“目标”，前端仍保留同口径显示兜底，禁止向用户显示 `undefined`。
- `ImagePreview.vue` 的“图片已不可用”仅表示当前图源加载失败：图片成功触发 `load` 时必须清除旧错误，所选记录或其 `revision` 使图源变化时也要先复位旧错误，避免保持最新模式把前一次短暂失败遗留到后续图片。此修复不增加定时重试或额外请求，也不修改图片发布、视觉检测及任务业务调用。
- 首页检测框与标签统一复用 `frontend/src/utils/canvasOverlay.js` 的 canvas 绘制能力：当前任务图片 canvas 只绘制白色外轮廓、彩色边框和标签，不对框内做半透明填充，避免改变原始色块观感；已选框与候选框保持明显线宽差异，标签采用黑字白描边以兼顾明暗照片背景。颜色标定页的候选框和标签也复用同一工具，但保留既有候选选中状态、线宽及填充语义；手动画框交互不受影响。
- 任务一场景识别完成后的顶部结果文字复用既有 `agent/scene` 结构化日志正文：`TaskImagePresentationService` 将其投影为 `activity.last_result={code: "scene_recognized", params: {description}}`，前端在“正在播报场景识别结果”下追加“识别结果：……”；该展示不新增任务回调，不改变语音播报或任务业务顺序。
- 任务一与任务二开头的 `task_card` 阶段均为 `raw_only`，只显示原图，不进行色块检测或绘制框。VM 图片记录不提供像素框，`overlay_available=false` 时前端只显示原图及“当前后端不提供检测框”；当前 VM 常规检测接口也不返回图片路径，因此展示会话只会收到显式任务卡拍照的 VM 原图。OpenCV 检测过程先以 `detecting` 展示原图，成功后更新为 `detected` 或 `no_detections`；检测异常时，`VisionService` 会先将当前 `image_stage` 已捕获的图片更新为 `detection_failed`，再继续抛出原异常，既有任务异常语义不变，图片保留在历史中。

### 语音推理位置与盒子端部署 REST 契约

- `GET /api/speech/inference-location`：返回 `{ok, location("pc"|"box"), box_ip, speech_url}`。
- `POST /api/speech/inference-location`：请求 `{location, box_ip}`。切盒子端推理前先探测盒子 `http://<box_ip>:8765/health`，未就绪返回 `{ok:false, code:"BOX_NOT_READY", msg}` 且不改变配置；成功返回 `{ok:true, location, box_ip, speech_url, msg}`，其中 `box_ip` 是服务端实际持久化的值。成功后持久化 `SPEECH_INFERENCE_LOCATION` / 盒子 IP / `speech_url`（PC 端推理=`http://127.0.0.1:8765`），本地语音服务生命周期自动跟随（box→stop，pc→start），并热更新 `SpeechClient` 地址（经 `GuiServer.apply_config`）。主服务启动不自动拉起语音。
- 前端内部契约：`App.vue` 是推理位置 draft/saved 及盒子 IP draft/saved 的唯一拥有者，通过 provide/inject 让草稿跨路由保留；`HomeView.vue` 只负责把该状态转成 props/events 交给 `SpeechServicePanel`、`EaiBoxPanel`、`EaiBoxEnvPanel`。任一面板的下拉变化只更新统一草稿，使三个下拉即时联动；只有 `SpeechServicePanel` 的“应用”操作调用 `POST /api/speech/inference-location`。提交成功时，必须以服务端响应的 `location` 和实际持久化的 `box_ip` 更新 saved 状态；健康检查、目标服务启动或配置提交失败时，必须把推理位置和盒子 IP 一并恢复为已保存值。浏览器刷新时由 `App.vue` 单次调用 `GET /api/speech/inference-location` 恢复已应用状态；普通路由切换不得重新 GET 或用默认值覆盖跨路由草稿，三个子面板不得自行请求。
- `GET /api/speech/status`：盒子端推理时返回盒子 `/health` 探测结果（`location:"box"`），否则返回本地语音服务状态并带 `location:"pc"`。
- `POST /api/eai_box/deploy`：请求体含 `package`（`Literal["bridge","speech"]`，默认 `"bridge"`）与 `force_models`；非法 `package` 返回 HTTP 422。部署为后台任务：校验通过后立即返回 `{"ok": true, "started": true}`；同一时刻只允许一个部署任务，进行中再发返回 HTTP 409。`speech` 走 `SpeechBoxDeployer`（含模型增量同步，首次全量约 1GB），`bridge` 走原 `EaiBoxDeployer`。前端 `EaiBoxPanel` 约每 1.5s 轮询 `GET /api/eai_box/deploy-status` 渲染逐步进度。
- `GET /api/eai_box/deploy-status`：返回 `{"ok", "running", "steps", "result"}`；`steps` 随部署推进实时追加，`running=false` 时 `result` 为最终结果。
- `POST /api/eai_box/start|stop|status`：请求体含 `package`，按 `eai-bridge.service` / `eai-speech.service` 选择 systemd 服务。`start` 先对对端执行 `systemctl --user disable --now`，再对目标执行 `enable --now`；`stop` 对目标执行 `disable --now`；`status` 只读探测两项服务。三者的正常响应均含 `services.bridge` / `services.speech`（各有 `active`、`enabled`）、`active_package` 和 `service_conflict`；`active_package` 为 `bridge`、`speech`、`conflict` 或 `null`。`start` 另返回当前 `inference_location` 与 `routing_matches`，用于判断启动目标是否与已应用推理路由一致。
- 前端 `EaiBoxPanel.vue` 同时展示 bridge、speech 两项服务真实运行/启用状态，并以 saved 推理位置而非未应用草稿判断当前单活服务是否匹配 Agent 的已应用路由；下拉草稿变化不会伪装成已经接入 Agent。
- `GET/POST /api/speech/env`：读写 PC 根 `.env` 的 `AUBO_SPEECH_WAKEUP_ENGINE`（选项 `azure` / `kws`；`kws` = sherpa-onnx 中文关键词检测），就绪口径与语音服务 `/health` 一致（见 `gui/ops/speech_env.py`）。`POST` 现在同时把 `AUBO_SPEECH_WAKEUP_ENGINE` 写进 `deploy/linux/speech_dist/.env`，PC 与盒子端推理包配置同源；响应含 `box_env_synced=true` 与提示 `msg`（盒子端推理需重新部署或重启盒子语音服务后生效）。`GET/POST /api/eai_box/speech_env`：直接读写 `deploy/linux/speech_dist/.env`（白名单键见 `gui/ops/speech_box_env.py`）。
- 前端 `frontend/src/api.js` 与 `SpeechServicePanel.vue`（推理位置选择器）、`EaiBoxPanel.vue`（部署目标/强制重传模型）严格对应上述端点；i18n 键在 `locales/*.json` 的 `speechServicePanel` / `eaiBoxPanel` 下。
- 实现登记处（issue #410，契约不变）：HTTP 语音服务端点唯一权威定义在 `speech/endpoints.py::SpeechEndpoints`；`/health` 就绪探针唯一实现在 `speech/health_probe.py`（health.py 的 WS 优先捷径保留）；推理位置切换事务编排在 `gui/ops/speech_location.py::InferenceLocationSwitcher`（探测→patch→commit→启停→结构化结果），`api/speech.py::inference_location_update` 只做参数校验与错误码翻译。

### 运动配置 REST 契约

- `GET /api/motion/configuration`：返回 `revision`、五档 ID 列表 `profiles`、完整 `assignments`，以及 36 项 `actions`。动作项字段为 `id`、`flow`、`label`、`default_profile`、`recommended_max`、`risk_level`、`over_recommended`、`override_confirmed`。
- `PUT /api/motion/configuration`：请求必须提交 `expected_revision`、完整 `assignments` 和 `confirmations`；每项确认绑定 `action_id`、`selected_profile`、`recommended_max` 三元组。成功返回与 GET 相同的 configuration view。
- revision 冲突返回 HTTP 409，`detail={"reason":"revision_conflict","current_revision":...}`；缺少超档确认返回 HTTP 409，`detail={"reason":"override_confirmation_required","risks":[{"action_id","label","selected_profile","recommended_max"}]}`；其他 `MotionConfigurationError` 返回 HTTP 400，禁止部分保存。
- `GET /api/motion/profiles` 实时查询 Lua。成功返回 `{"available":true,"profiles":[{"id","joint_velocity","joint_acceleration","end_velocity","end_acceleration"}]}`；查询、连接、I/O 或超时失败仍返回 HTTP 200，body 为 `{"available":false,"profiles":[],"message":"无法读取机器人运动档案"}`。该失败不阻断本地 configuration 的读取或保存。
- `frontend/src/api.js` 严格一一对应三条端点：`getMotionConfiguration()` → GET configuration，`updateMotionConfiguration(expectedRevision, assignments, confirmations)` → PUT configuration，`getMotionProfiles()` → GET profiles。
- `/motion` 由 `MotionConfigurationView.vue` 提供：以完整 assignments 创建本地草稿，按六类流程展示 36 项动作；Lua 五档四参数表只读展示。页面支持保存和放弃本地更改。
- 保存发现超档时，一个弹窗集中列出全部风险，确认后提交 `(action_id, selected_profile, recommended_max)` 三元组。revision 409 只提示当前 revision 并保留本地草稿，不自动合并或覆盖；用户明确确认重新加载后才用服务端配置替换草稿。
- configuration 与 profiles 分别捕获加载错误；Lua profiles 不可读取时显示不可用状态，不阻断本地 configuration 的展示、编辑和保存。
- 已通过 mock API 浏览器验证桌面端六组 36 项无页面横向溢出、移动端表格内部滚动、超档确认三元组提交、revision 409 草稿保留，以及 profiles 不可用时完整配置仍可编辑；对应 REST 与 `api.js` 静态契约测试为 9 passed、6 warnings。

### 点位与观测站位 REST 契约（issue #550）

- `GET /api/waypoints`：返回全部点位字典，每个点位在响应层标注 `builtin`（内设模板点位标记，前端据此渲染「清除示教」/「删除」按钮），不改存储 schema。
- `POST /api/waypoints/clear`：请求 `{name}`；内设点位坐标清零回到未示教占位（note/pinned 保留），成功触发 `waypoint.update` 推送；非内设点位返回 HTTP 400（提示请直接删除）。
- `DELETE /api/waypoints/{name}`：前置守卫——被任务二观测站位配置引用的子点位返回 HTTP 400（提示先在观测站位分组中移除）；内设点位删除返回 400。
- `GET /api/observation-stations`：返回 `{"areas": [{"key", "label", "main": {"waypoint", "note", "taught"}, "sub_stations": [{"name", "note", "taught", "pinned"}]}]}`。`taught` 口径与点位搜索一致（位姿存在且四元数范数 ≥0.5）；`label` 为区展示名（source→物块区，target→托盘区）。
- `POST /api/observation-stations/sub`：请求 `{area}`（`source`/`target`，否则 400）。后端自动命名 `{area}_sub_{n}` 并建点位，返回 `{"ok", "name", "note"}`，触发 `waypoint.update` 推送。
- `DELETE /api/observation-stations/sub/{name}`：移除子点位配置及其点位；不存在返回 404，返回 `{"ok": true}`。
- `frontend/src/api.js` 严格对应：`getObservationStations()` / `addSubStation(area)` / `removeSubStation(name)` / `clearWaypoint(name)`；`CalibrationView.vue` 在「拍照区」与「其他点位」之间新增「任务二观测站位」分组（每区可展开/收起，展开为页面级 v-if 实现），主观察位仅状态展示，子点位行复用前往/示教保存/改名/删除操作；内设点位与拍照区只显示「清除示教」不显示「删除」，子点位名从「其他点位」组排除。拍照区**没有 per-zone 标定状态列**（issue #631：#590 全局相机模型后已删，标定状态只在多高度标定页展示；`/api/zones` 的 `needs_calibration` 仍保留，供颜色标定页筛选用）。

## 构建 / 运行

- 后端：仓库根 `embodied-agent serve`（`cli.py::serve`），组装 FastAPI + Socket.IO，挂 `frontend/dist/` 为静态站，监听 `web_port`（默认 8080）。
- **前端是构建产物生效**：改 `frontend/src/` 后必须 `cd frontend && npm run build` 才会出现在 8080 页面；**dist 已入库**（issue #631），重建后必须把 `frontend/dist/` 随前端变更**同 PR 提交**，否则其他机器拉代码后页面仍是旧版。
- 前端热开发：`cd frontend && npm run dev`（vite 5173 端口，`vite.config.js` 已配 `/api` 与 `/socket.io` 代理到 8080）。
- 前端测试：`cd frontend && npm test`（Vitest，运行 `frontend/tests/`）；开发中可用 `npm run test:watch`。
- 前端变更的合并门槛同时包含 `npm test` 与 `npm run build`；测试不连接真实后端、Socket、机器人、视觉设备或图片目录。
- 前端测试集中放在 `frontend/tests/`，按 `unit/`、`components/`、`views/`、`fixtures/`、`helpers/` 分层；生产目录 `frontend/src/` 不放测试文件。首期不设覆盖率硬门槛，不引入浏览器 E2E。
- 运动配置页面：导航入口和路由均为 `/motion`，实现位于 `frontend/src/views/MotionConfigurationView.vue`；中英文文案分别在 `locales/zh.json` / `en.json` 的 `motionConfig` 下。

## 注意事项

- `frontend/dist/` 是构建产物，**禁止手改**（已入库，只能由 `npm run build` 生成，前端变更同 PR 提交）；`frontend/node_modules/` 同理禁止手改（gitignore 忽略）。
- 依赖注入在 `cli.py::serve`：`GuiServer` 经 `set_orchestrator()` 回接 `AgentOrchestrator`（避免循环依赖）；routes 只能走 `GuiServer` 的 Facade 方法，不穿透私有字段。
- `create_router(gui, config, calibration=None, *, camera_model_store, robot=None, image_dir=None, detection=None, motion=None, placement_correction=None, placement_compensation=None, verticality=None)`：生产由 `cli.py::serve` 注入共享 `DetectionService`、`MotionManager`、`PlacementCorrectionService`、`PlacementCompensationService` 与 `VerticalityCalibrationService`；`camera_model_store`（CameraModelStore 全局相机模型存储，#590）必填注入——生产为组合根唯一实例（issue #401），路由层不自建存储、不挂变更回调（写入通知经 store 订阅者列表，订阅注册集中在组合根 `register_camera_model_subscribers`）；未注入 `detection` 时现场创建供测试/独立使用。
- **运动边界**：Homography 扫点服务从 `create_router(..., motion=...)` 接收共享 `MotionManager`，会话开始时创建 `HomographyMotion`；放置校正服务由组合根注入同一 manager，并从 `start` 到 `confirm`/`cancel` 持有同一 `PlacementMotion`；`/api/debug/arm/*` 的移动、点动与回原点分别走逐请求创建的 `ManualMotion` / `RecoveryMotion`。`/api/debug/arm/*` 写端点（jog/goto/save/home/grip/release/light/goto_pose/command）经 `RobotOperationGate` 独占锁与 Agent 任务/标定等流程互斥，被占用时返回 409；只读/纯配置端点（GET /pose、GET /status、GET/POST /limits）不占锁，前端 250ms 串行轮询不受锁影响。GUI 路由与标定服务不得直接调用 RobotService 的运动方法；位姿读取、探活、吸盘和光源 I/O 不属于运动动作。
- **放置自动补偿校正（issue #265 / #272 / #328）**：独立于六自由度校正的功能，`/placement-compensation` 页面人工启动。生产经验由独立块-框相对角 yaw 递推与一个跨托盘共享的工具朝向系 `forward/left` 推压向量组成；旧按托盘世界系 XY 不再进入热路。合成顺序为 `T_raw → ΔT_mean → 世界 yaw → 工具推压 XY`，生产组合根通过 `correction_snapshot(tray_key)` 一次读取不可变快照。REST 与 `frontend/src/api.js` 严格对应：`GET /api/placement-compensation`、`GET /api/placement-compensation/precheck`、`POST /api/placement-compensation/session/{start|confirm-reset|cancel|resolve-recovery|dismiss}`、`PUT /api/placement-compensation/layers`（请求体可选 `xy_active` / `yaw_active` 通道开关）、`POST /api/placement-compensation/experience/reset`。会话模式：learn（每块复检递推更新 yaw 与工具推压）/ verify（冻结经验，逐块 <0.4mm 且均值 <0.3mm 验收）；一轮=6 块随机错排映射全放，轮间人工摆回；yaw 学习口径 = 块-框相对角（复检块角 − 放前现测托盘框角），搬运旋转仅诊断（issue #268）；安全放置 yaw = 板真实转角的 `wrap90` 折叠，工具 XY 按最终实际法兰朝向转换（issue #272/#328）。状态视图的 `tool_push_mm` 是具名对象 `{forward_mm, left_mm}`；经验 schema v7（v6 缺省补全幅值门字段无损平移，ADR 0020），v1-v3 旧反馈自动备份清空，v4 旧 XY 不迁移但保留板位姿事实，v5 双层 yaw 按 4θ 圆均值合并迁移（ADR 0013）。会话严格守卫：同色多候选歧义即失败、托盘位置相对会话首测建档超容差先触发会话内自动板跟随几何裁决（ADR 0013），裁决失败才判样本失败；框角相对上轮跳变超阈值判检测伪影或板动，先走会话内板跟随裁决；几何疑似样本（框角疑似，或本块周期内发生过板跟随）yaw/XY 整体拒学（ADR 0020，取代旧"拒学 yaw、XY 照学"降级语义），增量仅落盘作证据。样本 `yaw_status` 新增 `skipped_board_follow`；前端文案键 `yawSkippedFollow`（"拒学（板动跟随轮）"/"Not learned (board-follow sample)"）、`yawSkippedGuard` 改为"拒学（框角伪影或板动）"/"Not learned (frame artifact or board move)"、`statusRejected` 改为"超闸门阈值"/"Rejected (gate)"；`sampleStatus` 守卫类状态优先于通用拒收展示。`set_layers` / `reset_experience` 写结构化审计日志。
- **放置校正独立流程**：旧固定偏移校核服务与原面板已退役；现场在 `/placement-correction` 页面完成“自动抓取并贴近托盘 → 键盘六轴点动 → 确认样本”。可创建任意数量样本，逐条启用/停用，当前补偿由所有有效且启用的样本平均得到；异常样本仍直接生效，仅提示警告，可逐条启用/停用。主要接口严格对应 `frontend/src/api.js`：`GET /api/placement-correction`、`PUT /api/placement-correction/settings`、`POST /api/placement-correction/session/{start|jog|confirm|cancel|continue|end}`、`POST /api/placement-correction/samples/{sample_id}/activation`、`DELETE /api/placement-correction/samples/{sample_id}`。
- **吸盘垂直度/工具刚体标定（issue #268 / #254 / #291）**：流程在颜色标定之后、N 点标定之前。`/verticality` 页面分两阶段：1) ΔR 阶段——操作工吸块提到安全高度后点动 roll/pitch/yaw（仅旋转，相对起始姿态 45° 硬边界）至块底面与台面平行，确认后解算 ΔR = R_nom(rz_确认)⁻¹·R_jog 并落盘 `runtime_config/calibration/verticality/correction.json`；2) 尖点标定阶段（可选，issue #291）——ΔR 确认后放块，以 ≥3 个不同姿态压同一固定尖点，零自动运动，一切移动都是用户逐次确认的离散点动（x/y/z 平移步长 0.5/1/2/5/10mm + roll/pitch/yaw 旋转，45° 会话硬边界），解算法兰系杯尖向量 t̄ 并落盘 `tool_tip.json`。两阶段确认均触发失效链（六自由度样本与补偿经验按指纹自动作废，t̄ 已并入 fingerprint）。REST 与 `frontend/src/api.js` 严格对应：`GET /api/verticality`（状态新增 `tool_tip`、`tip_press_count`、`tip_translation_steps_mm`、`current_pose_xyz_mm`，原有 `stage`、`calibrated`、`correction_angle_deg`、`boundary_remaining_deg`、`rotation_steps_deg` 等）；`POST /api/verticality/session/start`（`{scene_confirmed}`）；`POST /api/verticality/session/jog`（`{axis, direction, rotation_step_deg}`，`axis ∈ {roll,pitch,yaw}`）；`POST /api/verticality/session/confirm`；`POST /api/verticality/session/cancel`；`POST /api/verticality/session/end`；`POST /api/verticality/session/resolve-recovery`；新增 `POST /api/verticality/session/tip/start`（`{scene_confirmed}`）、`/tip/jog`（`{axis, direction, translation_step_mm, rotation_step_deg}`，`axis ∈ {x,y,z,roll,pitch,yaw}`）、`/tip/press`、`/tip/confirm`、`/tip/undo`（撤销上一次压点，仅尖点标定阶段，空压点 400）；数据删除端点（issue #647）：`DELETE /api/verticality/correction`、`DELETE /api/verticality/tool-tip`，均带查询参数 `?confirmed=true` 服务端二次确认（不带则 409 `confirmation_required`，对齐放置校正删样本惯例），仅会话空闲/完成态可用（进行中 409 `session_active`），未标定幂等。`VerticalityView.vue` 在 `complete` 阶段显示「进入尖点标定」（需勾选已释放物块），`tip_calibration` 阶段面板提供平移/旋转点动、当前 XYZ/RPY、记录压点计数与撤销、解算保存与取消，idle 态显示 t̄ 状态与「删除垂直度校正」（`calibrated` 时）/「删除工具尖点」（`tool_tip` 非空时）两个二次确认的危险操作按钮（确认后携 `?confirmed=true` 调用）。热路径读取服务内存快照 `current_correction()` / `current_tool_tip()`，不读盘。
- **颜色标定依赖**：`/api/calibration/color/*` 路由直接使用组合根注入的共享 `DetectionService` 读取 `ColorProfileStore` 并执行 `find_candidates`；拍照与标定写入后的后端热更新仍通过 VisionService 的 `capture_task_card` / `reload_calibration` 完成，是否允许颜色标定由 `VisionService.color_calibration_available()` 按当前实际接线检查。路由不再从 VisionService 取出具体 OpenCV 后端，既有 REST 路径、请求体与响应字段保持不变。
- **标定观察位保存软警告（issue #632）**：`POST /api/zones/save` 对标定观察位（`CALIB_ZONE_KEYS` = source/target_area_obs）在响应中新增 `warning` 字段（`str | null`，其余点位恒 null）——anchor 高度未知，按估计值（`camera_model.json` 平面存档槽底 + 块边长，缺档退观察位下方 0.35m）走与 anchor 硬闸同一可达性判定纯函数（`calibration/sweep_reachability.py`），措辞保持「可能/仅供参考」；前端 `CalibrationView.vue` 的 `onSaveZone` 以 toast 展示。
- 标定扫点 `POST /api/calibration/homography/sweep` 统一走 `DetectionService.detect`。OpenCV 模式使用 `PROFILE_THEN_DEFAULT`：观察位存在该颜色档案时只使用档案，档案空检直接把该点标为 `skipped`，并引导到颜色标定页重采该观察位、该颜色的样本；只有颜色档案缺失时才允许使用默认颜色阈值。VM 模式使用 `DEFAULT_ONLY`。扫点响应与日志的 `color_profile` 在此流程中为 `calibrated` 或 `default`，不再执行 `UNION` 重试、不产生 `fallback`。#590 会话流程（全部在托盘上完成，全场唯一一次触摸）：`start`（waypoint + table_waypoint + color + grid_step_mm + shape，锚定预备确认）→ `anchor`（吸盘抵住槽内标定块顶面按确认，GETPOSE 记录接触高度，臂自动回观察位）→ `sweep` 按全局点序逐点自动扫三档（标准/+5cm/+10cm，档距 `camera_tier_raises_m` 可配，步距按距离比例放大）→ `review` 复核（可剔除误识别点/重扫失败点）→ `finish`（跨档结构化 DLT + 畸变自标定 + 拿走块拍六槽联合估槽底 Z + 块高 = 块顶触摸 Z − 槽底 Z）→ 操作员把标定块挪到源区台面后 `table`（拍一张算台面 Z = 块顶照片 Z − 块高，发布模型 + 平面存档到 CameraModelStore、热更新后端）。store 实例经 `create_router(camera_model_store=...)` 注入（路由层不自建存储、不挂变更回调）；「写入即通知」由 store 订阅者列表承担，vision 热更新与 placement_correction/placement_compensation 刷新的订阅注册全部在 cli 组合根（issue #401）。形状由 `GridShape` 注册表管理，当前支持 `grid3x3`、`ring8`、`cross5`、`grid4x4`，`GET /api/calibration/homography/shapes` 返回可选项。anchor 阶段要求当前 Z 比观察位至少低 `anchor_min_drop_m`；anchor 确认后执行扫点可达性硬闸（issue #632）：全部档位 × 网格点逐点判定是否超出 AUBO-i5 工作半径（0.8865m − 10mm 余量，常量 `robot_protocol.limits`），越界即报错（附最大可用步长）且 phase 停在 anchor——重示教观察位后直接重新 anchor 即可，无需取消会话；finish 在 confirmed 比例低于 `sweep_min_confirmed_ratio`、重投影/跨档一致性偏大等情况下返回 warnings（不阻断，可救场）。`POST /api/calibration/homography/cancel` 可从会话进行态取消；若单点扫点正在执行，会等待该原子操作完成后丢弃未发布会话，并释放 `RobotOperationGate`，前端以 `cancelRequested` 阻止继续发送下一点。
> **机制演进（#590，2026-08-20）**：多高度按用途分层整体退役（targets/layers/默认层管理端点全部下线），由单一全局相机模型 + 平面存档（槽底/台面接触高度）替代。下段已按 #590 重写。

- **全局相机模型 REST 面（#590）**：
  - `GET /api/calibration/homography/status`：返回全局模型状态（`calibrated`、质量指标、平面存档、指纹）；zones 兼容视图保留给前端下拉。
  - `DELETE /api/calibration/homography/model`：整体删除模型（旧补偿经验/放置样本按指纹链自动失效）。
  - 会话端点：`GET /api/calibration/homography/session`、`POST .../start|anchor|sweep|exclude|finish|table|cancel`（见上文会话流程）。
  - 前端：`frontend/src/api.js` 的 `homographyStart` 携带 waypoint/table_waypoint/color/grid_step_mm/shape/force，新增 `homographyTable`（台面帧）与 `homographyDeleteModel`（删模型）；`HomographyView.vue` 为三档扫点进度 + finish→table 引导流，层列表/用途下拉已随分层体系退役。
- 日志三源格式与文件名前缀见 `log_reader.py` 头注；改格式需同步它。
- `AppConfig.to_groups()`「运动参数」分组已暴露 `release_settle_s` / `grip_settle_s`（issue #193），设置页可改、`POST /api/config` 保存即热更新（`RobotService` 每次调用实时读 `config`）；前端标签含"勿置 0"提示，置 0 会重新引入 #162 带块上移风险，见 `docs/adr/0002-suction-settle-python-configurable.md`。
- 路由实例每次 `routes.py::create_router()` 新建（由 `api/router.py` 组合，防测试间闭包残留），勿改回模块级共享实例；领域 adapter 只注册本域端点，不改变公开方法、路径、请求体或响应字段。
- 机械臂移动面板为共享组件 `frontend/src/components/ArmMovePanel.vue`（原 `ArmDebugPanel.vue`）：`compact` prop 控制模式——精简模式（`compact=true`，位姿/滑块/jog/点位快捷前往/拍照预览，不再显示键盘说明折叠块）嵌入 `/calibration`、`/homography`、`/color-calibration` 三个标定页顶部，全量模式在 `/debug`。两种模式都从 `GET /api/waypoints` 加载全部内置与自定义点位，按 `pinned=true` 优先排序并可直接前往；点位与校核页还可为任意点位切换置顶。置顶接口为 `POST /api/waypoints/pin`（请求体 `{name, pinned}`），`frontend/src/api.js` 以 `pinWaypoint` 对应；`GET /api/waypoints` 与 `GET /api/zones` 返回 `pinned` 字段。拍照预览是独立自包含组件 `ArmSnapshot.vue`（面板内嵌：compact 模式放右栏，全量模式放左栏底部；320x200 固定容器 + 点击全屏放大）。键盘 jog 仍有焦点保护：焦点在 input/textarea/select/contentEditable 上时按键不触发。预览拍照走 `POST /api/camera/snapshot` → `VisionService.capture_preview()`：jpeg/jpg 跟随源文件，先完整复制到目标目录内的临时文件，再原子替换固定名 `_preview.<扩展名>`，避免浏览器读到覆盖中的半截 JPEG；固定文件名、对外 API、删除 VM 原文件防堆积的语义均不变。失败返回空，路由转 502；`/api/images` 列表排除 `_` 前缀内部文件、jpeg/jpg 都收。
