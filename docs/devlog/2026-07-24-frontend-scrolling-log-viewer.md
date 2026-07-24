# 开发日志 2026-07-24 前端滚动日志查看器

## 背景

为 Web GUI 增加统一滚动日志查看器（历史回看 + 实时 tail + 多服务聚合），并补齐各可控制服务的日志保存与采集。设计见 `docs/superpowers/specs/2026-07-24-frontend-scrolling-log-viewer-design.md`。

## 修改文件

### 新增

- `src/embodied_agent/gui/log_reader.py` - 日志归一化 + 历史读取（list/read_tail/read_before/normalize）
- `src/embodied_agent/gui/log_tail.py` - `FileLogTail`：周期读增量，支持轮转/truncate
- `src/embodied_agent/gui/log_ingest.py` - `LogIngestServer`：专用端口 WS 接收 EAI_BOX 推送
- `src/embodied_agent/gui/frontend/src/components/LogViewer.vue` - 统一日志查看器（合并流+来源筛选+搜索+智能滚动+历史翻页）
- `tests/test_log_viewer.py` - 17 个单元/集成测试

### 修改

- `src/embodied_agent/config.py` - +`log_ingest_host`/`log_ingest_port`，"日志"组同步
- `src/embodied_agent/speech/config.py` - +`log_ingest_port`（开发同步）
- `src/embodied_agent/gui/server.py` - `push_log` 归一化 Agent 条目（无 source 时补 source/level/message）
- `src/embodied_agent/gui/routes.py` - +3 路由：`/api/logs/files`、`/api/logs/read`、`/api/logs/read_before`
- `src/embodied_agent/cli.py` - `serve` 起 `LogIngestServer` + `FileLogTail` 后台任务
- `src/embodied_agent/speech/eai_bridge.py` - +`_WsLogPushSink`（loguru WS 推送，线程安全 queue + 断线重连）
- `src/embodied_agent/speech/pc_service.py` - +`_JsonFileSink`（loguru 写统一 JSONL 文件）
- `src/embodied_agent/gui/frontend/src/api.js` - +`getLogFiles`/`readLogTail`/`readLogBefore`
- `src/embodied_agent/gui/frontend/src/App.vue` - `LogPanel` -> `LogViewer`，移除 `logs` 数据与 `log.entry` 监听
- `deploy/linux/bridge_dist/eai_bridge.py` - +`_WsLogPushSink`（部署主，与 src 同步）
- `deploy/linux/bridge_dist/config.py` - +`log_ingest_port`，清理预存未用导入
- `deploy/linux/bridge_dist/.env.example` - +`AUBO_SPEECH_LOG_INGEST_PORT=8081`
- `deploy/linux/bridge_dist/README.md` - 环境变量表 + 日志推送说明

### 删除

- `src/embodied_agent/gui/frontend/src/components/LogPanel.vue` - 由 LogViewer 取代

## 功能点

1. **三源采集统一汇入**：Agent（进程内直接调用）、PC 语音（loguru 文件 sink + 后端 tail）、EAI_BOX（bridge WS 推送到专用端口 :8081）都经 `gui.push_log()` 推前端，前端只消费一个 `log.entry` 事件。
2. **统一日志格式**：`{time, source, level, message, module, action}`。Agent 文件格式不动（仍 {time,module,action,data}），仅在推送/读取时归一化；speech/eai_box 由自定义 sink 写统一格式。`level` 按 action 后缀推断（_error/_fail/_ignored）+ 大写转小写 + critical->error。
3. **历史回看**：REST 读 `data/logs/` 文件（seek 反读 tail-N，不全量加载），前端刷新后加载历史；往前翻页用时间游标 `read_before`，单文件内分页。
4. **智能滚动**：用户上滚翻历史时不被打断（`autoFollow=false` + "N 条新"提示），滚回底部恢复跟随。相对旧 LogPanel 每次强制滚到底是关键改进。
5. **来源筛选 + 搜索**：前端 chips 多选 Agent/PC语音/EAI_BOX，搜索框按 message 子串过滤。
6. **EAI_BOX 专用端口推送**：bridge 的 loguru sink 通过 WS 推日志到 PC :8081，PC 落盘 `data/logs/eai_box_{ts}.log` + 推前端。看日志不再依赖 SSH。无新依赖（websockets/loguru 已在 requirements.txt）。
7. **安全/容错**：路径越界拒绝（`_resolve_file` relative_to 校验）；坏行降级纯文本；采集任务异常隔离不崩主进程；ingest 端口占用降级记日志。

