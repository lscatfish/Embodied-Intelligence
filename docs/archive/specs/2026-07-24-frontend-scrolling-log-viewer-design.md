# 前端滚动日志查看器设计

- 日期：2026-07-24
- 分支：build/agents
- 范围：为 Web GUI 增加统一滚动日志查看器（历史回看 + 实时 tail + 多服务聚合），并补齐各可控制服务的日志保存与采集。

## 1. 背景与目标

### 1.1 现状

当前日志链路（`src/embodied_agent/gui/logger.py` + `server.py`）：

- `AgentLogger` 写 JSONL 到 `data/logs/{启动时间戳}.log`，同时通过 Socket.IO 推 `log.entry` 给前端。
- 前端 `LogPanel.vue` 收 `log.entry` 塞进内存数组，`updated()` 里强制 `scrollTop = scrollHeight` 自动滚到底，仅保留最近 200 条（`logs.shift()`），刷新/重连后清空。

服务模型：

- `embodied-agent serve` 是单进程（Agent 主控 + Web GUI：FastAPI + Socket.IO + uvicorn），把 vision/robot/speech 当客户端连接，不负责拉起。
- `embodied-agent speech pc` 是独立进程（PC 语音服务，loguru 日志），手动单独启动。
- EAI_BOX 桥接（`eai_bridge.py`）通过 GUI 的 SSH 按钮（`EaiBoxPanel`）远程 start/stop，bridge 主动 WS 连 PC 语音服务 `/v1/audio`。

### 1.2 日志保存缺口

| 服务/进程 | 日志保存到文件? | 前端可见? |
|---|---|---|
| Agent 业务事件（`serve` 进程内） | ✅ JSONL `data/logs/*.log` | ✅ 实时推送（内存仅 200 条，刷新即空） |
| EAI_BOX 桥接（远端 `eai-bridge`） | ✅ 纯文本重定向到远端 `logs/eai_bridge.log` | ❌ 前端看不到 |
| PC 语音服务（`speech pc`，loguru） | ❌ 未存文件，只输出到 stderr | ❌ 前端看不到 |

### 1.3 目标

1. **历史回看 + 实时 tail**：刷新/重连后从 `data/logs/` 加载已保存历史，可往上滚动查看超过 200 条的旧记录，同时持续 tail 新日志。
2. **多服务日志聚合**：统一查看器汇总 Agent + PC 语音 + EAI_BOX 三个源的日志，按时间合并，可按来源筛选。
3. **智能滚动**：用户往上翻阅历史时不被新日志打断；滚回底部时恢复自动跟随。
4. **补齐日志保存**：PC 语音服务落文件；EAI_BOX 日志推送到 PC 落盘。

### 1.4 非目标（YAGNI）

- 不做日志文件轮转/清理（rotate）——比赛短期使用。
- 不做 EAI_BOX 历史 SSH 回补（v1）——push 落盘已覆盖 serve 启动后的历史；更早的视为非必要，后续可加 `/api/logs/eai_box/backfill`。
- 不做数据库持久化、多用户/权限、日志导出。
- 不改 `AgentLogger` 文件格式与命名（兼容老日志文件）。

## 2. 架构总览

```
┌───────────────────┐  in-process (AgentLogger.log)
│ AgentOrchestrator │ ───────────────────────────┐  source=agent
│ (serve 进程内)     │                            │
└───────────────────┘                            ▼
                                     ┌──────────────────────────────┐
┌───────────────────┐  loguru file   │  serve 进程                   │
│ speech pc 进程     │  sink ───────> │  ├─ GuiServer (FastAPI+SIO)   │
│ (loguru)          │  data/logs/    │  │   └ push_log(entry)        │
└───────────────────┘  speech_*.log  │  ├─ SpeechLogTail (tail 文件) │
                      ▲              │  │   └ 读增量 -> push_log       │
                      │              │  ├─ LogIngestServer (WS :8081) │
┌───────────────────┐  WS push       │  │   └ EAI_BOX 推入 -> 落盘+推送│
│ EAI_BOX bridge    │ ───────────────▶│  └─ REST /api/logs/* (历史读)  │
│ (loguru sink)     │ :8081          └──────────────┬───────────────┘
└───────────────────┘                                │ Socket.IO log.entry
                                                      ▼
                                     ┌──────────────────────────────┐
                                     │  前端 LogViewer.vue            │
                                     │  合并流·来源筛选·搜索·历史回看   │
                                     └──────────────────────────────┘
```

