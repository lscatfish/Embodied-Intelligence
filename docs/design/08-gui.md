# Web 前端（GUI）详细设计

> ⚠️ **实现演进说明（2026-07-24）**：本文档描述的是同步架构时期的设计。当前实现为
> **asyncio 原生 + 服务对象/任务对象** 架构——职责划分仍有效，具体类签名以代码
> （`src/embodied_agent/`）与 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md` 为准。


## 概述

Web GUI 是比赛时的展示界面 + 调试工具，通过浏览器访问。

**核心功能：**
1. 实时状态展示（Agent 状态、各模块连接）
2. 日志流（每步操作、每模块收发、时间戳）
3. 配置面板（所有参数可编辑 + 保存到本地文件）
4. **机器人点位管理**（示教保存、命名、持久化到文件）
5. 图片预览（最新拍照）
6. 预检面板（启动前检查所有设备）
7. 任务进度（装配第几步/共几步）
8. **文字输入备用**（语音不可用时，文字直接送大模型判断）
9. **AI 盒子部署配置**（输入 IP/用户名/密码，一键部署拉起语音服务）

## 技术选型

| 项目 | 选择 | 说明 |
|------|------|------|
| 后端 | FastAPI | 已有依赖 |
| 实时通信 | Socket.IO（python-socketio 后端 + socket.io-client 前端） | 状态推送、日志流 |
| 前端框架 | Vue 3 + Vite | npm 构建，组件化 |
| UI 库 | 先跑通结构，后续加（Element Plus 或 Naive UI） | 先功能后美观 |
| 样式 | 先简单 CSS，后续打磨 | 结构优先 |
| 持久化 | JSON 文件 | 点位、配置写文件，掉电不丢 |

### 前端开发流程

```bash
cd src/embodied_agent/gui/frontend
npm install
npm run dev      # 开发模式（热更新，代理到后端 8080）
npm run build    # 构建到 dist/，FastAPI 静态 serve
```

## 机器人点位管理（重要）

### 需求

- 工作台划分为固定区域：任务卡区、源区（方块）、目标区（托盘）
- 每个区域有预设的机器人拍照位/观察位
- 调试时用示教器手动移动机器人到目标位置
- 在 Web 页面点击"获取当前位置" → 读取 GETPOSE → 保存到文件
- 支持自定义新建点位名称
- **多给扩展位**，后续可能增加各种位置
- **必须写文件**，不能只存内存（掉电不丢）
- 坐标解算、任务执行都从文件读取这些点位

### 点位文件结构

```json
// data/waypoints.json
{
  "home": {"x": 0.0, "y": -0.2, "z": 0.15, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "原点/拍照位"},
  "task_card_obs": {"x": 0.1, "y": -0.3, "z": 0.12, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "任务卡观察位"},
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
│  task_card_obs  0.10  -0.30   0.12   任务卡观察   [前往][覆盖]│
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
- **[获取当前位置并保存]**：调 GETPOSE → 写入选中名称 → 保存文件
- **[前往]**：发送 MOVEJ 到该点位（调试用）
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

实现：前端 POST `/api/text_command` → 后端调 `judge_intent(text, ai)` → 和语音走完全相同的后续流程。

## AI 盒子部署配置

EAI_BOX 没有网络，需要通过 SSH 部署语音服务。已有 Python 脚本实现离线部署（`deploy/linux/`）。

```
┌─────────────────────────────────────────────────────────────┐
│  🔊 AI 盒子（EAI_BOX）配置                                   │
│                                                             │
│  IP:       [192.168.1.153]                                  │
│  用户名:   [root]                                           │
│  密码:     [bst2025]                                        │
│                                                             │
│  [测试连接]  [部署语音服务]  [启动服务]  [检查状态]            │
│                                                             │
│  状态: 🟢 语音服务运行中 (http://192.168.1.153:8765)         │
│  日志: ARM speech real service listening on 0.0.0.0:8765    │
└─────────────────────────────────────────────────────────────┘
```

操作：
- **[测试连接]**：SSH 连接测试
- **[部署语音服务]**：调用 `deploy/linux/` 的部署脚本，通过 SSH 推送文件
- **[启动服务]**：SSH 执行 `python3 tools/arm_speech_service/server.py --provider real --host 0.0.0.0 --port 8765`
- **[检查状态]**：HTTP GET `/health`

## 日志系统

### 要求

- 全项目统一日志，每个模块的收发、操作、返回值都记录
- 时间戳精确到毫秒
- 按动作打日志（不是按模块）
- **必须保存到文件**
- 文件命名：按启动时间，如 `data/logs/20260722_143000.log`

### 日志格式（JSONL）

```json
{"time": "2026-07-22T14:30:00.123", "module": "robot", "action": "send", "data": "MOVEJ,0.1,-0.2,0.15,1,0,0,0"}
{"time": "2026-07-22T14:30:00.456", "module": "robot", "action": "recv", "data": "OK"}
{"time": "2026-07-22T14:30:01.000", "module": "vision", "action": "send", "data": "B_RED"}
{"time": "2026-07-22T14:30:01.500", "module": "vision", "action": "recv", "data": "BRANCH;B_RED;1;40.200;-15.300;30.000;30.000;2.100;"}
{"time": "2026-07-22T14:30:02.000", "module": "ai", "action": "request", "data": "intent: 启动装配任务"}
{"time": "2026-07-22T14:30:04.500", "module": "ai", "action": "response", "data": "2"}
{"time": "2026-07-22T14:30:05.000", "module": "agent", "action": "state_change", "data": "idle → task2"}
```

### AgentLogger 类

```python
class AgentLogger:
    """统一日志。写文件 + 推送 GUI。"""

    def __init__(self, log_dir: str = "data/logs"):
        # 文件命名：启动时间
        filename = f"{datetime.now():%Y%m%d_%H%M%S}.log"
        self._file = open(f"{log_dir}/{filename}", "a", encoding="utf-8")

    def log(self, module: str, action: str, data: str) -> None:
        """记录一条日志。写文件 + 推送 Socket.IO。"""
        entry = {
            "time": datetime.now().isoformat(timespec="milliseconds"),
            "module": module,
            "action": action,
            "data": data,
        }
        self._file.write(json.dumps(entry, ensure_ascii=False) + "\n")
        self._file.flush()
        # 同时推送 GUI
        self._gui.push_log(entry)
```

## 通信协议（前后端对应）

### Socket.IO 事件（后端 → 前端）

| 事件 | payload | 说明 |
|------|---------|------|
| `state.update` | `{state: "idle"}` | Agent 状态变更 |
| `log.entry` | `{time, module, action, data}` | 日志条目 |
| `robot.progress` | `{step: 3, total: 6, info: "红→黄"}` | 装配进度 |
| `vision.result` | `{command, objects: [...]}` | 视觉检测结果 |
| `speech.event` | `{type: "wakeup.detected"}` | 语音事件透传 |
| `precheck.result` | `{items: [{name, ok, msg}]}` | 预检结果 |
| `image.new` | `{path, timestamp}` | 新拍照图片 |
| `waypoint.update` | `{name, pose}` | 点位更新通知 |

### REST API（前端 → 后端）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/config` | 获取当前配置（分组） |
| POST | `/api/config` | 更新配置 + 保存到 .env |
| GET | `/api/waypoints` | 获取所有点位 |
| POST | `/api/waypoints/capture` | 获取当前位置并保存 `{name, note}` |
| POST | `/api/waypoints/create` | 新建点位 `{name, note}` |
| POST | `/api/waypoints/goto` | 移动到指定点位 `{name}` |
| DELETE | `/api/waypoints/{name}` | 删除点位 |
| POST | `/api/text_command` | 文字指令 `{text}` → 走意图判断 |
| POST | `/api/task/abort` | 中止任务 |
| POST | `/api/precheck` | 触发预检 |
| GET | `/api/images` | 图片列表 |
| GET | `/api/images/{filename}` | 单张图片 |
| POST | `/api/eai_box/test` | 测试 AI 盒子连接 `{ip, user, password}` |
| POST | `/api/eai_box/deploy` | 部署语音服务 |
| POST | `/api/eai_box/start` | 启动语音服务 |
| GET | `/api/eai_box/status` | 检查语音服务状态 |

## 界面布局

```
┌─────────────────────────────────────────────────────────────┐
│  具身智能 Agent 控制台                        [系统状态: 🟢]  │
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
│  │  [14:30:02.000] [vision] send: B_RED                 │   │
│  │  [14:30:02.500] [vision] recv: BRANCH;B_RED;1;...    │   │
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
│  │  [网络] [AI] [坐标解算] [运动] [视觉]  ← 分组标签     │   │
│  │  ...                                                  │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  🔊 AI 盒子配置                                       │   │
│  │  IP: [192.168.1.153] 用户: [root] 密码: [****]       │   │
│  │  [测试连接] [部署服务] [启动服务] [检查状态]            │   │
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

## 文件结构

```
src/embodied_agent/gui/
├── __init__.py
├── server.py             # GuiServer（FastAPI + Socket.IO）
├── routes.py             # REST API 路由
├── waypoint.py           # WaypointManager（点位管理）
├── logger.py             # AgentLogger（统一日志）
└── frontend/             # Vue 3 + Vite 前端项目
    ├── package.json
    ├── vite.config.js    # dev 代理到后端 8080
    ├── index.html
    ├── src/
    │   ├── main.js       # Vue 入口
    │   ├── App.vue       # 根组件（布局）
    │   ├── socket.js     # Socket.IO 连接封装
    │   ├── api.js        # REST API 调用封装
    │   └── components/
    │       ├── StatusBar.vue       # 顶部状态栏（各模块连接状态）
    │       ├── TaskProgress.vue    # 任务进度
    │       ├── LogPanel.vue        # 实时日志（自动滚动）
    │       ├── TextCommand.vue     # 文字指令输入（语音备用）
    │       ├── ImagePreview.vue    # 图片预览
    │       ├── WaypointPanel.vue   # 机器人点位管理
    │       ├── ConfigPanel.vue     # 配置面板（分组 + 保存）
    │       ├── EaiBoxPanel.vue     # AI 盒子部署配置
    │       └── PrecheckPanel.vue   # 预检面板
    └── dist/             # npm run build 输出（FastAPI 静态 serve）

data/
├── waypoints.json        # 机器人点位（持久化）
├── logs/                 # 日志文件（按启动时间命名）
│   ├── 20260722_143000.log
│   └── 20260722_150000.log
└── images/               # 拍照图片
```
