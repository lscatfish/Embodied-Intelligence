# Web 前端（GUI）详细设计

> **实现演进说明（2026-07-26）**：本文档已按当前代码重写。核心改动包括：
>
> - **配置热更新**：保存即同步运行时内存，结构性参数返回 `restart_required` 提示前端弹窗；
> - **预检真实探活**：机器人 `GETPOSE`、视觉 `PING/ERROR`、语音 WS 状态 + `/health`；原 `is_connected` 假检测已废弃；
> - **Debug 独立页**：`/api/debug/*` 只读调用各服务对象，与业务路由隔离；
> - **PIPE 根因修复**：本地语音服务 / PC 代理启动全部改为文件重定向，彻底避免 Windows 管道无人消费导致 loguru 写阻塞、事件循环冻结；
> - **EAI_BOX 一键部署**：改为 paramiko + systemd 用户服务，PC 代理同样走文件重定向。
>
> 事故排查与演进细节见 `docs/devlog/2026-07-25-语音卡死与GUI修复.md`。

## 概述

Web GUI 是比赛时的展示界面 + 调试工具，通过浏览器访问。

**核心功能：**

1. 实时状态展示（Agent 状态、各模块连接）
2. 日志流（每步操作、每模块收发、时间戳；聚合 Agent / PC 语音 / EAI_BOX 三源）
3. 配置面板（分组编辑 + 保存到 `.env`，保存即热更新运行时内存）
4. **机器人点位管理**（示教保存、命名、持久化到文件）
5. 图片预览（最新拍照；ETag + 304 缓存校验）
6. 预检面板（真实探活，启动前检查设备）
7. 任务进度（装配第几步/共几步）
8. **文字输入备用**（语音不可用时，文字直接送大模型判断）
9. **AI 盒子部署配置**（输入 IP/用户名/密码，一键部署拉起语音 bridge）
10. **Debug 独立页**（模块级调试：视觉探活/检测/拍照，后续可扩展机械臂/语音/AI）

## 技术选型

| 项目 | 选择 | 说明 |
|------|------|------|
| 后端 | FastAPI | 已有依赖 |
| 实时通信 | Socket.IO（python-socketio 后端 + socket.io-client 前端） | 状态推送、日志流 |
| 前端框架 | Vue 3 + Vite | npm 构建，组件化 |
| 路由 | Vue Router（hash 模式） | `/`、`/calibration`、`/debug`、`/logs` |
| UI 库 | 先跑通结构，后续加（Element Plus 或 Naive UI） | 先功能后美观 |
| 样式 | 简单 CSS | 结构优先 |
| 持久化 | JSON 文件 + `.env` | 点位、配置写文件，掉电不丢 |

### 前端开发流程

```bash
cd src/embodied_agent/gui/frontend
npm install
npm run dev      # 开发模式（热更新，代理到后端 8080）
npm run build    # 构建到 dist/，FastAPI 静态 serve
```

## 机器人点位管理

### 需求

- 工作台划分为固定区域：任务卡区、源区（方块）、目标区（托盘）
- 每个区域有预设的机器人拍照位/观察位
- 调试时用示教器手动移动机器人到目标位置
- 在 Web 页面点击"获取当前位置" → 读取 `GETPOSE` → 保存到文件
- 支持自定义新建点位名称
- **多给扩展位**，后续可能增加各种位置
- **必须写文件**，不能只存内存（掉电不丢）
- 坐标解算、任务执行都从文件读取这些点位

### 点位文件结构

```json
// data/waypoints.json
{
  "home": {"x": 0.0, "y": -0.2, "z": 0.15, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "原点/拍照位"},
  "scene_obs": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "任务一场景拍照位（待示教）"},
  "task_card_obs": {"x": 0.1, "y": -0.3, "z": 0.12, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "任务二卡拍照区"},
  "source_area_obs": {"x": 0.2, "y": -0.1, "z": 0.15, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "源区观察位"},
  "target_area_obs": {"x": 0.3, "y": 0.1, "z": 0.15, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "目标区观察位"},
  "source_area_left": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "源区左斜采样位（待示教）"},
  "source_area_right": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "源区右斜采样位（待示教）"},
  "target_area_left": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "目标区左斜采样位（待示教）"},
  "target_area_right": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "目标区右斜采样位（待示教）"},
  "safe_position": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "安全避让位（待示教）"},
  "spare_1": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "扩展位1"},
  "spare_2": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "扩展位2"},
  "spare_3": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "扩展位3"},
  "spare_4": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "扩展位4"}
}
```

