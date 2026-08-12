# Web 前端（GUI）详细设计

> **实现演进说明（2026-08-10，issue #322）**：五项服务状态与手动预检已统一委托 `SystemHealthMonitor`，新增兼容 Socket.IO 事件 `health.snapshot`，`GET /api/service_status` 仍保留旧 `{name, ok, msg}` 结构。机械臂、服务状态和放置补偿的周期请求已迁移到可取消的 `SerialPoller`，慢请求不再重叠；外部设备协议和现有 REST 路径/字段均未改变。
>
> **实现演进说明（2026-08-01）**：九点标定层的"用途"机制已从 #132 的 `_meta.json` 指针改为 #159 的**用途文件夹隔离存储**：`target_area_obs` 的层按 `tray_floor` / `tray_block_top` 分子文件夹，`/targets` / `/layers` / `/status` / `/calibration/detect` 等契约同步变更，缺层不再跨用途回退。下文九点标定相关段落已同步。
>
> **实现演进说明（2026-07-30）**：原 Debug 页视觉模块及 `/api/debug/vision/*` 已删除；
> Debug 页现在只保留机械臂手动调试。VM 冒烟工具和 `embodied-agent debug vm` CLI 不受影响。
>
> **实现演进说明（2026-08-05，issue #240）**：实验性"任务二识别调试"已整体删除——前端页面、
> `/api/color-recognition/*` 接口、内存会话与专用运动流程全部移除；正式任务二链路不受影响。

> **实现演进说明（2026-07-28）**：三批次 Web GUI 重构完成，本文档已同步。核心改动包括：
>
> - **服务状态条 + 心跳降级**：App 头部常驻五项服务徽标，5s 轮询短缓存；EAI_BOX `hb alive` 与 PC 语音 `pc hb alive` 心跳在 Web 日志入口降级为 debug，文件全量保留；
> - **九点标定多层 + 热更新**：同观察位支持多份标定层（按高度建层），finish 后热更新识别后端免重启；
> - **点位与校核统一**：机器人点位管理 UI 从首页移到 `/calibration` 页，中文名（note）作为唯一显示名来源。

> **实现演进说明（2026-07-26）**：本文档已按当前代码重写。核心改动包括：
>
> - **配置热更新**：保存即同步运行时内存，结构性参数返回 `restart_required` 提示前端弹窗；
> - **预检真实探活**：机器人 `GETPOSE`、视觉 `PING/ERROR`、语音 WS 状态 + `/health`；原 `is_connected` 假检测已废弃；
> - **Debug 独立页**：`/api/debug/*` 只读调用各服务对象，与业务路由隔离；
> - **PIPE 根因修复**：本地语音服务 / PC 代理启动全部改为文件重定向，彻底避免 Windows 管道无人消费导致 loguru 写阻塞、事件循环冻结；
> - **EAI_BOX 一键部署**：改为 paramiko + systemd 用户服务，PC 代理同样走文件重定向。
>
> 事故排查与演进细节见 `docs/devlog/2026-07/2026-07-25-语音卡死与GUI修复.md`。

## 概述

Web GUI 是比赛时的展示界面 + 调试工具，通过浏览器访问。

**核心功能：**

1. 实时状态展示（Agent 状态、各模块连接）
2. 日志流（每步操作、每模块收发、时间戳；聚合 Agent / PC 语音 / EAI_BOX 三源）
3. 配置面板（分组编辑 + 保存到 `.env`，保存即热更新运行时内存）
4. **机器人点位管理**（点位与校核页 `/calibration`：示教保存、命名、持久化到文件；顶部内嵌机械臂移动面板精简模式）
5. 图片预览（最新拍照；ETag + 304 缓存校验）
6. **九点标定**（`/homography`：多层标定层管理、采集、热更新；顶部内嵌机械臂移动面板精简模式）
7. 预检面板（真实探活，启动前检查设备）
8. 任务进度（装配第几步/共几步）
9. **文字输入备用**（语音不可用时，文字直接送大模型判断）
10. **AI 盒子部署配置**（输入 IP/用户名/密码，一键部署拉起语音 bridge）
11. **Debug 独立页**（仅机械臂手动调试，全量模式；移动面板组件与标定页共享）

## 技术选型

