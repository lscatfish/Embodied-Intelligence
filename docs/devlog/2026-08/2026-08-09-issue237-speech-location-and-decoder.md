# 2026-08-09 issue #237 推理位置联动与 ASR decoder 校验

## 本次修改了哪些文件

- `src/embodied_agent/gui/frontend/src/App.vue`：提升推理位置、盒子 IP 的草稿值与已保存值到路由根组件，并在浏览器刷新时从后端恢复已应用状态。
- `src/embodied_agent/gui/frontend/src/views/HomeView.vue`：通过 provide/inject 消费 `App.vue` 的统一状态，向三个子面板转接 props/events、提交成功更新和失败回退。
- `src/embodied_agent/gui/frontend/src/components/SpeechServicePanel.vue`：推理位置和盒子 IP 改为消费统一草稿；仅“应用”按钮调用切换接口，并明确展示已应用位置与未应用更改。
- `src/embodied_agent/gui/frontend/src/components/EaiBoxPanel.vue`：部署包下拉改为消费统一推理位置草稿；同时展示 bridge/speech 的 active/enabled 状态及已应用路由是否匹配当前单活服务。
- `src/embodied_agent/gui/frontend/src/components/EaiBoxEnvPanel.vue`：环境配置目标下拉改为消费统一推理位置草稿，并把选择变化上报 `HomeView`；切换目标时按最新选择加载对应配置。
- `src/embodied_agent/gui/api/speech.py`：推理位置提交成功响应返回服务端实际持久化的盒子 IP，供前端准确更新已保存状态。
- `src/embodied_agent/gui/api/eai.py`：统一探测两项 EAI systemd 服务的运行/启用状态，并让启动、停止同时维护开机启用互斥。
- `src/embodied_agent/gui/ops/model_sync.py`：在既有 SHA-256 manifest 增量同步基础上，增加已知正确 Qwen3-ASR decoder 哈希校验。
- `src/embodied_agent/gui/AGENTS.md`：同步推理位置提交成功响应与前端 saved 状态更新契约。
- `src/embodied_agent/gui/frontend/src/locales/zh.json`、`en.json`：补充已应用位置、未应用更改、双服务状态与路由一致性文案。
- `tests/gui/test_inference_location.py`：覆盖 EAI 服务启动时的 disable/enable 互斥、双服务状态与路由一致性响应。
- `tests/gui/test_inference_location_frontend_contract.py`：覆盖 `App.vue` 跨路由单一草稿、三个下拉联动、仅“应用”提交、失败回退及双服务状态展示契约。
- `tests/gui/test_routes.py`：覆盖双服务状态解析及两项服务同时 active 的冲突响应。
- `tests/gui/test_speech_box_deploy.py`：覆盖错误 decoder 拒绝部署及已知正确 decoder 哈希。
- `docs/devlog/2026-08/2026-08-09-issue237-speech-location-and-decoder.md`：记录本次修改、根因证据、验证结果与遗留事项。

## 新增/变更的功能点

### 1. 三个推理位置下拉统一联动

`App.vue` 现在是推理位置与盒子 IP 的 draft/saved 状态唯一拥有者。`HomeView.vue` 通过 provide/inject 消费该状态，再以 props/events 连接语音服务推理位置下拉、EAI_BOX 部署包下拉和 EAI_BOX 环境配置目标下拉：

- 任意一个下拉发生选择变化，另外两个下拉立即同步显示对应选项。
- 下拉变化只修改页面草稿，不调用后端切换接口，也不持久化。
- 只有点击语音服务面板的“应用”按钮，才提交推理位置与盒子 IP。
- 提交成功后，以服务端响应的推理位置和实际持久化 `box_ip` 更新草稿与已保存值，避免切回 PC 时用请求草稿覆盖服务端保留的盒子地址。
- 目标服务健康检查、启动或提交失败时，推理位置与盒子 IP 一并回退到上次已保存值，三个下拉统一恢复。
- 从首页切换到其他路由再返回时，`App.vue` 保留尚未应用的草稿，不重新请求后端或跳回默认值。
- 浏览器刷新时由 `App.vue` 单次调用 `GET /api/speech/inference-location`，只恢复后端已应用状态；未点击“应用”的草稿不持久化。
- 页面同时明确展示“已应用”位置和“有未应用更改”，避免把下拉草稿误认为 Agent 已切换路由。

### 2. EAI 双服务单活与路由状态可见