### WaypointManager 类

```python
class WaypointManager:
    """机器人点位管理。持久化到 data/waypoints.json。"""

    def __init__(self, file_path: str = "data/waypoints.json"):
        self._path = file_path
        self._waypoints = self._load()

    def _load(self) -> dict:
        """从文件加载。文件不存在则用默认模板。"""

    def save(self) -> None:
        """写入文件（每次修改后立即调用）。"""

    def get(self, name: str) -> RobotPose | None:
        """获取指定名称的点位。"""

    def set(self, name: str, pose: RobotPose, note: str = "") -> None:
        """保存点位 + 立即写文件。"""

    def create(self, name: str, note: str = "") -> None:
        """新建一个空点位（待示教）。"""

    def delete(self, name: str) -> None:
        """删除点位。"""

    def list_all(self) -> dict:
        """列出所有点位（供 GUI 渲染）。"""

    def capture_current(self, name: str, robot: RobotClient, note: str = "") -> RobotPose:
        """从机器人读取当前位姿，保存到指定名称。"""
        pose = robot.get_pose()
        self.set(name, pose, note)
        return pose
```

### GUI 点位面板

```
┌─────────────────────────────────────────────────────────────┐
│  📍 机器人点位管理                                            │
│                                                             │
│  名称            X      Y      Z     备注        操作        │
│  ─────────────────────────────────────────────────────────  │
│  home           0.00  -0.20   0.15   原点/拍照位  [前往][覆盖]│
│  scene_obs      0.00   0.00   0.00   任务一场景   [前往][覆盖]│
│  task_card_obs  0.10  -0.30   0.12   任务二卡     [前往][覆盖]│
│  source_area    0.20  -0.10   0.15   源区观察     [前往][覆盖]│
│  target_area    0.30   0.10   0.15   目标区观察   [前往][覆盖]│
│  spare_1        0.00   0.00   0.00   扩展位1     [前往][覆盖]│
│  ...                                                        │
│                                                             │
│  新建点位名称: [____________]  备注: [____________]           │
│  [新建] [获取当前位置并保存]                                   │
│                                                             │
│  说明：先用示教器移动机器人到目标位置，再点击"获取当前位置并保存" │
└─────────────────────────────────────────────────────────────┘
```

操作说明：

- **[获取当前位置并保存]**：调 `GETPOSE` → 写入选中名称 → 保存文件
- **[前往]**：发送 `MOVEJ` 到该点位（调试用）
- **[覆盖]**：用当前机器人位置覆盖该点位
- **[新建]**：创建新的空点位名称

## 文字输入备用

语音不可用时，Web 页面提供文字输入框，文字直接送大模型做意图判断（和 ASR 输出走同一条路）：

```
┌─────────────────────────────────────────┐
│  💬 文字指令（语音备用）                   │
│  [________________________] [发送]       │
│                                         │
│  输入文字 → 等同于 ASR 识别结果           │
│  → 送大模型判断意图 → 执行对应任务        │
└─────────────────────────────────────────┘
```

实现：前端 POST `/api/text_command` → 后端调 `orchestrator.handle_text_command(text)` → 和语音走完全相同的后续流程。

## 配置面板与热更新

配置页读取后端 `config.to_groups()` 按分组渲染（网络、AI 大模型、坐标解算、运动参数、视觉、语音、任务、日志）。保存时：

1. `POST /api/config` 先 `config.update(data)` + `config.save()` 写 `.env`（只更新已知字段，保留注释与未知行如 `AUBO_SPEECH_*`）；
2. 再调用 `gui._orchestrator.ctx.apply_config(set(req.data))`，把最新值同步到运行时服务对象；
3. 返回 `restart_required` 字段，前端 `HomeView.vue` 检测到非空时 `alert` 提示用户哪些项需重启后生效。