| 项目 | 选择 | 说明 |
|------|------|------|
| 后端 | FastAPI | 已有依赖 |
| 实时通信 | Socket.IO（python-socketio 后端 + socket.io-client 前端） | 状态推送、日志流 |
| 前端框架 | Vue 3 + Vite | npm 构建，组件化 |
| 路由 | Vue Router（hash 模式） | `/`（首页）、`/calibration`（点位与校核）、`/homography`（九点标定）、`/debug`（调试）、`/logs`（日志）；三个标定页（/calibration、/homography、/color-calibration）顶部均内嵌机械臂移动面板精简模式 |
| UI 库 | 先跑通结构，后续加（Element Plus 或 Naive UI） | 先功能后美观 |
| 样式 | 简单 CSS | 结构优先 |
| 持久化 | JSON 文件 + `.env` | 点位、配置写文件，掉电不丢 |

### 前端开发流程

```bash
cd src/embodied_agent/gui/frontend
npm install
npm run dev      # 开发模式（热更新，代理到后端 8080）
npm test         # Vitest：运行 frontend/tests/ 下的前端业务测试
npm run build    # 构建到 dist/，FastAPI 静态 serve
```

前端测试使用 `Vitest + Vue Test Utils + jsdom`。测试集中放在 `frontend/tests/`，
分为 `unit/`（API 封装与 `SerialPoller`）、`components/`（组件状态与交互）、
`views/`（页面编排）、`fixtures/` 与 `helpers/`；`frontend/src/` 只放生产代码。
测试只替换 HTTP、Socket、路由和浏览器 API 等 I/O 边界，真实执行被测组件的状态
合并与校验逻辑，不使用大段页面快照。首期不设覆盖率硬门槛，也不要求浏览器 E2E。
修改前端源码、测试或构建配置时，合并前必须同时通过 `npm test` 和 `npm run build`；
后端 pytest 仍单独使用 `uv run pytest tests/ -v`。

## 机器人点位管理

### 需求

- 工作台划分为固定区域：任务卡区、源区（方块）、目标区（托盘）
- 每个区域有预设的机器人拍照位/观察位
- 调试时用示教器手动移动机器人到目标位置
- 在 **点位与校核页（`/calibration`）** 点击"获取当前位置" → 读取 `GETPOSE` → 保存到文件
- 支持自定义新建点位名称
- **多给扩展位**，后续可能增加各种位置
- **必须写文件**，不能只存内存（掉电不丢）
- 坐标解算、任务执行都从文件读取这些点位
- **中文名（`note`）是唯一显示名来源**：列表中展示的中文名、拍照区下拉框标签均从 `note` 读取；英文 `name` 仅作为标识 key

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

    def update_note(self, name: str, note: str) -> None:
        """更新点位中文名（note），不动坐标。"""

    def list_all(self) -> dict:
        """列出所有点位（供 GUI 渲染）。"""

    def capture_current(self, name: str, robot: RobotClient, note: str = "") -> RobotPose:
        """从机器人读取当前位姿，保存到指定名称。"""
        pose = robot.get_pose()
        self.set(name, pose, note)
        return pose
