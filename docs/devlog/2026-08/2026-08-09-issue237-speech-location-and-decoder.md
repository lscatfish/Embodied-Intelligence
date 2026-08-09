# 2026-08-09 issue #237 推理位置联动与 ASR decoder 校验

## 本次修改了哪些文件

- `src/embodied_agent/gui/frontend/src/views/HomeView.vue`：统一持有推理位置、盒子 IP 的草稿值与已保存值，并负责首次加载、提交成功更新和失败回退。
- `src/embodied_agent/gui/frontend/src/components/SpeechServicePanel.vue`：推理位置和盒子 IP 改为消费 `HomeView` 草稿；仅“应用”按钮调用切换接口，失败时请求父组件回退。
- `src/embodied_agent/gui/frontend/src/components/EaiBoxPanel.vue`：部署包下拉改为消费统一推理位置草稿，并把选择变化上报 `HomeView`。
- `src/embodied_agent/gui/frontend/src/components/EaiBoxEnvPanel.vue`：环境配置目标下拉改为消费统一推理位置草稿，并把选择变化上报 `HomeView`；切换目标时按最新选择加载对应配置。
- `src/embodied_agent/gui/api/speech.py`：推理位置提交成功响应返回服务端实际持久化的盒子 IP，供前端准确更新已保存状态。
- `src/embodied_agent/gui/ops/model_sync.py`：在既有 SHA-256 manifest 增量同步基础上，增加已知正确 Qwen3-ASR decoder 哈希校验。
- `src/embodied_agent/gui/AGENTS.md`：同步推理位置提交成功响应与前端 saved 状态更新契约。
- `tests/gui/test_inference_location_frontend_contract.py`：覆盖首页单一草稿、三个下拉联动、仅“应用”提交和失败回退的前端契约。
- `tests/gui/test_speech_box_deploy.py`：覆盖错误 decoder 拒绝部署及已知正确 decoder 哈希。
- `docs/devlog/2026-08/2026-08-09-issue237-speech-location-and-decoder.md`：记录本次修改、根因证据、验证结果与遗留事项。

## 新增/变更的功能点

### 1. 三个推理位置下拉统一联动

`HomeView` 现在是推理位置草稿的唯一拥有者。语音服务的推理位置下拉、EAI_BOX 部署包下拉、EAI_BOX 环境配置目标下拉均映射到同一份 `pc` / `box` 草稿：

- 任意一个下拉发生选择变化，另外两个下拉立即同步显示对应选项。
- 下拉变化只修改页面草稿，不调用后端切换接口，也不持久化。
- 只有点击语音服务面板的“应用”按钮，才提交推理位置与盒子 IP。
- 提交成功后，以服务端响应的推理位置和实际持久化 `box_ip` 更新草稿与已保存值，避免切回 PC 时用请求草稿覆盖服务端保留的盒子地址。
- 目标服务健康检查、启动或提交失败时，推理位置与盒子 IP 一并回退到上次已保存值，三个下拉统一恢复。
- 首页首次挂载时从后端读取已保存位置，再渲染相关面板；刷新或切换页面后不再因组件本地默认值跳回 PC 端。

### 2. 已知正确 decoder 的 SHA-256 校验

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

## 测试结果

- targeted pytest：`60 passed, 8 warnings`。
- 最终完整相关目录 `uv run pytest tests/gui tests/speech tests/deploy -q`：`309 passed, 2 skipped, 8 warnings`。
- Ruff 检查：通过。
- Vite 前端构建：通过。
- PC 本机离线重放：通过，得到预期中文结果。
- AI 盒子离线重放：旧 decoder 稳定得到 `acia`，替换新 decoder 后得到预期中文结果。

## 遗留问题或下一步计划

- 不手工把已知正确的新 decoder 写入 AI 盒子的正式模型目录；后续由正式部署流程复用现有 manifest 增量同步机制自动上传，并在服务启动后复核实时识别。
- AI 盒子当前运行的是 `bridge_dist`；bridge 模式不在盒端执行 ASR，因此上述 decoder 尚未正式同步不影响当前 bridge 运行。