三条采集路径，统一汇入 `gui.push_log()`，前端只消费一个 `log.entry` 事件：

| 源 | 位置 | 采集方式 | 落盘文件 |
|---|---|---|---|
| Agent | serve 进程内 | 直接调用（已有 `AgentLogger`） | `data/logs/{ts}.log` |
| PC 语音 | 同机独立进程 | loguru 文件 sink + 后端 tail | `data/logs/speech_{ts}.log` |
| EAI_BOX | 远端 | bridge 推送到专用端口 :8081 | `data/logs/eai_box_{ts}.log`（PC 落盘） |

三个源都落到 PC 本地 `data/logs/`，**历史读取全部本地、不依赖 SSH**。SSH 只保留给 EAI_BOX 的 start/stop/status。文件按前缀区分源：`speech_` / `eai_box_` / 无前缀（Agent，沿用现状不改名）。

## 3. 统一日志格式

所有源归一化为同一形状，前端统一渲染：

```json
{
  "time": "2026-07-24T14:30:00.123",
  "source": "agent | speech | eai_box",
  "level": "info | warning | error | debug",
  "message": "[robot] send: MOVEJ,0.1,-0.2,...",
  "module": "robot",
  "action": "send"
}
```

- **Agent**：已有 `{time, module, action, data}`。`message = "[{module}] {action}: {data}"`；`level` 按 action 推断：`_error` 结尾 -> `error`，`_fail`/`_ignored` 结尾 -> `warning`，其余 `info`。module/action 原样保留。
- **PC 语音**：loguru 配 `serialize=True` 的 JSON sink，每条输出 `{time, level, message}`。tail 读到后补 `source="speech"`，module/action 为空。
- **EAI_BOX**：bridge 同样用 JSON sink，输出 `{time, level, message, source:"eai_box"}`，ingest 落盘 + 推送。

时间戳统一 ISO8601 毫秒，前端按 `time` 排序合并三路流。

### 3.1 归一化位置

- `AgentLogger` 文件格式**不动**（仍写 `{time, module, action, data}`）。`GuiServer.push_log` 转发 Agent 条目时补 `source/level/message`（仅 socket 推送归一化）。
- `log_reader` 读取 Agent 文件时同样归一化（老日志文件兼容）。
- speech / eai_box 条目由 tail / ingest 产生时即统一格式，直接转发。

## 4. 后端组件

### 4.1 `gui/log_ingest.py` — EAI_BOX 推送接收

```python
class LogIngestServer:
    """监听 log_ingest_port，接收 EAI_BOX bridge 推送的日志行，
    归一化 -> 追加写 data/logs/eai_box_{ts}.log -> gui.push_log()。"""
    def __init__(self, gui, port: int, log_dir: str): ...
    async def start(self) -> None        # websockets.asyncio.server.serve（同 speech 的 fallback 模式），阻塞，后台任务调用
    async def _handler(self, ws)         # 逐条消息 -> _parse -> _persist + push_log
    def _parse(self, msg) -> dict | None # JSON 解析；坏行降级为纯文本 {message:raw, level:info, source:eai_box}
    def _persist(self, entry: dict)      # 惰性建文件 eai_box_{启动ts}.log，追加 + flush
```

- 复用 `gui.push_log`（同进程同事件循环）。
- 监听 `0.0.0.0:{log_ingest_port}`，路径语义为 WS 根连接（bridge 连 `ws://{pc_host}:{port}/`）。

### 4.2 `gui/log_tail.py` — PC 语音文件 tail

```python
class FileLogTail:
    """tail 目录下最新匹配前缀的文件，周期读增量，解析后推送。
    支持轮转：检测到更新的同前缀文件 / 文件 truncate -> 重置 offset。"""
    def __init__(self, gui, log_dir: Path, prefix: str, source: str, interval: float = 0.5): ...
    async def run(self) -> None          # 循环 _tick；异常隔离不崩主循环
    async def _tick(self) -> None        # 选最新文件、读 offset 后新字节、按行切分、解析、push
```

- 用法：`FileLogTail(gui, Path(config.log_dir), "speech_", "speech")`。
- speech 重启产生新 `speech_{ts}.log` 时自动切换到新文件（按 mtime 选最新）。
- 轮询间隔 0.5s（near real-time）。

### 4.3 `gui/log_reader.py` — 历史读取 + 归一化

