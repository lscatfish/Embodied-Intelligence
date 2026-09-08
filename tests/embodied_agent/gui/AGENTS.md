# tests/embodied_agent/gui/ — Web GUI REST 路由与前端契约测试

两类文件：REST 路由测试（TestClient 进程内，app/TestClient 装配走 conftest 共享 fixture，请求体一律经 payloads 工厂）与 `*_frontend_contract.py`（读 `src/embodied_agent/gui/frontend/` 源码文本断言前后端一致，锁 API 路径/字段/事件名对应）。

## 文件词典

- `__init__.py` — 测试包标记。
- `conftest.py` — app/TestClient 共享装配单点：`config`/`gui`/`app`/`client` fixture（FastAPI + GuiServer + ConfigCommitter(mock) 全栈，与生产 cli 装配同构）+ `make_app`（create_router 全量装配工厂）/`make_client`（单子路由模板工厂）。
- `frontend_text_testkit.py` — 前端契约测试源码文本匹配助手（issue #1841，单一实现）：`normalized`/`contains_normalized` 把源码与锚点归一化空白（连续空白折叠单空格）后再子串匹配，跨行/缩进敏感的源码文本断言一律经此，防 prettier 重排误红。
- `payloads.py` — gui 测试请求体单一事实源：每端点族一个工厂函数（核心语义参数 + `**overrides`），实例化生产 Pydantic 请求模型并 `model_dump()`，字段名与默认值由生产模型单点拥有；路由测试 HTTP 请求体一律经此产出，不手写 dict。
- `test_camera_snapshot.py` — 预览拍照 endpoint 与 `VisionService.capture_preview`：纯预览不触发标定流程、固定文件名覆盖写、删 VM 原文件防堆积。
- `test_env_file_store.py` — `EnvFileStore` 白名单式 .env 读写服务单测（read 解析/validate 校验/update 保留式编辑/模板补建）；两现场实例的行为锁在 deploy 与本目录 test_speech_box_deploy，此处不重复。
- `test_health_monitor.py` — `SystemHealthMonitor` 公开接口：描述符表装配探活、失败防抖与首发恢复、并发共享一轮探活、EAI_BOX 被动心跳、看门狗启停幂等、状态迁移只在确认后记日志、观察者失败不破坏刷新。
- `test_homography_frontend_contract.py` — 相机模型标定前端契约：取消键终止会话、通用序列步骤端点、jog、plane 标定、宽扫、调试面板退役、无检出清 overlay。
- `test_homography_intrinsics_routes.py` — 有效焦距估计 REST 接缝（issue #1811）：GET status 诊断三态（estimated / not_estimated 旧档 / null 未标定）、{model, zones} 包装含诊断、前端消费契约（HomographyView 渲染 intrinsics_estimate、设置表单移除 camera_focal_px）。
- `test_image_etag.py` — 图片端点 ETag 条件请求：缓存正确性走 HTTP 语义（304/变更失效），不依赖文件名唯一性。
- `test_image_preview_frontend_contract.py` — 首页任务图片预览前端布局契约：桌面/移动历史滚动边界、活动条跨度、错误态清除、检测框共享画布助手。
- `test_inference_location.py` — 推理位置切换与盒子端部署 REST：GET/POST `/speech/inference-location`（前置校验/生命周期跟随/热更新）、盒子模式 `/speech/status`、`/eai_box/deploy` 按 package 分派、启动互斥。
- `test_inference_location_frontend_contract.py` — 推理位置前端契约：App 单一 draft 跨路由共享、双运行时服务状态展示、各下拉只读父 draft 仅 Apply 调 API。
- `test_log_heartbeat.py` — 心跳日志降级：hb alive/pc hb alive → debug（文件保留、Web 默认隐藏）；watchdog 告警等 warning/error 不降级、原样上浮。
- `test_log_ingest_timestamp.py` — 盒子日志 ingest：盒子墙钟不可信，PC 侧接收时统一打 PC 时间戳且保持单调序。
- `test_log_viewer.py` — 日志查看器后端：agent/speech/eai_box 行归一化与级别推断、历史读取、文件 tail 与前缀分类、ingest 消息解析、坏行文本兜底。
- `test_log_visibility.py` — `VisibilityPolicy` Web 可见性裁决：debug 隐藏、info 首现 + 窗口内去重、error/warning 直通、不同 action 与无 module 不去重。
- `test_motion_configuration_routes.py` — 运动配置 REST 契约：真实配置仓库仅替换机器人查询边界；完整目录返回、草稿保存与 revision 冲突 409、超推荐需显式确认、不完整草稿拒存、Lua profiles 透传、前端 API 文件对齐。
- `test_motion_control_routes.py` — 统一运动控制端点 `/api/motion/*`：真实 GuiServer + mock motion manager/会话服务，锁端点分派、错误翻译与会话 jog 派发（会话业务行为在 calibration 侧锁）。
- `test_placement_compensation_routes.py` — 放置自动补偿 REST adapter 路由（stub 服务注入）：状态/启动/确认/重置/取消/恢复、经验分层、会话错误 → HTTP 状态码映射。
- `test_precheck.py` — 预检真实探活：机器人 GETPOSE 往返、视觉非法命令探活、三项并发。
- `test_route_contract.py` — GUI REST 路由公开 interface 契约：create_router 全量路由集合不缩水、已退役颜色识别路由不复活。
- `test_routes.py` — GUI 主路由：`/api/status`、`/api/config`、点位 CRUD/观测站位、`/api/text_command`、calib/detect 参数、zones、任务图片预览端点。
- `test_service_status.py` — 服务状态条聚合：五项服务探活聚合、EAI_BOX 被动心跳、短缓存与防抖、单探活失败隔离、路由层与变更推送。
- `test_session_motion_frontend_contract.py` — 会话点动前端契约：verticality 内嵌 jog 排退役、ArmMovePanel 会话接管、轴限制词表与后端会话守卫对齐、旧旁路 jog API 删除、校正页退役锁定（issue #594）。
- `test_speech_box_deploy.py` — 盒子端推理部署：模型 manifest 增量同步（fake paramiko）+ speech 盒子端 env 读写 + `SpeechBoxDeployer` 经路由行为。
- `test_speech_env.py` — 根 .env 唤醒引擎（AUBO_SPEECH_WAKEUP_ENGINE）读写：缺省/非法回退、替换/追加/缺失建文件/拒非法值。
- `test_speech_location_switch.py` — 推理位置切换事务服务对象单测（脱离 HTTP）：盒子未就绪不动配置、先 commit 后 stop（stop 失败无害）、PC 先 start 后 commit（失败配置不动）、URL 由注入端点单点派生。
- `test_static_files.py` — 静态前端托管契约：固定名构建产物靠 no-cache 响应头做缓存破坏。
- `test_step_payload.py` — 通用步骤载荷校验 helper：四会话 step prepare/confirm 共用的畸形载荷 400 类型层单源（词表/类型/未知字段/detail 形态）。
- `test_task_image_presentation.py` — 首页任务图片展示会话：旧记录替换与内部路径隐藏、同拍更新、检测证据颜色继承、任务活动投影、步数/跳过/失败语义。
- `test_tool_routes.py` — 吸盘工具标定 REST 接缝（issue #735：杯尖双触从相机标定序列拆出为独立工具标定会话）：通用步骤端点 `/tool/session/step/{step_id}/...` 与旁路 start/cancel/end/delete 的 HTTP 映射 + 错误码转换；会话业务语义在 calibration 侧 test_tool_session.py 锁定，此处只锁路由适配层；几何常量与 I/O 替身跨目录复用 calibration_session_testkit。
- `test_verticality_routes.py` — 吸盘垂直度标定 REST：删除已落盘校正端点（确认要求、会话中 409、视图字段排除）；几何替身跨目录复用 calibration 侧 testkit_verticality。
- `test_waypoint_frontend_contract.py` — 移动面板前往点位与点位置顶前端契约。
- `test_waypoint_zones.py` — 点位统一路由：zones label 取自 note、点位改名/置顶、detect 新参（layer 参数已退役）。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
