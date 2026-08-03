# 开发日志 2026-07-24 全异步重写 + 设计问题修复 + spec 功能补全

> 修改计划：`docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md`（含 10 项已确认决策）
> 结构范式（用户二次对齐）：**服务对象 + 任务对象** OOP——服务对象暴露高阶方法封装内部实现；任务对象（任务一/任务二）的 `start()` 按顺序调用服务对象方法；orchestrator 只做状态机 + 事件分发 + 停止。

## 修复的 Bug（对应计划 B1-B14）

| Bug | 修复 |
|-----|------|
| B1 事件循环冻结 | robot/vision/ai 客户端全部 asyncio 原生重写，orchestrator 全程 await |
| B2 语音死锁（speak+wait 必卡 30s） | SpeechClient `_listen` 只入队，独立 `_dispatch_loop` 顺序执行回调 |
| B3 speak_file 未实现 | pc_service `on_agent_tts` 识别 `__file__:` 前缀直接读 WAV 发 bridge |
| B4 中文颜色拼 VM 命令（`B_红`） | 新增 `vision/colors.py` 中英映射，VmClient detect 接受中/英文 |
| B5 消歧坐标系错乱 | 检测时记录 capture_pose，全部转基坐标比较（WorldState） |
| B6 VM 多行响应滞留污染 | VmClient 首行超时 + idle 窗口（`vm_idle_read_ms`）收集全部行 |
| B7 机器人断线无法重连 | RobotClient server 模式 accept 循环，Lua 断线自动重等 |
| B8 停止不可达 | 任务为可取消 asyncio.Task + 协作式检查点；执行中"停止"走 fuzzy 快速匹配 |
| B9 TTS 回声误识别 + tts.finished 时机 | bridge aplay 退出回发 `playback_done`；pc_service 收到才发 tts.finished；所有 TTS 期间抑制 VAD |
| B10 text_command 挂起 | routes 改后台任务 + 立即返回 |
| B11 点位形同虚设 | 任务对象经 `_goto_obs` 使用 task_card_obs/source_area_obs/target_area_obs（未示教回退 go_home） |
| B12 无证据保存 | 新增 `agent/evidence.py`：任务卡原图/AI 原始响应（时间戳）/指令 JSON/任务报告 → `data/evidence/` |
| B13 ROBOT_PORT=8000 与 VISION_PORT 冲突 | `.env` 改 8888 |
| B14 预存 lint/测试失败 | 22 个 ruff 错误清零；config 测试改 `_env_file=None` 脱敏本地 .env |

## 新增/重写文件

- `vision/colors.py` — 中英颜色映射
- `vision/service.py` — VisionService（检测+解算+消歧+复测）+ WorldState（已放置状态/建图缓存）
- `robot/service.py` — RobotService（精确坐标运动/点位/抓放序列/复位）
- `agent/context.py` — AgentContext + TaskCancelledError（协作式中止）
- `agent/evidence.py` — EvidenceStore
- `agent/tasks/{base,scene_task,assembly_task}.py` — 任务对象（含 3 点采样建图可选路径）
- `tests/test_agent_flow.py` — 19 个流程测试（任务一/二、消歧、占用、停止、状态机）

## 重写文件

- `robot/client.py` — asyncio 原生；accept 循环重连；命令锁串行；shield 保证取消时流不错位
- `vision/vm_client.py` — asyncio 原生；多行读取；BRANCH/OK/NG/ERR 双协议；拍照命令可配（`vision_capture_cmd`）
- `ai/client.py` — AsyncOpenAI；结果带 `raw` 原始响应（证据用）
- `agent/orchestrator.py` — 薄状态机：事件 → judge_intent → 任务对象 → 可取消 Task
- `speech/client.py` — 分发队列修复死锁
- `speech/pc_service.py` — `__file__:`/播放回执等待/VAD 抑制/合成入线程池
- `speech/eai_bridge.py` + `deploy/linux/bridge_dist/` — aplay 退出回发 playback_done（两处同步）
- `speech/protocol.py`（+bridge_dist）— PlaybackControl 增加 playback_done
- `gui/routes.py`、`gui/server.py`、`cli.py` — 异步适配
- `tests/test_integration_mock.py`、`tests/test_core_modules.py`、`tools/e2e_verify.py` — 异步改写