```python
@router.post("/config")
async def update_config(req: ConfigUpdateRequest):
    config.update(req.data)
    config.save()
    restart_required: list[str] = []
    if gui._orchestrator:
        restart_required = await gui._orchestrator.ctx.apply_config(set(req.data))
    return {"ok": True, "restart_required": restart_required}
```

**热更新生效范围**（`AgentContext.apply_config`）：

- AI 大模型标量（model / max_tokens / temperature / timeout / api_key / base_url）立即生效，连接参数变化时重建底层 `AsyncOpenAI`；
- 语音服务地址变化时断开当前 WS，靠自动重连接新地址；
- 视觉 host/port/timeout/image_dir 变化时断开并自动重连一次；
- 机器人 client 模式断开即由下条命令锁内惰性重连；server 模式返回 `False`，需重启；
- `compensation_*` 仅在用户显式修改时同步到 `transform`（`offset.json` 运行时偏移优先）；
- 结构性参数（`robot_mode`、`web_port`、`log_ingest_port`）无法热更新，直接加入 `restart_required`。

## 预检面板

预检不再依赖 socket 对象的 `is_connected`（TCP 半开连接盲区），而是真实收发往返 / HTTP health：

| 模块 | 探活方式 | 失败提示 |
|------|----------|----------|
| 机器人 | `RobotService.probe()` → `GETPOSE` 真实往返（只读无副作用） | `robot_mode == "client"`：核对 `robot_host:robot_port` 与臂上 Lua 服务端脚本；`server`：核对 Lua 脚本 `SERVER_IP` 指向本机 |
| 视觉 | `VisionService.probe()` → 发送无害非法命令（协议 4.3 保证 `ERROR` 回执），失败会断开假连接 | 核对 `vision_host:vision_port` 与 VisionMaster 服务 |
| 语音 | 先取 `ctx.speech.is_connected`，失败再用 `/api/speech/status` 兜底 `/health` | 服务未就绪 / 不可达 |

前端预检按钮触发 `precheck_run` Socket.IO 事件或 `POST /api/precheck`，后端 `_run_precheck` 返回 `{items: [{name, ok, msg}]}`。

## Debug 独立页

Debug 页与业务路由完全独立，只读调用各服务对象的公开方法，不改业务状态。

**后端路由**（`src/embodied_agent/gui/debug_routes.py`）：

| 方法 | 路径 | 说明 | 特殊状态码 |
|------|------|------|------------|
| POST | `/api/debug/vision/probe` | 视觉真实探活 | Agent 未启动 503 |
| POST | `/api/debug/vision/detect` | 裸检测指定颜色，返回 VM 原始结果 | 通信失败 502 |
| POST | `/api/debug/vision/capture` | 触发 `CAPTURE` 拍照，返回新照片文件名 | 通信失败 502 / 未等到图 502 |

所有端点在 `AgentOrchestrator` 未注入时统一返回 **503**；VM 通信异常统一返回 **502**。

**前端**（`frontend/src/views/DebugView.vue`）：视觉卡片提供"探活"、"拍照"、六色"裸检测"，结果以表格和图片展示；拍照 URL 使用 `/api/images/{filename}`，依赖 ETag 自动刷新。

## AI 盒子（EAI_BOX）部署配置

EAI_BOX 没有网络，通过 SSH（paramiko 密码认证）一键部署语音 bridge。

```
┌─────────────────────────────────────────────────────────────┐
│  🔊 AI 盒子（EAI_BOX）配置                                   │
│                                                             │
│  IP:       [192.168.1.153]                                  │
│  用户名:   [root]                                           │
│  密码:     [bst2025]                                        │
│                                                             │
│  [测试连接]  [部署语音服务]  [启动服务]  [停止服务]  [检查状态] │
│                                                             │
│  状态: 🟢 bridge 运行中                                     │
│  步骤: ✓ 传输文件 ✓ 安装依赖 ✓ 写 systemd unit ...            │
└─────────────────────────────────────────────────────────────┘
```

