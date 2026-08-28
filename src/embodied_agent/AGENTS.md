# src/embodied_agent/ — 源码总入口

产品源码根（hatchling 构建，入口 `embodied_agent:cli`，Click）。**进入任何子模块目录改动代码前，必须先读该目录的 AGENTS.md。**

## 顶层文件地图（无独立子目录文档的文件）

- `cli.py` — Click 命令入口（`embodied-agent`：serve、speech pc/eai-bridge、debug vm/robot 等子命令）；组合根在此接线；serve 收到首次退出信号后先关闭健康监控与网络资源，再等待 Uvicorn 活动请求退出
- `config.py` — 统一配置层 `AppConfig`（.env 加载：IP/端口/阈值/运动参数集中管理）
- `config_committer.py` — 配置事务管家 `ConfigCommitter`：.env 更新的唯一入口（验证→diff→按分类表热应用→全成才提交：先换内存再落盘，issue #309）
- `runtime_config.py` — 统一现场配置包（`runtime_config/`）初始化与完整性校验；缺失项自动补默认并警告，损坏项抛错（#629）。**现场配置项 = 可插拔条目（规范 §4 注册表 + 组合根，#813）**：`RuntimeConfigItem` 契约（key/kind/create_default/validate，`create_default=None`=只校验不补建）与 manifest 项自持于此，六个领域配置项描述符由各 owner 模块导出、组合根 `cli.runtime_config_items()` 装配，`prepare_runtime_config(*, root, items)` 只认契约不认领域（零领域 import，依赖方向守护见 test_runtime_config.py）
- `atomic_io.py` — 共享原子 JSON 持久化（临时文件写入、fsync、原子替换与可选写后校验）；会话恢复标记三件套（`write_session_marker`/`read_session_marker`/`clear_session_marker`，issue #399 收编：带 schema_version 的原子 JSON marker，版本不匹配语义参数化保留——放置校正/垂直度抛错、补偿作废删文件）；跨模块原子写与 marker 一律复用它，不得各 store 自抄一份
- `env_edit.py` — `.env` 保留式编辑共享函数 `update_env`（issue #373）：大小写不敏感匹配、替换保留原行写法、缺失键追加（空行分隔）、尾换行保证，落盘走 `write_text_atomic`；`config.py::AppConfig.save` 与 `gui/ops` 三个 .env 模块一律调用它，不得各抄一份编辑算法
- `health.py` — `SystemHealthMonitor`：统一管理 robot/vision/speech/eai_box/ai 健康快照、single-flight 探活、两次失败防抖与 `health.transition` 状态变化日志；探活入口经描述符表显式注入（issue #398/#814）：`ProbeDescriptor`（evidence_source + 探活 callable + 可选 close 钩子），组合根给全 robot/vision/speech/ai 四项描述符，monitor 按 `SERVICE_ORDER` 遍历执行、零领域层 import（speech 两段式探活整体在 `speech/client/health_probe.py::make_speech_probe` 适配器）；**新增服务 = `SERVICE_ORDER` 一行 + 组合根登记一个描述符**。`SERVICE_ORDER`/`SERVICE_LABELS` 是服务名单唯一来源，看门狗生命周期归组合根（issue #322）
- `logging_utils.py` — `@logged` 装饰器：方法级调用/结果/耗时/异常日志。分级规则：业务方法默认 `info`（Web 可见），wire 级收发用 `level="debug"`（只进 `.log` 文件，Web 默认隐藏），异常自动 `{method}_error`（error，Web 必上浮）。`self._logger` 为 `None` 时回退默认 sink，不再静默漏日志。motion/flows 执行日志例外，见 [`motion/AGENTS.md`](motion/AGENTS.md)。
- `net/tcp_line_client.py` — `TcpLineClient` 行分隔 TCP 基类（锁内惰性重连+探活+连接/事务失败冷却+终止型 close；deadline 覆盖排队/建连/写/读全链路；显式连接状态机含冷却过期后半开探测 HALF_OPEN；冷却期内快速失败，防离线雪崩；RobotClient/VmClient 共用）。**公开契约（子类扩展钩子）**：`open`/`send_command`/`reset_cooldown`/`connect_blocked_reason`/`probe`/`disconnect`/`close` + 只读属性 `state`/`is_connected`/`command_busy`/`consecutive_comm_failures`/`host`/`port`/`timeout`；子类覆盖 `DELIMITER`/`probe_command`/`probe_ok`/`parse_response`；调参经构造注入（`clock`/`probe_timeout_s`/`cooldown_s`/`probe_offline_failures`）。测试只锁公开面，不读写私有状态（issue #774）；连接生命周期状态收敛于 `ConnectionLifecycle` 值对象（issue #776）
- `net/connection_lifecycle.py` — `ConnectionLifecycle` 连接生命周期值对象（纯状态无 I/O，issue #776）：冷却/单飞/在途建连任务/连接代次/终止关闭/连续通信失败计数/显式状态机的唯一存放处；迁移经命名方法（`begin_connect`/`connect_failed`/`invalidate_connection` 等），快速失败判定 `blocked_reason` 与探活捷径 `probe_shortcut` 为纯谓词（决策与 I/O 分离）；只读面 `state`/`closed`/`cooldown_active`/`in_progress`/`comm_failures`
- `net/http.py` — HTTP 客户端工厂：`shared_ssl_context()`（lru_cache 共享一份与 httpx 默认等价的 certifi 验证 SSLContext）+ `new_async_client()/new_client()`（注入共享 ctx，其余参数透传）；所有 httpx/openai SDK client 构造点一律走工厂，消除 2.15s/次证书初始化暗账（issue #355）
- `net/speech_endpoints.py` — `SpeechEndpoints` 值对象（issue #410/#815）：HTTP 语音服务端点（`port` / `pc_url` / `box_url(ip)` / `url_for_location`）的唯一权威定义，随依赖方向下沉到骨架层 net/；端口数字唯一字面来源 `SPEECH_HTTP_PORT`（`SpeechConfig.pc_http_port` 默认值引用它），PC 主机地址单源 `PC_SPEECH_HOST`。9000 WS / 8081 日志 ingest / 部署模板占位值是不同概念，不在此
- `ai/client.py` — `AIClient`（AsyncOpenAI，意图/场景/装配解析）
- `ai/models.py` — `IntentResult` / `SceneResult` / `AssemblyResult` / `AssemblyTask` 数据类
- `ai/prompts.py` — Prompt 模板集中管理
- `debug/` — 模块级调试 REST API（`/api/debug/*`，机械臂手动调试，独立于业务路由）；路由工厂收窄参数、由组合根（`cli.py`）注入 motion_hub/waypoints/commit_config/context_provider（issue #679：不 import gui、不穿透 `gui._orchestrator` 私有成员）