- `POST /api/eai_box/start` 先对对端服务执行 `disable --now`，再对目标服务执行 `enable --now`；`stop` 对目标执行 `disable --now`，同时收紧运行态与开机启用态的互斥。
- `start`、`stop`、`status` 的正常响应均返回 bridge/speech 两项服务的 `active`、`enabled`，以及 `active_package`、`service_conflict`；`start` 另返回已应用推理位置和 `routing_matches`。
- EAI_BOX 面板同时显示两项服务的真实 systemd 状态，并用 saved 推理位置判断当前单活服务是否匹配 Agent 已应用路由；改变部署目标下拉只改变草稿，不改变该判断。
- 在 AI 盒子实测依次切换 speech 和 bridge，两次检查均只有目标服务处于 active/enabled，对端为 inactive/disabled，没有出现双 active。

### 3. 已知正确 decoder 的 SHA-256 校验

`model_sync` 原有 manifest 已负责计算文件 SHA-256、比较远端清单并增量同步。本次在该机制上增加 Qwen3-ASR decoder 的版本约束：

- `asr/decoder.int8.onnx` 的已验证 SHA-256 为 `4f6885be5959ae26af3089d38ee7972c5fafbeeb1cf8d5e76eab6d8b61ca5771`。
- 模型同步前校验本地 manifest；decoder 存在但哈希不匹配时抛出 `ModelSyncError`，阻止已知不兼容版本部署到盒端。
- 其余模型仍沿用既有 manifest 增量同步流程，没有新增第二套哈希计算或同步实现。

## ASR 乱码根因证据

使用同一段 16 kHz 单声道 WAV（内容为“请开始执行智能装配任务”）进行离线重放：

- PC 本机解码结果：`请开始执行智能装配任务。`
- AI 盒子使用旧 decoder 解码结果：`acia`。
- AI 盒子保持同一录音、encoder、tokenizer 和运行时，仅替换为新 decoder 后，解码结果恢复为：`请开始执行智能装配任务。`

模型与 tokenizer 文件已通过 SHA-256 对比；encoder、tokenizer 一致，决定性差异落在 decoder 版本。该对照把问题定位为旧 `decoder.int8.onnx` 在盒端 Linux CPU 推理路径上的解码错误，而不是录音内容、VAD 分段、Agent 事件接收或词表配置。

## 盒端实时 ASR 未进入 Agent 的路由根因证据

- 2026-08-09 23:42 之后，盒端日志连续记录 3 次 `ASR result`，而同期 PC 主日志中的 `agent/asr_received` 为 0，说明盒端 ASR 已产出但事件没有进入 PC Agent。
- 当时本机 `.env` 仍为 `SPEECH_INFERENCE_LOCATION=pc`、`SPEECH_URL=http://127.0.0.1:8765`，`SpeechClient` 按已应用配置连接 PC 本地语音服务，而不是盒端 `192.168.0.197:8765`。
- 直接连接盒端 `/v1/events` 后发起 TTS 请求，播放及完成事件闭环验证通过，排除盒端事件流和 TTS 通道整体不可用。

因此，这一轮“盒端日志有识别结果、Agent 没收到”的直接原因是已应用推理路由仍为 PC，不是盒端 ASR 没有解码，也不是 `/v1/events` 本身失效。下拉选中盒子仅改变草稿，必须点击“应用”成功持久化后，Agent 才会热切换到盒端服务。

## 测试结果

- 首轮 targeted pytest：`60 passed, 8 warnings`。
- 本轮路由持久化、EAI 双服务状态与前端契约定向测试：`58 passed`。
- 最终完整相关目录 `uv run pytest tests/gui tests/speech tests/deploy -q`：`312 passed, 2 skipped, 8 warnings`。
- 仓库级 `uv run ruff check src/ tests/`：通过。
- `npm run build`（Vite）：通过。
- Playwright：已检查 1440 宽桌面视口与 390 宽移动视口；跨路由切换后未应用草稿仍保留，移动端新增已应用位置和双服务状态面板无横向溢出。
- PC 本机离线重放：通过，得到预期中文结果。
- AI 盒子离线重放：旧 decoder 稳定得到 `acia`，替换新 decoder 后得到预期中文结果。

## 遗留问题或下一步计划

- 不手工把已知正确的新 decoder 写入 AI 盒子的正式模型目录；后续由正式部署流程复用现有 manifest 增量同步机制自动上传，并在服务启动后复核实时识别。
- 现场验证结束后已恢复测试前状态：`eai-bridge.service` 为 inactive/disabled，`eai-speech.service` 为 inactive/enabled，两项服务当前均未运行；未手工修改盒子正式模型目录。