前端 `EaiBoxPanel.vue` 将 IP/用户名/密码持久化到 `localStorage`（keys：`eaiBox.ip`、`eaiBox.user`、`eaiBox.password`），切页/刷新不丢失。

后端部署流程（`EaiBoxDeployer.deploy`）：

1. SSH 密码连接；
2. 自动探测 PC IP 并拉起 PC 代理 `proxy.py :18080`（盒子安装走 PC 代理，不直接使用盒子网络）；
3. 通过 SFTP 传输 `deploy/linux/bridge_dist` 文件（Windows CRLF 自动转 LF，保留可执行权限）；
4. 执行 `setup.sh` 安装依赖；
5. 写 `.env` 并 patch `AUBO_SPEECH_BRIDGE_TARGET_HOST` 为 PC IP；
6. 安装 systemd 用户服务 `eai-bridge.service`（`Restart=always`），启用并启动；
7. `enable-linger` 使 SSH 断开后服务仍运行。

PC 代理启动同样使用文件重定向（`_spawn_with_file_log`），日志写入 `data/logs/proxy_console_*.log`，避免 PIPE 阻塞。

## 本地语音服务管理

`LocalSpeechServiceManager` 负责在 PC 本机启动/停止 `embodied-agent speech pc`。

### 启动：绝不用 PIPE

```python
def _spawn_with_file_log(cmd: list[str], log_path: Path, cwd: str | None = None) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(log_path, "a", encoding="utf-8")
    proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, cwd=cwd)
    proc.console_log_path = log_path
    proc.console_log_file = fh
    return proc
```

原因：Windows 管道缓冲区满后，若读端不消费，子进程 `loguru` 写 `stderr` 会永久阻塞，导致整个事件循环冻结。四次语音"播放黑洞"事故的终局根因已被 `loop_dump` 栈转储实锤（事件循环主线程卡在 `loguru` write）。

`LocalSpeechServiceManager.start()` 将 `stdout/stderr` 重定向到 `data/logs/speech_console_*.log`，启动失败时读文件尾部获取诊断信息，停止时关闭日志句柄。

### 停止：按端口反查 PID

```python
def stop(self) -> dict:
    if self._proc is not None:
        self._stop_proc()          # 终止 uv run 启动器
    killed, detail = self._kill_by_port()   # 再杀真正占端口的进程树
    ...
```

`uv run` 的 python 子进程在启动器被杀后会变成孤儿（Windows 无信号转发），因此必须按监听端口反查 PID 并杀进程树：

- Windows：`netstat -ano` 解析本地监听端口 → `taskkill /PID <pid> /T /F`
- POSIX：`lsof -ti :<port>` → `kill -TERM <pid>`

### 状态

`/api/speech/status` 返回：

```json
{"ok": true, "running": true, "reachable": true, "ready": true,
 "url": "http://192.168.1.153:8765", "msg": "已就绪"}
```

前端 `SpeechServicePanel.vue` 从 `groups['语音'].speech_url` 读取地址，并以 `status.url` 兜底。

## 日志系统

### 要求

- 全项目统一日志，每个模块的收发、操作、返回值都记录
- 时间戳精确到毫秒
- 按动作打日志（不是按模块）
- **必须保存到文件**
- 文件命名：按启动时间，如 `data/logs/20260722_143000.log`

### 三源聚合

| 来源 | 文件前缀 | 采集方式 |
|------|----------|----------|
| Agent | 无前缀（如 `20260722_143000.log`） | `AgentLogger` 直接写 + `push_log` |
| PC 语音 | `speech_` | `FileLogTail` 周期 tail `data/logs/speech_*.log` |
| EAI_BOX | `eai_box_` | `LogIngestServer` 接收 bridge WebSocket 推送 |

`log_reader.py` 统一归一化为 `{time, source, level, message, module, action}`，并提供 `/api/logs/files`、`/api/logs/read`、`/api/logs/read_before` 供日志页翻页查看。

### LogIngestServer 任务持有

```python
async def main() -> None:
    ...
    ingest_task = asyncio.create_task(
        LogIngestServer(gui, port=config.log_ingest_port, log_dir=config.log_dir).start()
    )
    tail_task = asyncio.create_task(FileLogTail(gui, Path(config.log_dir), "speech_", "speech").run())
```

