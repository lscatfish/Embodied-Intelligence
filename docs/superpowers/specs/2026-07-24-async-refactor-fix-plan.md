# 修改计划：全异步重写 + 设计问题修复 + spec 功能补全

> **日期**：2026-07-24
> **分支**：build/agents
> **状态**：待用户批准
> **范围**：一次性修到 spec 完整（P0/P1/P2 全覆盖）

---

## 0. 已与用户对齐的决策

| # | 决策点 | 结论 |
|---|--------|------|
| 1 | 修改范围 | 一次性修到 spec 完整 |
| 2 | 异步架构 | **全部重写为 asyncio 原生**（RobotClient/VmClient/AIClient 全异步，同步版删除不并存，测试改写） |
| 3 | 停止语义 | **命令间隙停止**：任务 Task 可取消 + 协作式检查点 + STOP 插队发送；不改 Lua 运动内部 |
| 4 | 预合成语音 | **pc_service 支持 `__file__:` 前缀**，直接读 wav 发送，跳过 Piper 合成 |
| 5 | TTS 时序 | **bridge 播放完成回执**：aplay 播完回发 `playback_done`，pc_service 收到才发 tts.finished，期间抑制 VAD |
| 6 | VM 拍照 | VM 有拍照分支；命令名可配置（默认 `CAPTURE`，联调对齐） |
| 7 | 同色消歧 | **基坐标缓存消歧**：检测时记录机器人位姿，全部转基坐标系比较 |
| 8 | 确认机制 | **状态表占用检测 + 放置后 T_ 复测**（不做覆盖率视觉方案） |
| 9 | 采样策略 | **双路径可配置**（CAPTURE_POSITIONS=1|3，默认 1，3 点建图路径也实现） |
| 10 | 验证边界 | 单元/集成测试 + mock e2e（真实 LM Studio）+ **真实 EAI_BOX (192.168.0.197) 语音链路联调** |

## 1. 要修的 Bug 清单（对应关系）

| Bug | 现象 | 修复位置 |
|-----|------|----------|
| B1 事件循环冻结 | 任务执行时 GUI/预检/中止全死 | Phase 1 全异步 |
| B2 语音死锁 | speak+wait 必卡 30s 超时 | Phase 2（SpeechClient 分发改造） |
| B3 speak_file 未实现 | 8 个预合成 wav 播不出 | Phase 2（pc_service `__file__:`） |
| B4 中文颜色拼 VM 命令 | `B_红` 必挂 | Phase 3（颜色映射层） |
| B5 消歧坐标系错乱 | 跨位姿比相机坐标，逻辑无效 | Phase 4（基坐标消歧） |
| B6 VM 响应读取不全 | 多行滞留污染下一条响应 | Phase 3（多行读取+双格式） |
| B7 机器人无法重连 | Lua 断线后必须重启 serve | Phase 1（accept 循环） |
| B8 停止不可达 | 执行中"停止"被丢弃、无取消机制 | Phase 1/4（可取消 Task） |
| B9 TTS 回声误识别 | 机器人听到自己说话 | Phase 2（播放回执+VAD 抑制） |
| B10 text_command 挂起 | HTTP 请求挂几分钟 | Phase 1（后台任务化） |
| B11 点位形同虚设 | 观察位从不使用 | Phase 4（WaypointManager 接入） |
| B12 无证据保存 | 任务书硬性要求未满足 | Phase 4（data/evidence/） |
| B13 端口冲突 | ROBOT_PORT=8000=VISION_PORT | Phase 3（.env 改 8888） |
| B14 预存 lint/测试失败 | E501、config 默认值测试 | Phase 3 |

## 2. Phase 1：全异步架构重写

### 2.1 `robot/client.py` → 异步 RobotClient

- `asyncio.start_server`（server 模式）：**accept 循环**，Lua 断线后自动回到监听状态等待重连（修 B7）；client 模式 `asyncio.open_connection` + 断线重连。
- 命令串行：`asyncio.Lock` 保证一问一答；读响应 `readline` + 超时。
- `stop()` 允许在锁外插队写入（协议上 STOP 排入 Lua 命令队列，当前运动结束后即被处理 = 决策 3 的命令间隙停止）。
- 接口签名全部改 `async def`，命令集不变（14 条原子命令）。

### 2.2 `vision/vm_client.py` → 异步 VmClient

- `asyncio.open_connection`，断线抛异常（由 orchestrator 决定重试）。
- **多行读取**：读到首行后进入短 idle 窗口（默认 200ms 可配）继续收集后续行，窗口结束返回全部（修 B6）。
- **双格式解析**：兼容当前 `BRANCH;CMD;X;Y;...` 与正式 `OK;CMD;X;Y;RZ;SCORE`；`NG;...` 返回空列表并置 `not_found` 标志（区分"未检测到"与"通信错误"，不再静默当缺失）；`ERR;...` 抛 VmProtocolError。
- 拍照命令名可配置（`vision_capture_cmd`，默认 `CAPTURE`）。