```python
def list_log_files(log_dir: str, source: str | None = None) -> list[dict]
    # 扫描 data/logs，按前缀分类：无前缀=agent, speech_, eai_box_。返回 [{name, source, size, mtime}]
def read_tail(log_dir, source, file=None, n=500) -> list[dict]
    # seek 从末尾反读取 n 行（不全量加载），归一化
def read_before(log_dir, source, file, before_time, limit=500) -> list[dict]
    # 取早于 before_time 的 limit 条（往前翻页游标）
def normalize(raw: dict | str, source: str) -> dict
    # 统一为 {time, source, level, message, module, action}
```

- 坏行降级为纯文本，不丢弃。
- 大文件用 `seek` 反读，不进内存全量。单次翻页 limit 上限 1000。

### 4.4 REST 路由（`routes.py` 新增，前缀 `/api`）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/logs/files?source=` | 列出日志文件（可按源过滤） |
| GET | `/api/logs/read?source=&file=&tail=500` | 取某源最新/指定文件末尾 N 条 |
| GET | `/api/logs/read_before?source=&file=&before_time=&limit=500` | 往前翻页（时间游标） |

字段名前后端严格对应（AGENTS.md 约束）。

### 4.5 Socket 事件

`log.entry` payload 升级为统一格式（向后兼容）：

```json
{"time", "source", "level", "message", "module", "action"}
```

- Agent 条目由 `GuiServer.push_log` 转发时补 `source="agent"`、按 action 推断 `level`、拼 `message`。
- speech / eai_box 条目由 tail / ingest 产生时已是统一格式，直接转发。

### 4.6 配置新增

`config.py`（AppConfig，"日志"组）：

```python
log_ingest_port: int = 8081      # EAI_BOX 日志推送接收端口
log_ingest_host: str = "0.0.0.0"
```

`speech/config.py`（SpeechConfig，Network 组，env `AUBO_SPEECH_LOG_INGEST_PORT`）：

```python
log_ingest_port: int = Field(default=8081, description="PC log ingest port for bridge push")
```

bridge 推送目标 host 复用 `bridge_target_host`。

> **部署位置（重要）**：盒子跑的是 `deploy/linux/bridge_dist/` 自包含包，不是 `src/`。故该字段须加到**两处**并保持一致：
> - `deploy/linux/bridge_dist/config.py`（部署主，盒子实际加载）
> - `src/embodied_agent/speech/config.py`（开发版，`embodied-agent speech eai-bridge` 本地测试用）
>
> 并在 `deploy/linux/bridge_dist/.env` 中保留 `AUBO_SPEECH_LOG_INGEST_PORT=8081`（PC 作为 `.env` 唯一来源，部署时直接传送到盒子后 patch `BRIDGE_TARGET_HOST`）。PC 侧 `AppConfig.log_ingest_port` 与 bridge 侧默认同为 8081，需保持一致。

### 4.7 `serve` 装配（`cli.py` `main()`）

启动 uvicorn 前追加两个后台任务：

```python
ingest = LogIngestServer(gui, port=config.log_ingest_port, log_dir=config.log_dir)
asyncio.create_task(ingest.start())
asyncio.create_task(FileLogTail(gui, Path(config.log_dir), "speech_", "speech").run())
```

ingest 端口被占用时报错并记日志，但不阻塞 serve（日志采集降级，其他功能不受影响）。

### 4.8 `eai_bridge.py` — 加 loguru WS 推送 sink

```python
class _WsLogPushSink:
    """loguru sink：把日志行通过 WS 推到 ws://{bridge_target_host}:{log_ingest_port}/。
    线程安全 queue + sender task；断线指数退避重连（cap 10s）；队列满丢弃（不阻塞音频主循环）。"""
    async def start(self) -> None       # 起 sender 任务
    def __call__(self, message)         # loguru 同步回调：序列化 JSON {time, level, message, source:eai_box} -> 入队
```

`EaiAudioBridge.run()` 里 `await sink.start(); logger.add(sink, level="INFO")`。stderr 输出保留（nohup 仍落本地 `logs/eai_bridge.log` 兜底）。

> 注：`AplayPlayer` 的 `Timer` 线程会调用 `logger`，故 sink 用线程安全 `queue.Queue`，sender 任务轮询取出（0.1s），避免跨线程问题。

### 4.9 `speech/pc_service.py` — 加 loguru 文件 sink

在 `run_pc_service()` / `create_app()` 启动时：