`asyncio` 对 task 只持弱引用，裸 `create_task` 会被 GC 提前回收，导致日志采集无声死掉。`cli.py` 的 `serve()` 将采集任务作为局部变量持有直到进程退出。`LogIngestServer._handler` 对 `ConnectionClosedError` 只打印单行 info，避免 bridge 退出/重连时堆栈噪音。

### 日志格式（JSONL）

```json
{"time": "2026-07-22T14:30:00.123", "module": "robot", "action": "send", "data": "MOVEJ,0.1,-0.2,0.15,1,0,0,0"}
{"time": "2026-07-22T14:30:00.456", "module": "robot", "action": "recv", "data": "OK"}
{"time": "2026-07-22T14:30:01.000", "module": "vision", "action": "send", "data": "RED"}
{"time": "2026-07-22T14:30:01.500", "module": "vision", "action": "recv", "data": "BRANCH;1;RED;(40.200;-15.300;2.100);"}
{"time": "2026-07-22T14:30:02.000", "module": "ai", "action": "request", "data": "intent: 启动装配任务"}
{"time": "2026-07-22T14:30:04.500", "module": "ai", "action": "response", "data": "2"}
{"time": "2026-07-22T14:30:05.000", "module": "agent", "action": "state_change", "data": "idle → task2"}
```

### AgentLogger 类

```python
class AgentLogger:
    """统一日志。写文件 + 推送 GUI。"""

    def __init__(self, log_dir: str = "data/logs", gui=None):
        # 文件命名：启动时间
        filename = f"{datetime.now():%Y%m%d_%H%M%S}.log"
        self._file = open(f"{log_dir}/{filename}", "a", encoding="utf-8")
        self._gui = gui

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        """记录一条日志。写文件 + 推送 Socket.IO。"""
        entry = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "module": module,
            "action": action,
            "data": data,
            "level": level,
        }
        self._file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._file.flush()
        # 同时推送 GUI
        if self._gui:
            self._gui.push_log(entry)
```

## 通信协议（前后端对应）

### Socket.IO 事件（后端 → 前端）

| 事件 | payload | 说明 |
|------|---------|------|
| `state.update` | `{state: "idle"}` | Agent 状态变更 |
| `log.entry` | `{time, source, level, message, module, action}` | 日志条目 |
| `robot.progress` | `{step: 3, total: 6, info: "红→黄"}` | 装配进度 |
| `vision.result` | `{command, objects: [...]}` | 视觉检测结果 |
| `speech.event` | `{type: "wakeup.detected"}` | 语音事件透传 |
| `precheck.result` | `{items: [{name, ok, msg}]}` | 预检结果 |
| `image.new` | `{path, timestamp}` | 新拍照图片 |
| `waypoint.update` | `{name, pose}` | 点位更新通知 |

### Socket.IO 事件（前端 → 后端）

| 事件 | payload | 说明 |
|------|---------|------|
| `connect` | — | 连接时后端主动推送当前 `state.update` |
| `task_abort` | — | 中止当前任务 |
| `precheck_run` | — | 触发预检 |

