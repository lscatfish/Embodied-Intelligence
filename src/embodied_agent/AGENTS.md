# src/embodied_agent/ — Agent 主控源码

产品源码根（hatchling 构建，入口 `embodied_agent:cli`；包 `__init__.py` 导出 `cli`）。

## 顶层文件地图（无独立子目录文档的文件）

- `cli.py` — Click 命令入口 `embodied-agent`（子命令：`serve`、`speech pc`/`speech eai-bridge`、`debug vm`）；组合根：装配全部服务、`runtime_config_items()`、进程默认日志 sink 与 debug 路由注入；`serve` 收到退出信号后先关闭健康监控与外设资源，再等 Uvicorn 活动请求退出（`_serve_with_exit_cleanup`）
- `config.py` — 统一配置层 `AppConfig`（BaseSettings，.env 加载：IP/端口/阈值/运动参数集中管理）；`save()` 落盘必须走 `env_edit.update_env`；`ai_card_mode`（upright/quadrant）与 `ai_thinking_disabled` 为部署级字段（构造期注入 AIClient，GUI 不编辑，config_committer 归 _RESTART）；双端点对冲五字段（`ai_hedge_enabled`/`ai_secondary_base_url`/`ai_secondary_model`/`ai_secondary_api_key`/`ai_hedge_delay_s`）同为部署级 _RESTART
- `config_committer.py` — `ConfigCommitter`：.env 更新唯一拥有者（REST/debug 只提交 patch）；`commit(patch)` = 验证→diff→按分类 appliers 热应用→全成才提交（先换内存再落盘），需重启字段显式列入 `ConfigCommitResult.restart_required`（issue #309）
- `runtime_config.py` — 现场配置目录 `runtime_config/` 初始化与完整性校验：缺失补默认并警告、损坏抛 `RuntimeConfigError`。**现场配置项 = 可插拔条目（插拔规范 §4 注册表，#813）**：`RuntimeConfigItem` 契约（key/kind/create_default/validate，`create_default=None`=只校验不补建），六个领域配置项描述符由各 owner 模块导出、组合根 `cli.runtime_config_items()` 装配，`prepare_runtime_config(*, root, items)` 零领域 import；依赖方向守护见 tests/embodied_agent/agent/test_runtime_config.py
- `atomic_io.py` — 共享原子写：`write_json`/`write_text_atomic`/`write_json_verified`（临时文件+fsync+原子替换+可选写后校验）；会话恢复 marker 三件套（`write_session_marker`/`read_session_marker`/`clear_session_marker`，带 schema_version，版本不匹配按 `discard_stale` 二语义：删文件或抛错）；跨模块原子写与 marker 一律复用它，不得各抄一份
- `env_edit.py` — `.env` 保留式编辑共享函数 `update_env`（大小写不敏感、替换保留原行写法、缺失键追加、尾换行保证）；`config.py::AppConfig.save` 与 `gui/ops/env_file.py`、`gui/ops/speech/env.py` 一律调用它，不得各抄一份编辑算法
- `health.py` — `SystemHealthMonitor`：robot/vision/speech/eai_box/ai 健康快照、single-flight 探活与连续失败阈值防抖、`health.transition` 状态变化日志；探活入口经描述符注入（issue #398/#814）：`ProbeDescriptor`（evidence_source + 探活 callable + 可选 close 钩子），组合根注入 robot/vision/speech/ai 四项描述符，eai_box 走被动心跳；**新增服务 = `SERVICE_ORDER` 一行 + 组合根登记一个描述符**；`SERVICE_ORDER`/`SERVICE_LABELS` 是服务名单唯一来源，看门狗启停归组合根（issue #322）；speech 两段式探活整体在 `speech/client/health_probe.py::make_speech_probe` 适配器
- `logging_utils.py` — `@logged` 装饰器（仅 async 方法）：方法级调用/结果/耗时/异常日志；业务方法默认 `info`（Web 可见），wire 级收发用 `level="debug"`（只进 `.log` 文件，Web 默认隐藏），异常自动 `{method}_error`（error，Web 必上浮）；`self._logger` 为 None 时回退进程默认 sink（组合根 `set_default_sink` 注入），未配置默认 sink 时 no-op。**对象摘要 = `__log_summary__` 显式协议（issue #1822）**：类型自行实现 `__log_summary__()` 即得专属稳定日志摘要（位姿坐标+四元数、目标/视觉物体坐标+角度），未实现回退 repr 截断；不得靠属性名猜类型（曾与 OriginReference 字段撞车）。motion/flows 执行日志例外，见 [`motion/AGENTS.md`](motion/AGENTS.md)
- `net/tcp_line_client.py` — `TcpLineClient` 行分隔 TCP 基类（RobotClient（`robot/client.py`，LF）/VmClient（`vision/vm/client.py`，CRLF）共用）：锁内惰性重连+探活+连接/事务失败冷却+终止型 close；deadline 覆盖排队/建连/写/读全链路；显式状态机 COOLDOWN→（过期后首连）HALF_OPEN→READY，冷却期内快速失败。**公开契约**：`open`/`send_command`/`reset_cooldown`/`connect_blocked_reason`/`probe`/`disconnect`/`close` + 只读属性 `state`/`is_connected`/`command_busy`/`consecutive_comm_failures`/`host`/`port`/`timeout`；子类覆盖 `DELIMITER`/`probe_command`/`probe_ok`/`parse_response`；调参经构造注入；测试只锁公开面，不读写私有状态（issue #774）
- `net/connection_lifecycle.py` — `ConnectionLifecycle` 连接生命周期值对象（纯状态无 I/O，issue #776）：冷却/单飞/在途建连任务/连接代次/终止关闭/连续通信失败计数/显式状态机的唯一存放处；迁移经命名方法（`begin_connect`/`connect_failed`/`invalidate_connection` 等），快速失败判定 `blocked_reason` 与探活捷径 `probe_shortcut` 为纯谓词
- `net/http.py` — HTTP 客户端工厂：`shared_ssl_context()`（lru_cache 共享一份 certifi 验证 SSLContext）+ `new_async_client()`/`new_client()`；所有 httpx/openai SDK client 构造点一律走工厂（issue #355）
- `net/speech_endpoints.py` — `SpeechEndpoints` 值对象（issue #410/#815）：HTTP 语音服务端点唯一权威定义（`port`/`pc_url`/`box_url(ip)`/`url_for_location`）；端口数字唯一字面来源 `SPEECH_HTTP_PORT`（9765），PC 主机单源 `PC_SPEECH_HOST`；9000 WS 事件端口、8081 日志 ingest 端口是不同概念，不在此
- `ai/client.py` — `AIClient`（AsyncOpenAI，意图/场景/装配解析）；任务卡识别按 `card_mode` 分流方向处理：`upright`=倒置检测+180°转正+单图（本地小模型），`quadrant`=四旋转同图一次直读（云端强模型，`_quadrant_parts` 内存编码 4 份）；`thinking_disabled` 统一注入 chat 请求（deepseek-flash 默认开思考，LM Studio 忽略该参数）；`parse_assembly_json` 为装配解析唯一公开入口（issue #1809 扁平四字段契约，解析拆模块级纯函数）
- `ai/hedge.py` — `HedgedAIClient` 双端点延迟对冲客户端（组成两个 AIClient，公开面一致，业务经 `agent/protocols.py::AIProtocol` 无感替换）：主端点先发，hedge 时限无应答或快败补发备端点，先成功者胜、落选取消；`model_name` 跟随胜者（证据真实性）；`apply_config` 只同步标量到备端点（身份部署级冻结）；组合根按 `ai_hedge_enabled` 装配，默认关闭=单端点行为
- `ai/models.py` — `IntentResult`/`SceneResult`/`AssemblyTask`（frozen 四字段+raw_seq）/`UnresolvedAssemblyStep`/`AssemblyResult`（card_total + 派生 executable/unresolved_total）数据类
- `ai/prompts.py` — Prompt 模板集中管理
- `debug/` — 模块级调试 REST API（`/api/debug/*`，机械臂手动调试，独立于业务路由）；`router.py::create_debug_router` 由组合根（`cli.py`）窄参数注入 motion_hub/waypoints/commit_config/context_provider，不 import gui、不穿透私有成员（issue #679）