```python
logger.add(str(Path("data/logs") / f"speech_{datetime.now():%Y%m%d_%H%M%S}.log"),
           serialize=True, level="INFO")
```

`serialize=True` 输出 JSONL，供 tail 解析。`data/logs/` 由 sink 自动建目录。

## 5. 前端组件

### 5.1 `LogViewer.vue`（新组件，替换 `LogPanel.vue`）

**工具栏**：

- 来源筛选 chips：`[Agent] [PC语音] [EAI_BOX]`，多选，默认全选，每源带颜色（agent=蓝、speech=紫、eai_box=橙）。
- 搜索框：实时按 `message` 子串过滤（前端过滤已加载数据）。
- 自动跟随开关（默认开）。
- "N 条新"浮标：未跟随且有新日志时显示，点击跳到底部。

**日志列表**：

- 每条：`时间 [来源标签] [level] message`，`level=error` 红色、`warning` 黄色。
- 顶部"加载更早"：滚到顶部自动触发 REST `read_before`，prepend 更早的 limit 条。
- 性能：DOM 用虚拟滚动或仅渲染可见区间（可见窗口约 2000 条）；会话级内存缓冲不强制裁剪（比赛会话量级可接受）。
- 翻页范围：v1 翻页在**当前文件内**进行（每源 track 加载时的最新文件名）；当前文件耗尽显示"无更早日志"，跨文件历史不在 v1。

**智能滚动行为**（核心改进）：

- 监听 `scroll`，判断是否在底部（`scrollTop + clientHeight >= scrollHeight - threshold`）。
- 在底部 -> `autoFollow=true`，新条目自动滚到底。
- 用户往上滚 -> `autoFollow=false`，新条目不滚动，累加"N 条新"。
- 点击"N 条新"或手动滚回底部 -> 恢复 `autoFollow=true`。
- 相对当前 `LogPanel` 每次 `updated` 强制滚到底，翻阅历史时不被打断。

**数据流**：

- `mounted()`：并行 REST 拉 3 个源各 tail-500，按 `time` 合并排序渲染；订阅 `log.entry`。
- `log.entry`：按当前 source 筛选 + 搜索过滤；通过则追加；若 `autoFollow` 且在底部则滚到底，否则累加"N 条新"。
- 滚到顶部：以当前最旧条目 `time` 为 `before_time`，REST 加载更早 limit 条 prepend。
- source chip / 搜索切换：前端过滤已加载数据，不重新请求。

### 5.2 `api.js` 新增

```js
getLogFiles: (source) => request('GET', `/logs/files${source ? '?source=' + source : ''}`),
readLogTail: (source, file, tail) => request('GET', `/logs/read?source=${source}${file ? '&file=' + file : ''}&tail=${tail || 500}`),
readLogBefore: (source, file, beforeTime, limit) => request('GET', `/logs/read_before?source=${source}&file=${file}&before_time=${beforeTime}&limit=${limit || 500}`),
```

### 5.3 `App.vue` 接入

- `import LogViewer from './components/LogViewer.vue'`，`<LogPanel :logs="logs" />` 替换为 `<LogViewer />`。
- LogViewer 自管数据；`log.entry` 监听从 App 移到 LogViewer；App 的 `logs` data 字段删除。
- `LogPanel.vue` 删除。

## 6. 错误处理

- **EAI_BOX 断连**：bridge sink 断线指数退避重连（cap 10s）；重连期间日志仍在 bridge 本地 stderr 文件；前端该源无新条目流入。
- **speech 文件缺失/轮转**：tail 文件不存在则等待（每 interval 重试）；检测到新文件/truncate 重置 offset。
- **坏行**：JSON 解析失败降级为纯文本 `{message: raw, level: info}`，不丢弃。
- **大文件历史读取**：seek 反读，不全量加载；单次翻页 limit 上限 1000。
- **ingest 端口占用**：启动失败记 error 日志，不阻塞 serve；EAI_BOX 日志降级（前端该源无数据，不报错弹窗）。
- **采集任务异常隔离**：tail/ingest 的 `_tick`/`_handler` 异常记日志后继续循环，不影响 Agent/音频/GUI 主流程。
- 遵循 AGENTS.md：不过度兜底；日志采集是辅助功能，其故障隔离降级并记日志，而非静默吞掉或拖垮主进程。

## 7. 测试