## 子模块文档索引

> src 顶层包索引见 [`../AGENTS.md`](../AGENTS.md)。

| 子目录 | 定位 | 文档 |
|--------|------|------|
| `agent/` | 薄状态机编排 + 任务对象（事件 → judge_intent → 任务对象 → 可取消 Task） | [`agent/AGENTS.md`](agent/AGENTS.md) |
| `robot/` | 机械臂 async TCP 客户端与抓放服务、位姿合成 | [`robot/AGENTS.md`](robot/AGENTS.md) |
| `vision/` | VM/OpenCV 双后端检测服务（基坐标输出） | [`vision/AGENTS.md`](vision/AGENTS.md) |
| `camera/` | 全局相机模型：多高度标定/畸变自标定/任意位姿解算 + 单文件持久化/指纹/热更新，vision 与 calibration 共同下游 | [`camera/AGENTS.md`](camera/AGENTS.md) |
| `calibration/` | 标定数学与会话编排（放置校正/补偿/板位姿/垂直度/单应） | [`calibration/AGENTS.md`](calibration/AGENTS.md) |
| `motion/` | 运动动作目录、配置快照与流程语义（flows） | [`motion/AGENTS.md`](motion/AGENTS.md) |
| `speech/` | 语音双模式全链路（PC 端/盒子端推理；ADR 0008） | [`speech/AGENTS.md`](speech/AGENTS.md) |
| `gui/` | Web GUI：FastAPI + Socket.IO + Vue 3 前端 | [`gui/AGENTS.md`](gui/AGENTS.md) |
| `ai/` | 大模型客户端与解析（AsyncOpenAI：意图/场景/装配）+ 数据类 + Prompt 模板 | —（见上方「顶层文件地图」） |
| `debug/` | 模块级调试 REST API（`/api/debug/*`，机械臂手动调试，独立于业务路由） | —（见上方「顶层文件地图」） |
| `net/` | 网络骨架：`TcpLineClient`/`ConnectionLifecycle`/HTTP 客户端工厂/`SpeechEndpoints` 语音端点值对象 | —（见上方「顶层文件地图」） |