## 验证结果

| 验证项 | 结果 |
|--------|------|
| `uv run pytest tests/` | **132 passed, 2 skipped**（模型文件依赖跳过，预期） |
| `uv run ruff check src/ tests/ tools/` | All checks passed |
| `tools/e2e_verify.py`（真实 LM Studio） | **4/4 通过**（意图识别/抓放 18 命令/基坐标消歧/停止复位） |
| 前端 `npm run build` | 通过 |
| 真实 EAI_BOX（192.168.0.197）部署 | 全步骤 ✓（SFTP 传输/.env patch PC IP/systemd） |
| 语音链路真实联调 | bridge 连入 PC:8765 ✓；`__file__:start_task1.wav` 播放 2.4s（等真实播完）✓；文本 TTS 3.5s ✓；SpeechClient speak+wait 2.7s/2.3s（死锁消除）✓ |

## 遗留问题 / 下一步

- [ ] 上机联调：Lua 脚本 + 九点标定 + 真实 VM 12 分支 + `vision_capture_cmd` 实际命令名对齐
- [ ] 任务二放置复测语义待真实 VM 验证（T_ 色块被遮挡的检测表现）
- [ ] 3 点采样建图路径（CAPTURE_POSITIONS=3）未经端到端验证
- [ ] Lua 侧"命令间隙停止"实际表现需上机确认
- [ ] Playwright 前端 E2E 仍未补

---

## 同日续：分级日志机制 + 前端缺陷修复

**背景**：Web 日志不够详细（服务方法调用不可见、机器人/视觉 wire 收发完全没接日志）；Playwright 面板检查发现 2 个前端缺陷。

**实现**（用户确认：装饰器方案；wire 级只进 .log 文件，Web 按调试等级过滤；异常必上浮）：

1. **`logging_utils.py` `logged` 装饰器**：async 方法自动记录 调用参数 → 结果+耗时；异常记 `{method}_error`（error 级）。`self._logger` 为 None 时零开销透传。
2. **logger 全链注入**：RobotClient/VmClient（wire 级，debug）+ RobotService/VisionService/AIClient/SpeechClient（业务级，info），cli.py 装配处统一接 `gui.logger`。
3. **AgentLogger level 透传**：文件全量（含 debug）；`_normalize_dict` 显式 level 优先，老格式仍按 action 后缀推断（兼容）。
4. **前端 LogViewer DEBUG 开关**：默认隐藏 debug 级，点击"调试"显示；新建条目同样过滤。
5. **前端缺陷修复**：WaypointPanel 补删除按钮（接已存在的 DELETE API）；配置分组补 视觉/语音/任务 i18n 键（中英）。

**实测**（text_command 触发"开始装配"，机器人离线场景）：

```
info  [robot] goto_waypoint: 调用 'task_card_obs'
info  [robot] move_to: 调用 (0.0000,0.0000,0.0000)
debu  [robot] move_joint: 调用 0.0, 0.0, ...      ← .log 有，Web 默认隐藏
erro  [robot] move_joint_error: ConnectionError: AUBO 未连接 (0ms)
erro  [robot] move_to_error / goto_waypoint_error  ← 异常链完整上浮
info  [agent] task2_error: AUBO 未连接
```

**验证**：pytest 138 passed（新增 test_logging.py 6 个）；ruff 通过；npm build 通过。

**另**：LM Studio 本次意图识别返回 502，fuzzy 兜底正确判为 task2（设计行为）。

---

## 同日续二：子代理深度 review 修复（P0×3 + P1×7 + 部分 P2）