## 测试结果

- 新增 `tests/test_log_viewer.py`：17 passed（归一化/历史读取/翻页/路径校验/FileLogTail 增量+轮转+truncate+新文件切换/ingest 解析+落盘）。
- 全量 `uv run pytest tests/`：75 passed, 2 skipped, 2 failed。
  - 2 failed 为**预存**：`test_core_modules.py::TestConfig::test_defaults`/`test_to_groups`，因本地 `.env`（`ROBOT_PORT=8000`）覆盖默认值。已用 `git stash` 验证：去掉本次改动后仍失败，**非本次引入**。
- `uv run ruff check`（本次新增/修改文件）：All checks passed（项目预存的 orchestrator.py/ai/client.py E501 等不在本次改动范围，未动）。
- `uv run ruff format`：已格式化新增/修改文件。
- 前端 `npm run build`：60 modules，dist 输出正常。
- `python -m py_compile`：bridge_dist + src 的 eai_bridge/config/pc_service 语法 OK（py310 兼容）。

## 遗留问题 / 下一步

- [ ] 上机联调：bridge 重新部署（`python deploy/linux/remote_deploy.py user@host deploy`，deps 不变 pip no-op）后验证 EAI_BOX 日志推送到 PC :8081 并在前端显示。
- [ ] PC 端口 8081 放行确认（比赛内网）。
- [ ] `speech pc` 与 `serve` 需从同一 CWD 启动，否则 `data/logs` 路径不一致（tail 找不到 speech 文件）。
- [ ] 跨文件历史翻页 v1 未做（当前文件耗尽显示"无更早"）；EAI_BOX 历史 SSH 回补 v1 未做（PC 宕机期间日志在 bridge 本地兜底）。
- [ ] 预存 ruff 错误（orchestrator.py/ai/client.py E501、speech/config.py 等）非本次范围，未处理。
- [ ] 预存测试失败（`test_core_modules` config 默认值 vs 本地 .env）非本次范围。
- [ ] Playwright 前端 E2E（加载历史/筛选/搜索/自动跟随/翻页）待补。

## Review 修订（同日）

自审 + 对照 `docs/启动指南.md` 核查各服务启动，发现并修正：

1. **加固 `speech pc` 文件 sink**：`run_pc_service` 里 `logger.add(_JsonFileSink(...))` 包 try/except，`data/logs` 不可写时降级告警而不崩溃语音服务（辅助日志不应拖垮关键服务）。
2. **新增 `LogIngestServer` WS 端到端集成测试**：起服务 -> 客户端推送 -> 验证 push_log + 落盘（18 个测试）。
3. **修正启动指南 Step 3（EAI_BOX）**：原方式 B 命令 `python3 server.py --provider real` 指向不存在的 server.py（旧 arm_speech_service 残留），照跑必崩；"必须绑定 0.0.0.0" 亦错（bridge 是 WS 客户端）。改为 `remote_deploy.py deploy` 部署 + systemd/`start.sh` 运维 + GUI 面板说明，并标注 PC 需放行 8081。
4. **启动指南 checklist**：EAI_BOX 行由"8765（盒子侧）"改为"主动连 PC:8765 + 推日志 PC:8081"，新增"日志 ingest | 8081"行。
5. **启动指南 .env 示例**：补 `LOG_INGEST_PORT=8081`。
6. **启动指南 Step 6**：补日志采集说明 + `speech pc` 与 `serve` 须同 CWD 的约束。

核查结论：除上述指南文档问题外，各服务按指南均可启动；语音硬件部署的关键是必须用 `remote_deploy.py deploy` 把新 bridge 代码（含日志推送 sink）传到盒子，GUI 面板按钮只控制不传代码。

## EAI_BOX 一键部署（同日续）

用户要求 GUI 上一键真正部署（传代码 + 装依赖 + systemd 常驻），而非旧版"只检查 + nohup 启动"。实现：

### 修改文件

- 新增 `src/embodied_agent/gui/eai_deploy.py` - `EaiBoxDeployer`：paramiko（密码认证）全流程部署。
- 修改 `src/embodied_agent/gui/routes.py` - `/eai_box/deploy` 改调 `EaiBoxDeployer.deploy()`；`start/stop/status` 由 nohup/pkill/pgrep 全改 `systemctl --user`。
- 修改 `src/embodied_agent/gui/frontend/src/components/EaiBoxPanel.vue` - 按钮"检查就绪/启动桥接/停止桥接/检查状态"改为"部署/启动/停止/状态"；部署加 loading 态 + 多步骤结果展示。
- 新增 `tests/test_eai_deploy.py` - 6 个单元测试（unit 模板/systemctl 命令/默认路径/bridge_dist 存在/过滤项）。
- 修改 `docs/启动指南.md` - Step 3 改为方式 A（GUI 一键部署）+ 方式 B（CLI remote_deploy.py）。