### REST API（前端 → 后端）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/config` | 获取当前配置（分组） |
| POST | `/api/config` | 更新配置 + 保存到 `.env`，返回 `restart_required` |
| GET | `/api/waypoints` | 获取所有点位 |
| POST | `/api/waypoints/capture` | 获取当前位置并保存 `{name, note}` |
| POST | `/api/waypoints/create` | 新建点位 `{name, note}` |
| POST | `/api/waypoints/goto` | 移动到指定点位 `{name}` |
| DELETE | `/api/waypoints/{name}` | 删除点位 |
| POST | `/api/text_command` | 文字指令 `{text}` → 走意图判断 |
| POST | `/api/task/abort` | 中止任务 |
| POST | `/api/precheck` | 触发预检（真实探活） |
| GET | `/api/speech/status` | 本地语音服务状态 |
| POST | `/api/speech/start` | 启动本地语音服务 |
| POST | `/api/speech/stop` | 停止本地语音服务 |
| GET | `/api/images` | 图片列表 |
| GET | `/api/images/{filename}` | 单张图片（ETag + `Cache-Control: no-cache`，支持 304） |
| GET | `/api/logs/files` | 日志文件列表（可选 `source` 过滤） |
| GET | `/api/logs/read` | 日志尾部（`source`、`file`、`tail`） |
| GET | `/api/logs/read_before` | 往前翻页（`before_time` 游标） |
| GET | `/api/zones` | 四个拍照区点位 |
| POST | `/api/zones/save` | 把当前位姿保存为拍照区点位 |
| POST | `/api/zones/goto` | 移动到拍照区点位 |
| POST | `/api/calibration/detect` | 校核页裸检测 |
| POST | `/api/calibration/check/start` | 开始 pick/place 校核 |
| POST | `/api/calibration/sample` | 保存校核样本 |
| GET | `/api/calibration/samples` | 样本列表 |
| DELETE | `/api/calibration/samples/{sample_id}` | 删除样本 |
| GET | `/api/calibration/offset` | 当前固定偏移 |
| POST | `/api/calibration/apply` | 计算平均偏移并生效 |
| GET | `/api/eai_box/env` | 读取 bridge_dist `.env` |
| POST | `/api/eai_box/env` | 保存 bridge_dist `.env` |
| POST | `/api/eai_box/test` | 测试 AI 盒子 SSH 连接 `{ip, user, password}` |
| POST | `/api/eai_box/deploy` | 一键部署 bridge_dist + systemd |
| POST | `/api/eai_box/start` | 启动 systemd 服务 |
| POST | `/api/eai_box/stop` | 停止 systemd 服务 |
| POST | `/api/eai_box/status` | 检查 systemd 服务状态 |
| GET | `/api/host/ips` | 本机候选 IP 列表 |
| POST | `/api/debug/vision/probe` | Debug：视觉探活 |
| POST | `/api/debug/vision/detect` | Debug：视觉裸检测 `{color}` |
| POST | `/api/debug/vision/capture` | Debug：视觉拍照 |

## 界面布局

```
┌─────────────────────────────────────────────────────────────┐
│  具身智能 Agent 控制台           [🌐 中文/English]  [系统状态: 🟢]│
│  [首页] [校核] [调试] [日志]                                  │
├─────────────────────────────────────────────────────────────┤
│                                                             │
│  ┌─────────────┐ ┌─────────────┐ ┌─────────────┐          │
│  │ 🦾 机器人    │ │ 📷 视觉     │ │ 🎤 语音     │          │
│  │ 已连接       │ │ 已连接       │ │ 已连接       │          │
│  └─────────────┘ └─────────────┘ └─────────────┘          │
│  ┌─────────────┐ ┌─────────────────────────────────┐       │
│  │ 🧠 AI 模型   │ │  📋 任务进度                     │       │
│  │ qwen3.5 Q8  │ │  状态: 执行任务二  进度: 3/6      │       │
│  └─────────────┘ └─────────────────────────────────┘       │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  📋 实时日志（自动滚动）                                │   │
│  │  [14:30:01.123] [robot] send: MOVEJ,0.1,-0.2,...     │   │
│  │  [14:30:01.456] [robot] recv: OK                     │   │
│  │  [14:30:02.000] [vision] send: RED                   │   │
│  │  [14:30:02.500] [vision] recv: BRANCH;1;RED;...      │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌──────────────────────────┐ ┌────────────────────────┐   │
│  │  💬 文字指令（语音备用）    │ │  🖼️ 图片预览           │   │
│  │  [__________] [发送]      │ │  [最新拍照]             │   │
│  └──────────────────────────┘ └────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  📍 机器人点位管理                                     │   │
│  │  home          0.00 -0.20 0.15  原点     [前往][覆盖] │   │
│  │  task_card_obs 0.10 -0.30 0.12  任务卡   [前往][覆盖] │   │
│  │  source_area   0.20 -0.10 0.15  源区     [前往][覆盖] │   │
│  │  ...                                                  │   │
│  │  新建: [____] 备注: [____] [新建] [获取当前位置并保存]  │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  ⚙️ 配置面板                              [保存到本地] │   │
│  │  [网络] [AI] [坐标解算] [运动] [视觉] [语音]  ← 分组标签│   │
│  │  ...                                                  │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  🔊 AI 盒子配置                                       │   │
│  │  IP: [192.168.1.153] 用户: [root] 密码: [****]       │   │
│  │  [测试连接] [部署服务] [启动服务] [停止服务] [检查状态] │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  🎤 本地语音服务                                       │   │
│  │  URL: http://192.168.1.153:8765  [启动] [停止] [刷新]  │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  🔍 预检                                    [重新检测] │   │
│  │  ✓ 机器人  ✓ 视觉  ✓ 语音  ✓ AI  ✓ 光源  ✓ 吸盘     │   │
│  └─────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────┘
```