## 子模块文档索引

> src 顶层包索引见 [`../AGENTS.md`](../AGENTS.md)。

| 子目录 | 定位 | 文档 |
|--------|------|------|
| `agent/` | 薄状态机编排 + 任务对象（事件 → judge_intent → 任务对象 → 可取消 Task） | [`agent/AGENTS.md`](agent/AGENTS.md) |
| `robot/` | 机械臂 async TCP 客户端与抓放服务、位姿合成 | [`robot/AGENTS.md`](robot/AGENTS.md) |
| `vision/` | VM/MVS 双采图适配器 + VM/OpenCV 双检测后端（基坐标输出） | [`vision/AGENTS.md`](vision/AGENTS.md) |
| `camera/` | 全局相机模型：多高度标定/畸变自标定/任意位姿解算 + 单文件持久化/指纹/热更新，vision 与 calibration 共同下游 | [`camera/AGENTS.md`](camera/AGENTS.md) |
| `calibration/` | 标定数学与会话编排（补偿/板位姿/垂直度/单应） | [`calibration/AGENTS.md`](calibration/AGENTS.md) |
| `motion/` | 运动动作目录、配置快照与流程语义（flows） | [`motion/AGENTS.md`](motion/AGENTS.md) |
| `speech/` | 语音双模式全链路（PC 端/盒子端推理；ADR 0008） | [`speech/AGENTS.md`](speech/AGENTS.md) |
| `gui/` | Web GUI：FastAPI + Socket.IO + Vue 3 前端 | [`gui/AGENTS.md`](gui/AGENTS.md) |
| `ai/` | 大模型客户端与解析（AsyncOpenAI：意图/场景/装配/任务卡方向）+ 数据类 + Prompt 模板 | —（见上方「顶层文件地图」） |
| `debug/` | 模块级调试 REST API（`/api/debug/*`） | —（见上方「顶层文件地图」） |
| `net/` | 网络骨架：`TcpLineClient`/`ConnectionLifecycle`/HTTP 客户端工厂/`SpeechEndpoints` | —（见上方「顶层文件地图」） |