### 功能点

1. **GUI 一键部署**：填 IP/用户名/密码 -> 点"部署" -> 后端 paramiko SFTP 传 `bridge_dist`（跳过 venv/.env/logs/pid）-> `setup.sh` 建虚环境装依赖（盒子无外网自动走主机 18080 代理）-> 从 `.env.example` 生成 `.env`（PC IP 从 SSH_CONNECTION 探测）-> 写 systemd unit + daemon-reload + enable + restart -> `loginctl enable-linger`（root 免 sudo，否则 sudo -S，best-effort 但验证 Linger=yes）。
2. **systemd 常驻**：`Restart=always` + linger，SSH 断开后仍运行、崩溃自动重启。start/stop/status 全走 `systemctl --user`，统一机制，消除旧 nohup 与 systemd 双实例冲突。
3. **部署进度可见**：前端展示每步（创建目录/传输/setup/.env/systemd/linger）的 ✓/✗ 与输出。
4. **等价 CLI**：`remote_deploy.py deploy` 仍是等价路径（key 认证，适合无 GUI）。

### 测试结果

- `tests/test_eai_deploy.py`：6 passed。
- `ruff check`：本次新增/修改文件 All checks passed。
- 前端 `npm run build`：60 modules，dist 输出正常。
- 真实部署需上机验证（连真盒子）。

### 遗留

- [ ] 上机验证 GUI 一键部署全流程（SFTP 传输、setup.sh 代理/依赖、systemd、linger）。
- [ ] linger 依赖 sudo/root；非 root 且无 sudo 时服务 SSH 断开后会停（部署步骤会标红提示）。
- [ ] 首次安装需 PC:18080 代理或 OFFLINE_WHEELS；重部署（venv 已在）pip 为 no-op。


### 网络策略修订（同日）

用户要求：盒子安装默认走 PC 代理，不使用盒子网络。

- `bridge_dist/setup.sh` 去掉直接联网 fallback：无 PROXY 且无 OFFLINE_WHEELS 时直接报错退出，确保盒子绝不尝试自身网络。
- `EaiBoxDeployer` 显式探测 PC IP（SSH_CONNECTION）并传 `PROXY=http://<PC-IP>:18080` 给 setup.sh；部署前自动在 PC 拉起 `proxy.py`（`uv run --with proxy.py proxy.py --hostname 0.0.0.0 --port 18080`），部署后停止；已运行则复用。
- proxy 起不来时部署中止并提示手动启动，不回退到盒子直连。
- 新增 `_port_open`/`PC_PROXY_PORT` 测试（eai_deploy 共 8 测试全过）。
- 启动指南 Step 3 更新：标注默认走 PC 代理 + 不走盒子网络。


### .env 配置中心化 + 前端双语/路由/布局优化（同日续）

用户要求：
1. `bridge_dist/.env.example` 改名为真正的 `.env`，PC 作为配置唯一来源；
2. 部署时把 `.env` 传到盒子，只 patch `AUBO_SPEECH_BRIDGE_TARGET_HOST`；
3. 前端可编辑并保存 `.env`；
4. 前端中英双语切换；
5. 日志单独子页面；
6. 优化布局。

实现：

- 文件：
  - `deploy/linux/bridge_dist/.env.example` -> `.env`（真实配置）。
  - `.gitignore` 加 `!deploy/linux/bridge_dist/.env` 例外，确保默认配置可被 git 跟踪。
- 后端：
  - 新增 `src/embodied_agent/gui/env_file.py`：读取/保存/校验 `bridge_dist/.env`，保留注释与未知 key。
  - `src/embodied_agent/gui/routes.py`：新增 `GET/POST /api/eai_box/env`。
  - `src/embodied_agent/gui/eai_deploy.py`：从 `_SKIP_NAMES` 移除 `.env`；`_write_env()` 改用 `sed -i` 只 patch `BRIDGE_TARGET_HOST`。
  - `deploy/linux/remote_deploy.py`：同步改为 `sed -i` patch。