### 2.3 `ai/client.py` → 异步 AIClient

- 换 `AsyncOpenAI`，方法全部 `async def`。prompt、解析逻辑不变。

### 2.4 `speech/client.py` → 修死锁（B2）

- `_listen()` 收到事件后 **不再 await 业务回调**，改为 `asyncio.create_task()` 分发；事件读取永不阻塞。
- `wakeup/asr` 回调内部串行化由 orchestrator 自己的状态机保证（orchestrator 用 `asyncio.Lock` 防止唤醒/ASR 并发重入）。

### 2.5 `agent/orchestrator.py` → 全异步重写（服务对象 + 任务对象范式）

> 2026-07-24 与用户二次对齐：不用细粒度步骤列表，改用**服务对象 + 任务对象** OOP 范式
> （用户原话：语音对象给我文字 → 大模型对象给我任务对象 → 任务对象内部有自己的执行流程）。

- **服务对象**（各模块包内，高阶方法、深实现）：
  - `speech/client.py` SpeechClient：`wait_for_asr() -> str`、`speak()`、`speak_file()`
  - `robot/service.py` RobotService：`goto_waypoint(name)`、`pick_sequence()`、`place_sequence()`、`reset()`（组合原子命令 + WaypointManager）
  - `vision/service.py` VisionService：`capture_task_card() -> 图片路径`、`find_block(color) -> 基坐标物体`、`find_tray(color)`（组合 VmClient + GETPOSE + 坐标转换 + 消歧）
  - `ai/client.py` AIClient：`judge_intent(text) -> IntentResult`、`analyze_scene()`、`parse_assembly()`
- **任务对象**（`agent/tasks/`）：`BaseTask.start(ctx)`；`SceneRecognitionTask`（任务一）、`AssemblyTask`（任务二，内含抓放循环）。调整逻辑 = 改任务对象 start() 的调用顺序；加功能 = 服务对象加方法 + 任务里调用。
- **orchestrator**：只做状态机 + 事件分发 + 取消——拿文字 → `ai.judge_intent` → 构造任务对象 → `await task.start()`（独立 asyncio.Task，可取消）。
- **协作式中止**：任务对象在每个服务对象调用之间检查 `ctx.cancel_flag`；`handle_stop` = 置 flag + cancel + `robot.stop()` 插队 + 复位 + 播报 + 回 IDLE。执行中也可喊"停止"（非 WAITING 状态下 stop 意图同样受理，走 fuzzy 快速匹配）。
- `handle_stop`/`_recover_to_idle` 在机器人未连接时跳过复位动作（不再抛 ConnectionError）。

### 2.6 `gui/routes.py` / `gui/server.py`

- `text_command`、`task/abort`、waypoint `goto`/`capture` 全部适配异步客户端；text_command 改为后台任务 + 立即返回 `{"ok": true}`（修 B10）。
- `precheck` 适配异步。

### 2.7 测试改写

- `test_core_modules.py`、`test_integration_mock.py` 改 asyncio（pytest-asyncio 或 anyio，不新增重依赖则用手写 loop runner）。
- mock VM/AUBO（`tools/mock/`）协议不变，继续可用。
- **同步客户端删除不并存**（用户拍板），避免双源漂移。

## 3. Phase 2：语音链路修复

### 3.1 `speech/pc_service.py`

- `on_agent_tts` 识别 `__file__:<path>`：直接读 wav（校验后缀与路径存在），PCM 发 bridge，跳过 Piper（修 B3）。
- **TTS 期间 VAD 抑制**：所有播报（合成与文件）都设置 `_vad_suppress_until = now + 音频时长 + 余量`（修 B9 的 PC 侧）。
- **tts.finished 时机**：发送 PCM 后不立即发布；等 bridge 的 `playback_done` 文本帧到达才发布；增加超时兜底（音频时长 + 5s 强制发布，防 bridge 旧版无回执死等）。

### 3.2 `speech/eai_bridge.py` + `deploy/linux/bridge_dist/eai_bridge.py`

- `AplayPlayer` 播放进程真正退出后，向 PC 回发 `{"type": "playback_done"}` 文本帧（修 B9 的盒子侧）。
- `cancel_playback` 时回发 `playback_done`（cancelled 标记）。
- 两处代码同步修改（bridge_dist 是部署主）。

### 3.3 部署验证

- GUI/CLI 重新部署 bridge 到 192.168.0.197（lscatfish），systemd 重启。
- 验证：唤醒 → 应答 → ASR → TTS → 回执 → VAD 抑制窗口内不误触发。

## 4. Phase 3：协议与数据修复

### 4.1 颜色映射层（修 B4）