## 编码原则

- **面向对象**：所有模块都是类，函数名简单易懂
- **功能化**：一个方法做一件事（和视觉模块一样）
- **已有业务逻辑非必要不重构**
- **前后端通信严格对应**：API 路径、字段名、事件名一一对应
- **路由实例每次新建**：`create_router(gui, config, calibration)` 每次调用返回新的 `APIRouter`，禁止模块级共享实例，避免测试/重复启动时闭包污染

## 文件结构

```
src/embodied_agent/gui/
├── __init__.py
├── server.py             # GuiServer（FastAPI + Socket.IO）
├── routes.py             # 业务 REST API 路由（create_router 每次新建实例）
├── debug_routes.py       # Debug 页 REST API 路由（/api/debug/*）
├── waypoint.py           # WaypointManager（点位管理）
├── logger.py             # AgentLogger（Agent 日志写文件 + 推 GUI）
├── log_reader.py         # 日志历史读取与归一化
├── log_ingest.py         # EAI_BOX WebSocket 日志推送接收
├── log_tail.py           # PC 语音日志文件 tail
├── speech_service.py     # 本地 PC 语音服务生命周期管理
├── eai_deploy.py         # EAI_BOX paramiko/systemd 一键部署 + 文件重定向工具
├── env_file.py           # bridge_dist .env 读写
├── host_info.py          # 本机 IP 探测与排序
└── frontend/             # Vue 3 + Vite 前端项目
    ├── package.json
    ├── vite.config.js    # dev 代理到后端 8080
    ├── index.html
    ├── src/
    │   ├── main.js       # Vue 入口
    │   ├── App.vue       # 根组件（顶部导航 + Socket 连接状态）
    │   ├── router/       # Vue Router（首页/校核/调试/日志）
    │   ├── socket.js     # Socket.IO 连接封装
    │   ├── api.js        # REST API 调用封装
    │   ├── views/
    │   │   ├── HomeView.vue
    │   │   ├── CalibrationView.vue
    │   │   ├── DebugView.vue      # 模块级调试页
    │   │   └── LogsView.vue
    │   └── components/
    │       ├── StatusBar.vue       # 顶部状态栏（各模块连接状态）
    │       ├── TaskProgress.vue    # 任务进度
    │       ├── LogPanel.vue        # 实时日志（自动滚动）
    │       ├── TextCommand.vue     # 文字指令输入（语音备用）
    │       ├── ImagePreview.vue    # 图片预览
    │       ├── WaypointPanel.vue   # 机器人点位管理
    │       ├── ConfigPanel.vue     # 配置面板（分组 + 保存）
    │       ├── PrecheckPanel.vue   # 预检面板
    │       ├── SpeechServicePanel.vue  # 本地语音服务起停
    │       ├── EaiBoxPanel.vue     # AI 盒子 SSH 部署配置
    │       ├── EaiBoxEnvPanel.vue  # AI 盒子 .env 编辑
    │       └── NetworkPanel.vue    # 本机 IP/网络提示
    └── dist/             # npm run build 输出（FastAPI 静态 serve）

data/
├── waypoints.json        # 机器人点位（持久化）
├── logs/                 # 日志文件（按启动时间命名）
│   ├── 20260722_143000.log
│   ├── speech_20260722_143000.log
│   ├── eai_box_20260722_143000.log
│   └── proxy_20260722_143000.log
└── images/               # 拍照图片
```