- 前端：
  - 新增依赖 `vue-router@4`、`vue-i18n@9`。
  - 新增 `src/i18n/index.js`、`src/locales/zh.json`、`src/locales/en.json`。
  - 新增 `src/router/index.js`：`/` 首页，`/logs` 日志页。
  - 新增 `src/views/HomeView.vue`、`src/views/LogsView.vue`。
  - 新增 `src/components/EaiBoxEnvPanel.vue`：表单编辑 7 个 `AUBO_SPEECH_*` 变量。
  - `App.vue` 改为布局壳：标题、连接状态、导航链接、语言切换按钮 + `router-view`。
  - 所有组件硬编码中文替换为 `$t(...)`。
  - 首页布局改为响应式卡片网格，EAI_BOX 部署与配置并排。
- 测试：
  - 新增 `tests/test_eai_box_env.py`：env 读写、校验、路由集成（9 测试）。
  - 更新 `tests/test_eai_deploy.py`：`.env` 需要传输。
- 文档：
  - `deploy/linux/bridge_dist/README.md`：说明 `.env` 由 PC 编辑并同步。
  - `docs/启动指南.md` Step 3：说明先编辑 `.env` 再部署。

测试结果：
- `tests/test_eai_box_env.py`：9 passed。
- `tests/test_eai_deploy.py`：8 passed。
- `tests/test_log_viewer.py`：18 passed。
- 全量 `uv run pytest tests/`：93 passed，2 skipped，2 failed（预存 config 默认值 vs 本地 .env）。
- `uv run ruff check`：通过。
- 前端 `npm run build`：通过。

遗留：
- [ ] 上机验证 GUI 一键部署时 `.env` 正确传输且 `BRIDGE_TARGET_HOST` 被 patch。
- [ ] 验证前端语言切换、日志页路由在真实浏览器中生效。


### 本机 Host IP 自动获取（交换机优先）（同日续）

用户要求：
1. AGENTS.md 增加「所有网络服务都要对标交换机」规则；
2. Web 页面自动显示本机 host IP；
3. 自动把 host IP 写入 `.env` 的 `AUBO_SPEECH_BRIDGE_TARGET_HOST`；
4. 处理多地址（有线/无线/虚拟 VPN）。

实现：

- `AGENTS.md`「重要约束」新增规则：优先使用有线以太网/交换机 IP，自动获取时优先有线、其次无线、过滤虚拟/VPN/回环。
- 新增 `src/embodied_agent/gui/host_info.py`：
  - 使用 `psutil` 枚举接口；
  - 按接口名识别 `以太网/Ethernet/eth*` 为有线，`WLAN/Wi-Fi/wlan*` 为无线，`Meta/VPN/Virtual/TAP/TUN/Docker/VMware` 为虚拟；
  - 过滤 `127.x`、`169.254.x`；
  - 返回按优先级排序的 IP 列表。
- `src/embodied_agent/gui/routes.py`：新增 `GET /api/host/ips`。
- `pyproject.toml` / `uv.lock`：新增依赖 `psutil`（已通过 `uv add psutil` 安装，未跑全量 sync）。
- 前端：
  - `api.js` 新增 `getHostIps`；
  - `EaiBoxEnvPanel.vue`：PC IP 字段改为下拉选择，加载时自动调用 `/api/host/ips`，默认选中排序第一的交换机/有线 IP；用户可手动切换；保存即写入 `.env`。
  - `locales/zh.json` / `en.json` 补充接口类型文案与加载失败提示。
- 测试：
  - `tests/test_eai_box_env.py` 新增 host IP 优先级、过滤、路由集成测试（共 12 测试）。

测试结果：
- `tests/test_eai_box_env.py`：12 passed。
- 全量 `uv run pytest tests/`：96 passed，2 skipped，2 failed（预存 config 默认值 vs 本地 .env）。
- `uv run ruff check src/embodied_agent/gui/host_info.py src/embodied_agent/gui/routes.py tests/test_eai_box_env.py`：通过。
- 前端 `npm run build`：通过。
- 本机实测 `host_info.get_host_ips()`：
  - 以太网 3 → 192.168.0.100（wired，优先）
  - WLAN → 192.168.0.199（wireless）
  - Meta → 198.18.0.1（virtual，过滤靠后）

遗留：
- [ ] 上机验证 EAI_BOX 配置面板自动填写的 IP 能被盒子正常访问。
- [ ] 如 `psutil` 引起环境异常，考虑替换为不依赖第三方库的 fallback。