- 新增 `vision/colors.py`：`ZH_TO_EN = {"红":"RED",...}` / `EN_TO_ZH` 双向映射。
- `VmClient.detect_block/detect_tray` 接受中文或英文（内部统一转英文命令）。
- AI 输出保持中文（播报/日志用），orchestrator 不需要感知映射。

### 4.2 配置修正（修 B13/B14）

- `.env`：`ROBOT_PORT=8000` → `8888`（消除与 VISION_PORT 冲突；修 2 个预存 config 测试失败）。
- 清理 orchestrator.py / ai/client.py 预存 ruff E501。

## 5. Phase 4：spec 功能补全（orchestrator 重写内实现）

### 5.1 观察位点位接入（修 B11）

- 任务一/二拍照前移动到 `task_card_obs`；方块检测前移动到 `source_area_obs`；托盘检测前移动到 `target_area_obs`（WaypointManager 读取，缺失点位时报错并回退 go_home + 日志告警）。
- 3 点采样路径（`CAPTURE_POSITIONS=3`）：使用 `source_area_left/right`、`target_area_left/right` 扩展位，结果取平均（`average_detections`）。

### 5.2 基坐标消歧（修 B5）

- 每次视觉检测**先 GETPOSE 记录位姿**，检测结果立即经 `CoordinateTransform` 转基坐标存储。
- `placed_blocks` 记录放置基坐标；`tray_positions` 缓存托盘基坐标；消歧全部在基坐标系比距离（阈值 20mm）。

### 5.3 确认机制（决策 8）

- 目标托盘占用：查 `placed_blocks` 状态表，已占用 → 播报跳过。
- 放置后复测：放置完成后回 `target_area_obs` 发 `T_{色}`，色块消失/被遮挡 = 成功；仍清晰可见且坐标几乎不变 = 疑似未放上，播报"放置异常，跳过"。

### 5.4 证据保存（修 B12，任务书硬性要求）

- `data/evidence/`：任务卡原图复制（`taskcard{1,2}_{ts}.jpeg`）、AI 原始响应（`ai_raw_{ts}.txt`，含模型/时间戳/token）、装配指令 JSON（`assembly_{ts}.json`）、任务结束 `report_{ts}.json`（任务状态/耗时/步骤结果）。
- AgentLogger 已有 JSONL 时间戳日志，满足"解析过程文本保存带时间戳"。

### 5.5 任务书对齐细节

- 任务卡 2 支持 4 或 6 条指令（现有解析已支持，补测试）。
- 单任务完成播报"任务已完成"，全部完成播报"两个任务均已完成"（已有，修通 speak_file 后生效）。
- 失败后回 IDLE 等待重新唤醒（已有）。

## 6. Phase 5：验证

| 验证项 | 方法 | 通过标准 |
|--------|------|----------|
| 单元/集成测试 | `uv run pytest tests/ -v` | 全绿（含原 2 个预存失败修复） |
| Lint/格式 | `uv run ruff check/format` | 通过 |
| 前端构建 | `npm run build` | 通过 |
| mock e2e | `tools/e2e_verify.py`（真实 LM Studio） | 意图识别+抓取放置流程 4/4 |
| 异步不阻塞 | 测试中任务执行期间并发 ping GUI/预检 | 事件循环响应 < 100ms |
| 语音链路 | 部署 192.168.0.197，真实唤醒/ASR/TTS/回执 | 全链路通，无自激误识别 |
| 停止中断 | mock 下任务执行中发停止 | 当前命令结束后立即停止并复位 |

## 7. 文件改动清单（预估）

**重写**：`robot/client.py`、`vision/vm_client.py`、`ai/client.py`、`agent/orchestrator.py`、`tests/test_core_modules.py`、`tests/test_integration_mock.py`
**修改**：`speech/client.py`（分发）、`speech/pc_service.py`（`__file__`/抑制/回执）、`speech/eai_bridge.py` + `deploy/linux/bridge_dist/eai_bridge.py`（回执）、`gui/routes.py`、`gui/server.py`、`vision/models.py`（基坐标字段）、`transform/coordinate.py`（配合）、`.env`
**新增**：`vision/colors.py`、`agent/evidence.py`（证据保存）、`tests/test_async_clients.py`（新）
**不动**：`speech/vad.py`、`speech/session.py`、`speech/engines/`、`gui/logger.py`、`gui/log_*`、前端组件（除非接口字段变化）

## 8. 实施顺序

1. Phase 3.1 颜色映射 + 3.2 配置修正（小、独立、先行）
2. Phase 2 语音链路（pc_service + bridge + SpeechClient）→ 部署 197 验证
3. Phase 1 异步重写（robot → vision → ai → orchestrator → routes）
4. Phase 4 spec 功能（随 orchestrator 重写落地）
5. Phase 5 全量验证 + devlog

每 Phase 完成后跑测试，不向 main 合并未验证代码；所有改动先经你确认本计划后再动手，过程中遇设计分叉再单独请示。