**P0 必修**：
1. `RobotClient` shield 锁提前释放（取消后 STOP 与孤儿 readline 撞车必崩）→ 锁持有到事务真正结束；连接对象局部捕获 + 代次校验（不误关重连后的新连接）；readline 超长 ValueError 捕获。
2. 同上（连接代次/事务中间换连）。
3. 同上。

**P1 应修**：
4. TTS 串行化（`_tts_lock`）+ `playback_done` 带 seq 回显一一对应（bridge 同步改），连续播报不再串话；bridge_ws 发送统一 `_bridge_send_lock`。
5. SpeechClient `_listen(ws)` 连接代次清理（快速重连不误清新连接）+ 分发队列有界（满弃最旧）。
6. orchestrator 意图判断/播报移出 `_event_lock`（busy 标志防重入），停止路径始终可达；启动前复查状态。
7. fuzzy 停止关键词优先（"停止装配"不再被"装配"截胡），移除单字"停"。
8. wake.process / VAD push_chunk 移入 executor（每 chunk 同步推理曾冻结 WS 收发）。
9. RobotClient client 模式惰性重连。

**P2 选修**：`_current_tts_cancel` 死代码删除、audio_bridge stale finally 代次校验、playback_done 后 VAD 抑制延 0.4s、无 bridge 时 TTS 返回 `played: false`、eai_bridge Timer 捕获本段进程、cancel 不再阻塞 1s、emit/后台任务异常回收、cli 退出 await agent_task。

**验证**：新增取消-停止协议完整性测试（慢 OK 设备下 cancel→STOP→HOME 无并发 readline）+ fuzzy 停止优先级测试；全量 **141 passed**；ruff 通过；真实 EAI_BOX 重部署（seq 回执）连续两次播报 3.6s/2.6s 各自正确返回。

**未处理（排期）**：VM idle 窗口改 END 行终止、httpx 长连接复用、日志批量 flush、`_wait_for_new_image` glob 优化、wait_for_asr 单等待者文档化。

---

## 同日续三：真实大模型验证 + fake-ip 根因 + 网络面板 + localhost 兼容

**背景**：此前 .env 的 `AI_BASE_URL=http://198.18.0.1:1234/v1` 全部请求 502，一度误以为 LM Studio 故障。

**根因**：`198.18.0.0/15` 是 Meta VPN（Clash 系）fake-ip 保留段，本机访问被 VPN 客户端劫持返回 502。LM Studio 实际绑定 0.0.0.0，`127.0.0.1`/`localhost` 直连正常。**.env 已改 `http://127.0.0.1:1234/v1`**（.env 不入 git，现场需同步此修正）。

**真实大模型验证**（OpenAI 库直连 localhost）：
- 图像输入确认支持：带图调用 7s 返回，`finish=stop`（任务一/二多模态前置条件成立）
- `recognize_intent("启动装配任务")` → task2（5.7s）
- `analyze_scene`（黑图）→ "画面全黑无物"（4.3s）
- `parse_assembly`（非任务卡）→ 正确走"无法识别"结构化错误路径（3.1s）
- 新增 `tests/test_ai_live.py` 冒烟测试 4 个（LM Studio 离线自动 skip），实测 4/4 通过

**localhost 地址兼容**：AIClient/SpeechClient 兼容裸主机写法（`localhost:1234` → 自动补 `http://`）；WS 地址推导正常。新增解析测试 4 个。

**本机网络面板**（NetworkPanel）：
- `host_info.get_host_ips()` 返回子网掩码
- 首页新增面板：接口类型徽章（有线(交换机)/无线/虚拟VPN）+ IP + 掩码 + 刷新，中英双语
- 实测：以太网 192.168.0.100/24（wired 优先）、WLAN 192.168.0.199/24、Meta 198.18.0.1（virtual 淡化）

**文档同步**：启动指南、design/01-config、design/06-ai 的 AI_BASE_URL 全部改 127.0.0.1 并加 fake-ip 说明。

**验证**：全量 145 passed（不含 live 4 个）；ruff 通过；npm build 通过。
