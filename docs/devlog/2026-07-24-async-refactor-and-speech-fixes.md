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