- **单元**（`tests/test_log_viewer.py`）：
  - `log_reader.normalize`：agent/speech/eai_box 各格式 -> 统一形状；坏行降级。
  - `log_reader.read_tail`：写 N 行 JSONL 取末尾 M；大文件不全量。
  - `log_reader.read_before`：时间游标翻页正确。
  - `log_reader.list_log_files`：按前缀分类。
  - `FileLogTail`：写增量 -> 捕获推送；truncate -> 重置；新文件 -> 切换。
  - `LogIngestServer._parse`：各类消息解析。
- **集成**：
  - 起 `LogIngestServer` + 写 speech 文件 + tail -> 端到端 `push_log` 被调用。
  - mock bridge WS client 推送 -> ingest 落盘 + 推送。
- **前端**：Playwright E2E（devlog 遗留项）- 加载历史、source 筛选、搜索、自动跟随/暂停、往前翻页。标记为后续。
- **回归**：现有 57 测试不回归；`uv run pytest tests/ -v` + `uv run ruff check src/ tests/`。

## 8. 文件清单

### 新增

- `src/embodied_agent/gui/log_ingest.py`
- `src/embodied_agent/gui/log_tail.py`
- `src/embodied_agent/gui/log_reader.py`
- `src/embodied_agent/gui/frontend/src/components/LogViewer.vue`
- `tests/test_log_viewer.py`
- `docs/devlog/2026-07/2026-07-24-frontend-scrolling-log-viewer.md`（开发日志，AGENTS.md 要求）

### 修改

- `src/embodied_agent/gui/routes.py`（+3 路由）
- `src/embodied_agent/gui/server.py`（`push_log` 归一化 Agent 条目）
- `src/embodied_agent/config.py`（+`log_ingest_port`/`log_ingest_host`）
- `src/embodied_agent/speech/config.py`（+`log_ingest_port`，开发同步）
- `deploy/linux/bridge_dist/config.py`（+`log_ingest_port`，**部署主**）
- `deploy/linux/bridge_dist/.env`（保留 `AUBO_SPEECH_LOG_INGEST_PORT=8081`，PC 编辑后部署）
- `deploy/linux/bridge_dist/README.md`（环境变量表 + 日志推送说明）
- `src/embodied_agent/cli.py`（serve 装配 ingest + tail）
- `src/embodied_agent/speech/eai_bridge.py`（+WS push sink，开发同步）
- `deploy/linux/bridge_dist/eai_bridge.py`（+WS push sink，**部署主**）
- `src/embodied_agent/speech/pc_service.py`（+file sink）
- `src/embodied_agent/gui/frontend/src/api.js`（+3 方法）
- `src/embodied_agent/gui/frontend/src/App.vue`（LogPanel -> LogViewer）

### 删除

- `src/embodied_agent/gui/frontend/src/components/LogPanel.vue`

### 部署侧

- 重新部署：`python deploy/linux/remote_deploy.py user@host deploy`。scp 重新传 bridge_dist + `setup.sh` 建虚环境装依赖。**无新依赖**（websockets/loguru 已在 requirements.txt），pip 步骤为 no-op；盒子无外网时 `setup.sh` 自动走主机 18080 代理（`SSH_CONNECTION` 探测），不触发新下载。
- 需确认 PC 端口 8081 未占用、防火墙放行（比赛内网）；bridge 侧 `AUBO_SPEECH_LOG_INGEST_PORT` 与 PC `log_ingest_port` 默认同为 8081。

## 9. 风险与权衡

- **EAI_BOX 推送需重新部署 bridge_dist**：`eai_bridge.py` 改动后用 `remote_deploy.py deploy` 重新推送；deps 不变，pip no-op。
- **py310 兼容**：bridge 跑 Python 3.10；sink 仅用 asyncio/queue/json/websockets，已有 `from __future__ import annotations`，无 3.11+ 特性。
- **PC 宕机期间 EAI_BOX 日志不在 PC 文件**：bridge 本地 stderr（nohup 路径）或 journald（systemd 路径）兜底，v1 不做 SSH 回补。
- **专用端口 8081**：部署时确认未占用、防火墙放行（比赛内网）。
- **bridge loguru sink 跨线程调用**：`AplayPlayer` 的 `Timer` 线程会打日志 -> 用线程安全 `queue.Queue`。
- **speech tail 0.5s 轮询**：微小延迟，可接受；如需更实时可改 push（见 §1.4 非目标，v1 不做）。
- **`read_before` 时间游标**：同毫秒条目可能出现轻微重复/跳过，v1 可接受。