```

### GUI 点位面板（点位与校核页）

点位管理 UI 已从首页移除，统一放在 `/calibration` 页顶部。页面分"拍照区"和"其他点位"两组，中文名可 inline 编辑。

```
┌─────────────────────────────────────────────────────────────┐
│  📍 点位管理（点位与校核页）                                   │
│                                                             │
│  中文名          标识          X      Y      Z       标定状态  │
│  ─────────────────────────────────────────────────────────  │
│  任务一拍照区   scene_obs     0.00   0.00   0.00   [OK] 1层       │
│  任务二卡拍照区 task_card_obs 0.10  -0.30   0.12   [X] 未标定     │
│  物块源拍照区   source_area   0.20  -0.10   0.15   [OK] 2层       │
│  托盘拍照区     target_area   0.30   0.10   0.15   [OK] 1层       │
│                                                             │
│  其他点位：                                                   │
│  home           home          0.00  -0.20   0.15   —         │
│  ...                                                        │
│                                                             │
│  新点位标识: [____________]  中文名: [____________]           │
│  [新建] [示教保存] [前往] [改名] [删除]                       │
│                                                             │
│  说明：先用示教器移动机器人到目标位置，再点击"示教保存"        │
└─────────────────────────────────────────────────────────────┘
```

操作说明：

- **[示教保存]**：调 `GETPOSE` → 写入选中名称 → 保存文件
- **[前往]**：发送 `MOVEJ` 到该点位（调试用）
- **[改名]**：修改点位 `note`（中文显示名），通过 `POST /api/waypoints/note` 保存
- **[新建]**：创建新的空点位名称
- **[删除]**：删除非拍照区点位

### 拍照区（ZONE_KEYS）

`routes.py` 中 `ZONE_KEYS = ["scene_obs", "task_card_obs", "source_area_obs", "target_area_obs"]` 只保留角色定义（哪些 key 是拍照区）；硬编码 label 已废弃，`GET /api/zones` 返回的 `label` 从对应点位的 `note` 实时读取。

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

配置页读取后端 `config.to_groups()` 按分组渲染（网络、AI 大模型、坐标解算、运动参数、日志、视觉、语音、任务、标定，issue #227 顺序）。保存时：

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
- 机器人断开即由下条命令锁内惰性重连（机器人恒为服务端，PC 主动连接）；
- `compensation_*` 仅在用户显式修改时经机器人服务同步到 `transform`（`offset.json` 运行时偏移优先）；
- 结构性参数（`web_port`、`log_ingest_port`、`vision_backend`）无法热更新，直接加入 `restart_required`。

## 预检面板

预检不再依赖 socket 对象的 `is_connected`（TCP 半开连接盲区），而是真实收发往返 / HTTP health：

| 模块 | 探活方式 | 失败提示 |
|------|----------|----------|
| 机器人 | `RobotService.probe()` → `GETPOSE` 真实往返（复用业务连接，只读无副作用） | 核对 `robot_host:robot_port` 与臂上 Lua 服务端脚本 |
| 视觉 | `VisionService.probe()` → 发送无害非法命令 `PING`（协议 4.3 保证 `ERROR` 回执，复用业务连接） | 核对 `vision_host:vision_port` 与 VisionMaster 服务 |
| 语音 | 先取 `ctx.speech.is_connected`，失败再用 `/api/speech/status` 兜底 `/health` | 服务未就绪 / 不可达 |

前端预检按钮触发 `precheck_run` Socket.IO 事件或 `POST /api/precheck`，后端 `_run_precheck` 委托 `SystemHealthMonitor.refresh(decisive=True)` 执行无防抖的决定性刷新，并返回兼容结构 `{items: [{name, ok, msg}]}`。

## 服务状态条

App 头部常驻五项服务徽标：**机器人 / 视觉 / 语音 / EAI_BOX / 大模型**。

`SystemHealthMonitor` 是五项状态的单一拥有者。它并发执行各协议 adapter 的探活并以 single-flight 合并同时到达的刷新请求；普通看门狗连续两次失败才确认离线，一次成功立即恢复。快照记录探活耗时、最后健康时间、连续失败数和证据来源，并暴露类型化 `state`/`reason`（与迁移日志同口径），但 GUI 继续投影为既有 `{name, ok, msg}`，避免改变前端和外部 REST 契约。只有确认状态发生变化时写结构化 `health.transition`，稳定探活不刷日志。看门狗生命周期归组合根：`cli.py::serve` 启动即拉起、关停统一释放，不再由首个 GUI 请求惰性启动；手动预检（decisive）与看门狗轮防抖语义不同，不共享同一探活轮。

| 服务 | 探活方式 | 说明 |
|------|----------|------|
| 机器人 | `RobotService.probe()` → `GETPOSE` 真实往返 | 同预检 |
| 视觉 | `VisionService.probe()` → 非法命令 `ERROR` 回执 | 同预检 |
| 语音 | 先使用 `ctx.speech.is_connected` 的 WebSocket 连接证据，断开时在线程请求现有 `/health` | 同预检；同步 HTTP 不阻塞事件循环 |
| EAI_BOX | 被动心跳：`LogIngestServer` 收到每条消息调用 `note_eai_box_activity()`；超过 10s 无推送判失联 | 不做盒子侧主动调用，避免盒子网络不可靠 |
| 大模型 | `AIClient.probe()` → `GET {base_url}/models`（OpenAI 协议模型列表），超时 2s | 直接探测大模型服务端 |

后端仅在健康状态发生变化（任一服务 ok 翻转）及客户端连接时推送 `health.snapshot`，首轮探活只建立基线不广播；前端 `ServiceStatusBar.vue` 同时保留每 5s 调用 `GET /api/service_status` 的 REST 兜底。两条路径消费相同的兼容 items 视图。快照推送不等于写日志，只有确认状态变化才记录 `health.transition`。**状态条是常驻指示，预检是手动深查，两者并存。**

### 可取消串行轮询

`frontend/src/serial_poller.js` 的 `SerialPoller` 统一管理前端高频周期请求：每轮请求完成后才用 `setTimeout` 安排下一轮，慢请求绝不重叠；页面隐藏时暂停并 abort 当前请求，恢复可见后立即刷新；组件卸载调用 `stop()` 中止在途请求；代次校验阻止已停止或已切换页面的旧响应覆盖新状态。请求成功后使用正常 `intervalMs`，失败后使用 `retryIntervalMs`；`retryIntervalMs` 未配置时默认为 `intervalMs` 的两倍（失败退避），显式配置则按配置值。`api.js` 通过可选 `signal` / `timeoutMs` 向 `fetch` 传递取消与超时，原有调用方式保持兼容。

当前迁移点如下：

| 位置 | 周期 | 内容 | 定位 |
|------|------|------|------|
| `ArmMovePanel.vue` | 250ms | 机械臂位姿与连接状态 | 实时遥测，不作为健康探活证据 |
| `ServiceStatusBar.vue` | 5s | `GET /api/service_status` | `health.snapshot` 之外的 REST 兜底 |
| `PlacementCompensationView.vue` | 2s | 会话状态；空闲时同时取预检 | 页面状态刷新 |

## Debug 独立页

Debug 页现在只提供机械臂手动调试，后端由
`src/embodied_agent/debug/router.py` 聚合 `/api/debug/arm/*` 路由，前端
`DebugView.vue` 挂载 `ArmMovePanel.vue`（原 `ArmDebugPanel.vue`，issue #107 改名并改为共享组件）。

`ArmMovePanel.vue` 通过 `compact` prop 区分两种模式：

- **全量模式（默认，`/debug`）**：原有全部功能（位姿 / 滑块 / 软限幅 / jog / 键盘说明 /
  点位 / 手动位姿 / 命令终端 / 快捷命令）+ 拍照预览区（左栏底部）。
- **精简模式（`compact=true`）**：只显示位姿 / 滑块 / jog / 键盘说明 / 拍照预览（面板右栏），
  以 `<ArmMovePanel compact />` 嵌入三个标定页 h2 标题正下方——
  `/calibration`（点位与校核）、`/homography`（九点标定）、`/color-calibration`（颜色标定）。

拍照预览为独立自包含组件 `ArmSnapshot.vue`（ArmMovePanel 内嵌）：点按
`POST /api/camera/snapshot` 拍照，320x200 固定容器 `object-fit: contain`（不随图片
尺寸变化），点击放大为全屏遮罩。

键盘 jog 带焦点保护：焦点在 input / textarea / select / contentEditable 上时按键不触发
（此前在输入框打 W/A/S/D 会误触机械臂）。

原 `VisionDebugPanel.vue`、后端视觉调试路由模块和下列端点均已删除：

- `POST /api/debug/vision/probe`
- `POST /api/debug/vision/detect`
- `POST /api/debug/vision/capture`

视觉标定、`VisionService.probe` / `capture_task_card`、外部
`tools/vm_smoke_server` 和 `embodied-agent debug vm` CLI 均保留。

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

`LocalSpeechServiceManager.start()` 将 `stdout/stderr` 重定向到 `data/logs/console_speech_*.log`，启动失败时读文件尾部获取诊断信息，停止时关闭日志句柄。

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

### 心跳降级

EAI_BOX `hb alive` 与 PC 语音 `pc hb alive` 属于周期性心跳，文件必须全量保留（用于后端冻结取证）；但 5s 一条会把 Web 日志刷屏。`log_reader.py` 在归一化入口把这类 `info` 心跳降级为 `debug`：

```python
_HEARTBEAT_MESSAGES = frozenset({"hb alive", "pc hb alive"})

def _downgrade_heartbeat(level: str, message: str) -> str:
    if level == "info" and message.strip().lower() in _HEARTBEAT_MESSAGES:
        return "debug"
    return level
```

Web 日志页默认隐藏 `debug`（可通过 debug 开关查看），`lag`/`frozen` 等告警照常上浮。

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
| `health.snapshot` | `{items: [{name, ok, msg}]}` | 健康状态变化（任一服务 ok 翻转）及客户端连接时推送的五项兼容视图 |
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
| POST | `/api/waypoints/note` | 点位改名 `{name, note}` |
| POST | `/api/text_command` | 文字指令 `{text}` → 走意图判断 |
| POST | `/api/task/abort` | 中止正式任务 |
| POST | `/api/precheck` | 触发预检（真实探活） |
| GET | `/api/service_status` | App 头部状态条：机器人/视觉/语音/EAI_BOX/大模型五项统一健康快照的兼容视图，响应项保留 `{name, ok, msg}`；前端 5s REST 兜底 |
| GET | `/api/speech/status` | 本地语音服务状态 |
| POST | `/api/speech/start` | 启动本地语音服务 |
| POST | `/api/speech/stop` | 停止本地语音服务 |
| GET | `/api/images` | 图片列表（jpeg/jpg 都收，排除 `_` 前缀的内部文件，如 `_preview.jpeg`） |
| GET | `/api/images/{filename}` | 单张图片（ETag + `Cache-Control: no-cache`，支持 304） |
| POST | `/api/camera/snapshot` | 纯预览拍照（不触发标定流程）：调 `VisionService.capture_preview()` 覆写固定名 `_preview.<扩展名>`（jpeg/jpg 跟随源文件）并删除 VM 原文件防堆积；返回 `image_filename`，失败返回 502 |
| GET | `/api/logs/files` | 日志文件列表（可选 `source` 过滤） |
| GET | `/api/logs/read` | 日志尾部（`source`、`file`、`tail`） |
| GET | `/api/logs/read_before` | 往前翻页（`before_time` 游标） |
| GET | `/api/zones` | 四个拍照区点位（`label` 从点位 `note` 读取） |
| POST | `/api/zones/save` | 把当前位姿保存为拍照区点位 |
| POST | `/api/zones/goto` | 移动到拍照区点位 |
| POST | `/api/calibration/detect` | 校核页裸检测 `{waypoint, color, layer?, purpose?}`（旧 `zone: source|target` 兼容）；托盘区 `purpose` 指定用途文件夹作用域 `tray_floor`/`tray_block_top` |
| POST | `/api/calibration/check/start` | 开始 pick/place 校核 |
| POST | `/api/calibration/sample` | 保存校核样本 |
| GET | `/api/calibration/samples` | 样本列表 |
| DELETE | `/api/calibration/samples/{sample_id}` | 删除样本 |
| GET | `/api/calibration/offset` | 当前固定偏移 |
| POST | `/api/calibration/apply` | 计算平均偏移并生效 |
| GET | `/api/calibration/homography/status` | 四个拍照区标定概况；`target_area_obs` 按用途分组返回 `{calibrated, purposes: {tray_floor: {...}, tray_block_top: {...}}}`，全部用途有层才 `calibrated`；其余观察位保持原结构 |
| GET | `/api/calibration/homography/layers` | 某观察位的全部标定层，按作用域分组返回 `{waypoint, groups: [{purpose, purpose_label, default_layer, layers: [...]}]}`；有用途观察位每个用途文件夹一组，无用途观察位一个平铺组（`purpose: null`） |
| POST | `/api/calibration/homography/layers/default` | 切换指定作用域默认层 `{waypoint, layer, purpose?}`；有用途观察位必填 `purpose` |
| DELETE | `/api/calibration/homography/layers/{waypoint}/{layer}` | 删除指定标定层；有用途观察位须带 `purpose` 查询参数 |
| GET | `/api/calibration/homography/session` | 当前标定会话全量状态（切页恢复）：`phase(anchor|sweep|review)`、`waypoint`、`layer_name`、`color`、`grid_step_mm`、`anchor({x,y,z})`、`point_index`、`total_points`、`records`（每点含 `status/pixel_xy/world_xy/image_filename/detection/fail_reason/excluded`，`excluded` 为人工剔除标记，与检测失败区分——前端"重扫失败点"判定用此字段，不再匹配 `fail_reason` 文案；sweep 重扫该点时复位为 false） |
| POST | `/api/calibration/homography/start` | 开始新层 `{waypoint, layer_name, color="RED", grid_step_mm=40, shape="grid3x3", purpose?, force=false}`；`purpose` 对 `target_area_obs` 必填（`tray_floor`/`tray_block_top`），对无用途观察位禁止携带；不移动机器人（用户已用示教器对准物块），会话进入 anchor 阶段；已有会话且 `force=false` 返回 409 |
| POST | `/api/calibration/homography/anchor` | anchor 对齐确认：GETPOSE 记录物块世界坐标 F（`F.z` 即该层 `anchor_z`），臂自动回观察位，`phase→sweep` |
| POST | `/api/calibration/homography/sweep` | 扫一个点 `{index?}`：臂移到 3×3 网格位姿（以观察位为中心、`±grid_step_mm`、同 Z 同姿态纯平移）→ 拍照 → `DetectionService` 检测 → 按平移恒等式合成点对（`world = F + (P_obs − Pᵢ)`，Pᵢ 取移动后实测位姿）；检测失败自动 `skipped` 并带 `fail_reason` 分案引导；缺省按游标顺序扫、可指定 `index` 重扫，9 点扫完 `phase→review` |
| POST | `/api/calibration/homography/exclude` | 复核环节剔除误识别点 `{index}`（置 `skipped`，`fail_reason="人工剔除（误识别）"`）；仅 review（复核）阶段可用，其他阶段返回 400（前端剔除按钮也只在 review 阶段显示） |
| POST | `/api/calibration/homography/finish` | 求解并保存标定层；会话带 `purpose` 时存入 `{waypoint}/{purpose}/{layer}.json`，否则平铺；首层自动成该作用域默认层；保存后热更新识别后端免重启。可选请求体 `{anchor_z?}`（米）：手动修正层高度，缺省取 anchor 时刻法兰 Z（前端会话区提供 anchor Z 输入框，mm） |
| POST | `/api/calibration/homography/cancel` | 安全取消当前 N 点标定；若单点扫点正在执行，等待该原子操作完成后丢弃未发布会话，返回 `{ok: true, active: false}` 并释放机械臂操作租约。前端发出取消后立即停止调度后续 sweep 请求 |
| DELETE | `/api/calibration/homography/{waypoint}` | 删除该观察位全部标定层 |

这些端点的路径、请求体和响应字段保持稳定；内部统一通过 `HomographyCatalog` 完成查询、发布、默认层切换和删除。目录在持久化成功后通知视觉后端重载对应观察位快照，路由不直接拼接或删除标定文件。
| GET | `/api/eai_box/env` | 读取 bridge_dist `.env` |
| POST | `/api/eai_box/env` | 保存 bridge_dist `.env` |
| POST | `/api/eai_box/test` | 测试 AI 盒子 SSH 连接 `{ip, user, password}` |
| POST | `/api/eai_box/deploy` | 一键部署 bridge_dist + systemd |
| POST | `/api/eai_box/start` | 启动 systemd 服务 |
| POST | `/api/eai_box/stop` | 停止 systemd 服务 |
| POST | `/api/eai_box/status` | 检查 systemd 服务状态；非 active 且 PC 语音服务未启动时返回 `waiting_pc_speech: true` |
| GET | `/api/host/ips` | 本机候选 IP 列表 |

## 界面布局

```
┌─────────────────────────────────────────────────────────────┐
│  具身智能 Agent 控制台                                         │
│  [机器人][视觉][语音][EAI_BOX][大模型]  ← 服务状态条             │
│  [首页] [点位与校核] [九点标定] [调试] [日志]                  │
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
│  │  ⚙️ 配置面板                              [保存到本地] │   │
│  │  [网络][AI][坐标解算][运动][日志]  ← 分组标签   │   │
│  │  [视觉][语音][任务][标定]                       │   │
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

说明：

- **服务状态条**：位于头部导航上方，常驻五项徽标，5s 自动刷新。
- **点位管理**：已从首页移除，集中到 `/calibration`（点位与校核）页。

## 编码原则

- **面向对象**：所有模块都是类，函数名简单易懂
- **功能化**：一个方法做一件事（和视觉模块一样）
- **已有业务逻辑非必要不重构**
- **前后端通信严格对应**：API 路径、字段名、事件名一一对应
- **路由实例每次新建**：公开入口 `routes.py::create_router(gui, config, calibration, ...)` 重导出 `api.router.create_router`；组合根每次调用返回新的 `APIRouter`，禁止模块级共享实例，避免测试/重复启动时闭包污染。`api/` 内的 agent、speech、media、eai、zones、calibration、homography、color_calibration adapter 只按领域注册既有端点，不改变 `/api` 方法、路径、请求体或响应字段。

## 文件结构

```
src/embodied_agent/gui/
├── __init__.py
├── server.py             # GuiServer（FastAPI + Socket.IO）
├── routes.py             # REST API 兼容入口（重导出 api.router.create_router）
├── api/                  # REST adapter（组合根 + 按领域路由）
│   ├── router.py         # create_router：创建 /api 路由并组合各领域 adapter
│   ├── agent.py          # 配置、点位、任务、预检与服务状态
│   ├── speech.py         # PC 语音服务与语音环境
│   ├── media.py          # 图片、相机预览与日志读取
│   ├── eai.py            # EAI_BOX 环境、部署与主机 IP
│   ├── zones.py          # 拍照区点位
│   ├── calibration.py    # 固定偏移校核
│   ├── homography.py     # Homography 标定层与扫点会话
│   └── color_calibration.py # OpenCV HSV 颜色标定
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
    ├── vite.config.js    # dev 代理与 Vitest jsdom 配置
    ├── index.html
    ├── src/
    │   ├── main.js       # Vue 入口
    │   ├── App.vue       # 根组件（顶部导航 + Socket 连接状态）
    │   ├── router/       # Vue Router（首页/点位与校核/九点标定/调试/日志）
    │   ├── socket.js     # Socket.IO 连接封装
    │   ├── api.js        # REST API 调用封装
    │   ├── views/
    │   │   ├── HomeView.vue
    │   │   ├── CalibrationView.vue    # 点位与校核页
    │   │   ├── HomographyView.vue     # 九点标定页
    │   │   ├── DebugView.vue          # 仅机械臂调试页
    │   │   └── LogsView.vue
    │   └── components/
    │       ├── StatusBar.vue       # 顶部 Agent 状态栏
    │       ├── ServiceStatusBar.vue # 头部五项服务徽标（5s 轮询）
    │       ├── TaskProgress.vue    # 任务进度
    │       ├── LogPanel.vue        # 实时日志（自动滚动）
    │       ├── TextCommand.vue     # 文字指令输入（语音备用）
    │       ├── ImagePreview.vue    # 图片预览
    │       ├── SelectionEvidencePanel.vue
    │       │                          # 颜色识别候选/坐标/消歧证据
    │       ├── ConfigPanel.vue     # 配置面板（分组 + 保存）
    │       ├── PrecheckPanel.vue   # 预检面板
    │       ├── SpeechServicePanel.vue  # 本地语音服务起停
    │       ├── EaiBoxPanel.vue     # AI 盒子 SSH 部署配置
    │       ├── EaiBoxEnvPanel.vue  # AI 盒子 .env 编辑
    │       └── NetworkPanel.vue    # 本机 IP/网络提示
    ├── tests/            # Vitest 前端测试（生产代码与测试物理隔离）
    │   ├── setup.js      # 测试环境初始化
    │   ├── unit/         # API 封装、SerialPoller
    │   ├── components/   # Vue 组件业务测试
    │   ├── views/        # 页面级编排测试
    │   └── fixtures/     # 测试载荷与数据工厂
    └── dist/             # npm run build 输出（FastAPI 静态 serve）

src/embodied_agent/debug/
├── router.py             # /api/debug/* 聚合；当前仅挂载机械臂路由
└── arm_routes.py         # /api/debug/arm/* 手动调试

data/
├── waypoints.json        # 机器人点位（持久化）
├── logs/                 # 日志文件（按启动时间命名）
│   ├── 20260722_143000.log
│   ├── speech_20260722_143000.log
│   ├── eai_box_20260722_143000.log
│   └── proxy_20260722_143000.log
└── images/               # 拍照图片
```
