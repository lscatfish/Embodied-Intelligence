# 2026-08-14 语音域收编：端点统一 + 就绪探针统一 + 切换事务服务对象化（issue #410 / #370）

## 修改文件

源码：
- `src/embodied_agent/speech/endpoints.py`（新增）— `SpeechEndpoints` 值对象：HTTP 语音服务端点（port/pc_url/box_url/url_for_location）唯一权威定义；端口单源自 `SpeechConfig.pc_http_port` 默认值，PC 主机地址单源自本模块
- `src/embodied_agent/speech/health_probe.py`（新增）— `/health` 就绪探针唯一实现：`probe_speech_health`（async）/ `probe_speech_health_sync`，结构化 `SpeechHealth`（reachable/ready/msg/checks/error），msg 措辞按场景预设（`WORDING_*`，前端直接展示，文案不变）
- `src/embodied_agent/gui/ops/speech_location.py`（新增）— `InferenceLocationSwitcher` 切换事务服务对象（探测→拼 patch→commit→启停→结构化结果）+ 三张映射表唯一登记处（location↔URL 在 endpoints；location↔部署包、部署包↔systemd 服务名在本模块）
- `src/embodied_agent/config.py` — **drift 修复（显式声明）**：`AppConfig.speech_url` 默认值 `http://192.168.1.153:8765` → `http://127.0.0.1:8765`（PC 端推理 = 本机服务，原默认是历史残留，与 gui 旧硬编码 `PC_SPEECH_URL` 不一致）
- `src/embodied_agent/speech/client.py` — `SpeechClient` 默认 base_url 改从 `DEFAULT_SPEECH_ENDPOINTS.pc_url` 派生
- `src/embodied_agent/gui/api/speech.py` — 删除硬编码 `PC_SPEECH_URL`/`BOX_SPEECH_PORT`/`_box_service_url`；`_box_health` 改为统一探针的薄包装（保留 patch seam）；`inference_location_update` 瘦身只做参数校验与错误码翻译
- `src/embodied_agent/gui/api/eai.py` — location↔package、package↔服务名映射改从 `speech_location` 单点取用；SSH systemctl 命令串拼接不动
- `src/embodied_agent/health.py` — `_speech_status` 改用统一探针（WS 优先捷径保留；常驻共享 SSLContext client 生命周期不变）
- `src/embodied_agent/gui/ops/speech_service.py` — `_health_ready`/`_health_status` 改用统一探针（启动命令/日志前缀/30s 轮询不变）
- `src/embodied_agent/gui/ops/speech_box_deploy.py` — `_verify_health` 改用统一探针（2.5s×12 轮参数保留）+ 盒子 URL 经端点对象派生

测试：
- `tests/gui/test_speech_location_switch.py`（新增）— 切换事务脱离 HTTP 单测：顺序锁（box 先 commit 后 stop、pc 先 start 后 commit）、BOX_NOT_READY 不动配置、start 失败 500 语义、patch 写入值、三张映射表
- `tests/speech/test_health_probe.py`（新增）— 探针行为锁：ready/未就绪列缺失项/非 200/ConnectError/其他异常/重试，措辞预设
- `tests/speech/test_speech_endpoints.py`（新增）— 端点值对象 + drift 修复锁 + 端口单源锁
- `tests/gui/test_inference_location.py` — 仅更新 `_box_health` patch 的 mock 返回形状（dict → `SpeechHealth`），断言全不动

文档：`speech/AGENTS.md`（文件地图 + 端口约定单源说明）、`gui/AGENTS.md`（ops/ 表行 + 语音契约实现登记处）。

## 新增/变更的功能点

- 8765 端口与 PC 地址全仓库一处权威定义（`speech/endpoints.py`；部署包 .env 模板占位值按定案不动）；9000 WS、8081 日志端口不动
- 就绪判定逻辑一处实现（`speech/health_probe.py`）四处消费，超时/重试各场景保留（2.0/3.0/2.5×12）
- 切换事务脱离 HTTP 可单测；前后端 REST/事件契约零变化（路由路径、请求/响应字段、msg 文案均不变）

## 刻意不动

- `SpeechConfig` 字段与 `/health` 契约未动 → deploy/linux 两部署包同步纪律不触发
- `cli.py` 未动：SpeechClient 构造（:387）与热更新（:106）本就走 `config.speech_url`，已是单源消费方
- eai.py 的 SSH systemctl 拼接、部署模板占位 IP（部署时 sed 产物）

## 测试结果

- 任务子集 + 受影响面（tests/gui/test_inference_location.py、test_speech_env.py、test_health_monitor.py、test_route_contract.py、test_routes.py、test_speech_box_deploy.py、test_speech_location_switch.py、tests/speech/test_speech_service_manager.py、test_health_probe.py、test_speech_endpoints.py、test_box_speech_pipeline.py、test_pc_service_http.py、tests/agent/test_config_committer.py、tests/deploy/test_eai_box_env.py、test_speech_box_deploy.py）：162 passed
- `uv run ruff check` / `ruff format --check`：通过
- 全量 `tests/` 未跑（多 worktree 并行，按任务约束只跑本子集）
- 既有警告（非本次引入）：test_speech_service_manager.py::test_stop_terminates_and_kills 在本机中文 Windows 下 netstat 输出 GBK 解码警告（测试通过）

## 遗留问题或下一步计划

- 无。评审与合并由主会话执行。
