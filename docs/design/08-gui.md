# Web 前端（GUI）详细设计

## 概述

Web GUI 是比赛时的展示界面 + 调试工具，通过浏览器访问。

**核心功能：**

1. 实时状态展示（Agent 状态、各模块连接）
2. 日志流（每步操作、每模块收发、时间戳；聚合 Agent / 语音（PC 本地 + 盒子端）/ EAI_BOX 三源）
3. 配置面板（分组编辑 + 保存到 `.env`，保存即热更新运行时内存）
4. **机器人点位管理**（点位与校核页 `/calibration`：示教保存、命名、持久化到文件；顶部内嵌机械臂移动面板精简模式）
5. 图片预览（最新拍照；ETag + 304 缓存校验）
6. **多高度标定**（`/homography`：全局相机模型标定，多档高度扫点 + 畸变自标定 + 斜角自检 + 平面标定）
7. 预检面板（真实探活，启动前检查设备）
8. 任务进度（装配第几步/共几步，首页任务图片流 `task_image.*`）
9. **文字输入备用**（语音不可用时，文字直接送大模型判断）
10. **语音推理位置切换**（PC 端推理 / 盒子端推理，`SpeechServicePanel`「应用」提交切换）
11. **AI 盒子（EAI_BOX）部署配置**（输入 IP/用户名/密码，按当前推理位置选 bridge / speech 包一键部署）
12. **Debug 独立页**（仅机械臂手动调试，全量模式；移动面板组件与标定页共享）

## 技术选型

| 项目 | 选择 | 说明 |
|------|------|------|
| 后端 | FastAPI | 已有依赖 |
| 实时通信 | Socket.IO（python-socketio 后端 + socket.io-client 前端） | 状态推送、日志流 |
| 前端框架 | Vue 3 + Vite | npm 构建，组件化 |
| 路由 | Vue Router（hash 模式） | `/`（首页）、`/calibration`（点位与校核）、`/homography`（多高度标定）、`/color-calibration`（颜色标定）、`/verticality`（垂直度标定）、`/tool-calibration`（工具标定）、`/placement-compensation`（放置补偿）、`/motion`（运动配置）、`/debug`（调试）、`/logs`（日志） |
| UI 库 | 未引入第三方组件库（Element Plus / Naive UI 均未采用），纯手写 CSS | 结构优先，先功能后美观 |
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
// runtime_config/waypoints.json
{
  "home": {"x": 0.0, "y": -0.2, "z": 0.15, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "原点/拍照位"},
  "scene_obs": {"x": 0.0, "y": 0.0, "z": 0.0, "qw": 0.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "任务一场景拍照位（待示教）"},
  "task_card_obs": {"x": 0.1, "y": -0.3, "z": 0.12, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "任务二卡拍照区"},
  "source_area_obs": {"x": 0.2, "y": -0.1, "z": 0.15, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "源区观察位"},
  "target_area_obs": {"x": 0.3, "y": 0.1, "z": 0.15, "qw": 1.0, "qx": 0.0, "qy": 0.0, "qz": 0.0, "note": "目标区观察位"},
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
    """机器人点位管理。持久化到 runtime_config/waypoints.json（路径由 AppConfig.waypoint_file 决定）。"""

    def __init__(self, file_path: str = "data/waypoints.json"):
        self._path = file_path
        self._waypoints = self._load()

    def _load(self) -> dict:
        """从文件加载。文件不存在则用默认模板。"""

    def save(self) -> None:
        """写入文件（每次修改后立即调用；落盘走 atomic_io.write_json，断电位不留半截文件）。"""

    def get(self, name: str) -> RobotPose | None:
        """获取指定名称的点位。"""

    def set(self, name: str, pose: RobotPose, note: str = "") -> None:
        """保存点位 + 立即写文件。"""

    def create(self, name: str, note: str = "") -> None:
        """新建一个空点位（待示教）。"""

    def delete(self, name: str) -> None:
        """删除点位（内设点位 400，被观测站位引用 400）。"""

    def is_builtin(self, name: str) -> bool:
        """内设点位判定（内设位永远在、不可删，坐标可 clear 清除重示教）。"""

    def clear(self, name: str) -> None:
        """清除内设点位坐标回未示教占位（note/pinned 保留）。"""

    def update_note(self, name: str, note: str) -> None:
        """更新点位中文名（note），不动坐标。"""

    def set_pinned(self, name: str, pinned: bool) -> None:
        """点位置顶/取消置顶。"""

    def list_all(self) -> dict:
        """列出所有点位（供 GUI 渲染；内设位按模板定义序 → 用户自建位随后）。"""
```

### GUI 点位面板（点位与校核页）

点位管理 UI 已从首页移除，统一放在 `/calibration` 页顶部。页面分"拍照区"、"任务二观测站位"和"其他点位"三组，中文名可 inline 编辑。

```
┌─────────────────────────────────────────────────────────────┐
│  📍 点位管理（点位与校核页）                                   │
│                                                             │
│  中文名          标识          X      Y      Z               │
│  ─────────────────────────────────────────────────────────  │
│  任务一拍照区   scene_obs     0.00   0.00   0.00             │
│  任务二卡拍照区 task_card_obs 0.10  -0.30   0.12             │
│  物块源拍照区   source_area   0.20  -0.10   0.15             │
│  托盘拍照区     target_area   0.30   0.10   0.15             │
│                                                             │
│  任务二观测站位：                                             │
│  物块区  main(物块区)  ▸ 子点位（source_sub_1 / source_sub_2）│
│  托盘区  main(托盘区)  ▸ 子点位（target_sub_1）              │
│                                                             │
│  其他点位：                                                   │
│  home           home          0.00  -0.20   0.15             │
│  ...                                                        │
│                                                             │
│  新点位标识: [____________]  中文名: [____________]           │
│  [新建] [示教保存] [前往] [改名] [删除] [清除示教] [置顶]      │
│                                                             │
│  说明：先用示教器移动机器人到目标位置，再点击"示教保存"        │
└─────────────────────────────────────────────────────────────┘
```

操作说明：

- **[示教保存]**：调 `GETPOSE` → 写入选中名称 → 保存文件
- **[前往]**：发送 `MOVEJ` 到该点位（调试用；经统一运动控制闸 `hub.require("debug")`）
- **[改名]**：修改点位 `note`（中文显示名），通过 `POST /api/waypoints/note` 保存
- **[新建]**：创建新的空点位名称
- **[删除]**：删除非拍照区点位（内设点位、被观测站位引用的点位 400）
- **[清除示教]**：内设点位坐标清零回未示教占位（`POST /api/waypoints/clear`，note/pinned 保留）
- **[置顶]**：点位排序置顶（`POST /api/waypoints/pin`）

标定状态不在此页展示（每拍照区无 per-zone 标定状态列），标定状态只在多高度标定页。

### 拍照区（ZONE_KEYS）

`api/zones.py` 中 `ZONE_KEYS = [SCENE_OBS, TASK_CARD_OBS, SOURCE_AREA_OBS, TARGET_AREA_OBS]`（常量来自 `robot_protocol.waypoint_names`）只保留角色定义（哪些 key 是拍照区）；硬编码 label 已废弃，`GET /api/zones` 返回的 `label` 从对应点位的 `note` 实时读取。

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

1. `POST /api/config` 把 patch 交给唯一提交 seam `GuiServer.commit_config`（`ConfigCommitter`）；
2. `ConfigCommitter` 事务式提交：验证 → diff → 按 `_APPLY_ORDER` 逐域热应用 → **全成才提交**（先换入内存再落盘 `.env`，只更新已知字段，保留注释与未知行如 `AUBO_SPEECH_*`）；任一热应用失败即整体回滚，磁盘与运行时都保持旧值；
3. 返回 `restart_required` 字段，前端 `HomeView.vue` 检测到非空时 `alert` 提示用户哪些项需重启后生效。

```python
@router.post("/config")
async def update_config(req: ConfigUpdateRequest):
    try:
        result = await gui.commit_config(req.data)  # ConfigCommitter.commit
    except ConfigPatchError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ConfigApplyError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except ConfigPersistError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"ok": True, "restart_required": list(result.restart_required)}
```

**热更新生效范围**（`AgentContext.apply_config`，经 `cli.py` 装配到 ConfigCommitter）：

- AI 大模型标量（model / max_tokens / temperature / timeout / api_key / base_url）立即生效，连接参数变化时重建底层 `AsyncOpenAI`；
- 语音服务地址变化时断开当前 WS，靠自动重连接新地址；
- VM 视觉 host/port/timeout 变化时断开并自动重连一次，当前采图源的 image_dir 立即更新；
- 机器人断开即由下条命令锁内惰性重连（机器人恒为服务端，PC 主动连接）；
- `compensation_*` 仅在用户显式修改时经机器人服务同步到 `transform`（`offset.json` 运行时偏移优先）；
- 结构性参数（`web_port`、`log_ingest_port`、检测/采图后端及 MVS SDK/选机参数）无法热更新，直接加入 `restart_required`。

## 预检面板

预检不再依赖 socket 对象的 `is_connected`（TCP 半开连接盲区），而是真实收发往返 / HTTP health：

| 模块 | 探活方式 | 失败提示 |
|------|----------|----------|
| 机器人 | `RobotService.probe()` → `GETPOSE` 真实往返（复用业务连接，只读无副作用） | 核对 `robot_host:robot_port` 与臂上 Lua 服务端脚本 |
| 视觉 | `VisionService.probe()` → VM 模式发送 `PING`；MVS 模式在线程中枚举、选机并确认 SDK 连接 | VM：核对地址与服务；MVS：核对 SDK、选择器与 GigE 网卡 |
| 语音 | `make_speech_probe` 适配器：WS 已连接直接判 ok，未连接走 HTTP `/health` 兜底 | 服务未就绪 / 不可达 |

前端预检按钮触发 `POST /api/precheck`（REST），后端 `run_precheck` 委托 `SystemHealthMonitor.refresh(decisive=True)` 执行无防抖的决定性刷新，并返回兼容结构 `{items: [{name, ok, msg}]}`。

## 服务状态条

App 头部常驻五项服务徽标：**机器人 / 视觉 / 语音 / EAI_BOX / 大模型**。

`SystemHealthMonitor` 是五项状态的单一拥有者。它并发执行各协议 adapter 的探活并以 single-flight 合并同时到达的刷新请求；普通看门狗连续两次失败才确认离线，一次成功立即恢复。快照记录探活耗时、最后健康时间、连续失败数和证据来源，并暴露类型化 `state`/`reason`（与迁移日志同口径），但 GUI 继续投影为既有 `{name, ok, msg}`，避免改变前端和外部 REST 契约。只有确认状态发生变化时写结构化 `health.transition`，稳定探活不刷日志。看门狗生命周期归组合根：`cli.py::serve` 启动即拉起、关停统一释放，不再由首个 GUI 请求惰性启动；手动预检（decisive）与看门狗轮防抖语义不同，不共享同一探活轮。

| 服务 | 探活方式 | 说明 |
|------|----------|------|
| 机器人 | `RobotService.probe()` → `GETPOSE` 真实往返 | 同预检 |
| 视觉 | `VisionService.probe()` → 当前 `FrameSource` 的真实设备探活 | 同预检 |
| 语音 | `make_speech_probe` 适配器：WS 已连接捷径 + HTTP `/health` 兜底 | 同步 HTTP 不阻塞事件循环 |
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
| `VerticalityView.vue` / `ToolCalibView.vue` | 500ms（随 stage 启停） | 会话状态轮询（jogging / tip） | 步骤条驱动（issue #1079） |

## Debug 独立页

Debug 页现在只提供机械臂手动调试，后端由
`src/embodied_agent/debug/router.py` 聚合 `/api/debug/arm/*` 路由，前端
`DebugView.vue` 挂载 `ArmMovePanel.vue`（原 `ArmDebugPanel.vue`，issue #107 改名并改为共享组件）。

`ArmMovePanel.vue` 通过 `compact` prop 区分两种模式：

- **全量模式（默认，`/debug`）**：原有全部功能（位姿 / 滑块 / 软限幅 / jog / 键盘说明 /
  点位 / 手动位姿 / 命令终端 / 快捷命令）+ 拍照预览区（左栏底部）。
- **精简模式（`compact=true`）**：只显示位姿 / 滑块 / jog / 键盘说明 / 拍照预览（面板右栏），
  以 `<ArmMovePanel compact />` 嵌入四个页 h2 标题正下方——
  `/calibration`（点位与校核）、`/color-calibration`（颜色标定）、`/verticality`（垂直度标定）、
  `/tool-calibration`（工具标定），各自携带模块身份（`debug`/`debug`/`verticality`/`tool`）走统一运动控制闸。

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

EAI_BOX 没有网络，通过 SSH（paramiko 密码认证）一键部署。部署目标包按推理位置联动：
**PC 端推理 → 部署音频桥 `bridge`；盒子端推理 → 部署完整语音服务 `speech`（含模型增量同步）**。

```
┌─────────────────────────────────────────────────────────────┐
│  🔊 AI 盒子（EAI_BOX）配置                                   │
│                                                             │
│  IP:       [192.168.1.153]                                  │
│  用户名:   [root]                                           │
│  密码:     [bst2025]                                        │
│  目标包:   [bridge / speech]  （随推理位置自动选择）          │
│            ☐ 强制重传模型（speech 包）                       │
│                                                             │
│  [测试连接]  [部署语音服务]  [启动服务]  [停止服务]  [检查状态] │
│                                                             │
│  服务状态: 🟢 eai-bridge.service 运行中 / eai-speech.service 停 │
│  步骤: ✓ 传输文件 ✓ 安装依赖 ✓ 写 systemd unit ...            │
└─────────────────────────────────────────────────────────────┘
```

前端 `EaiBoxPanel.vue` 将 IP/用户名/密码持久化到 `localStorage`（keys：`eaiBox.ip`、`eaiBox.user`、`eaiBox.password`），切页/刷新不丢失；目标包下拉与推理位置草稿即时联动，同时展示 bridge / speech 两个 systemd 服务的真实运行与启用状态。

后端部署流程（`EaiBoxDeployer.deploy` / `SpeechBoxDeployer`，共享 `_SshDeployerBase` 骨架）：

1. SSH 密码连接；
2. 自动探测 PC IP 并拉起 PC 代理 `proxy.py :18080`（盒子安装走 PC 代理，不直接使用盒子网络）；
3. 通过 SFTP 传输 `deploy/linux/bridge_dist`（或 `speech_dist`，含 `engines/` 子目录）文件（Windows CRLF 自动转 LF，保留可执行权限）；
4. speech 包额外做模型增量同步（SHA-256 manifest，首次全量约 1GB，之后只传缺失/变化文件；勾选「强制重传模型」跳过比对全量重传）；
5. 执行 `setup.sh` 安装依赖；
6. 写 `.env` 并 patch `AUBO_SPEECH_BRIDGE_TARGET_HOST` 为 PC IP；
7. 安装 systemd 用户服务 `eai-bridge.service` 或 `eai-speech.service`（`Restart=always`，两服务 `Conflicts` 互斥），启用并启动；
8. `enable-linger` 使 SSH 断开后服务仍运行。

部署为后台任务：`POST /api/eai_box/deploy` 校验通过立即返回 `{ok, started}`，前端约 1.5s 轮询 `GET /api/eai_box/deploy-status` 实时追加 `steps`；同一时刻仅一个部署任务，进行中再发返回 409。`POST /api/eai_box/start|stop|status` 按包操作 systemd（`start` 先 `disable --now` 对端再 `enable --now` 目标，保证单活）。speech 包部署完成后从 PC 侧请求盒子 `/health` 验证（2.5s 超时 × 12 轮）。

PC 代理启动同样使用文件重定向（`spawn_with_file_log`），日志写入 `data/logs/proxy_console_*.log`，避免 PIPE 阻塞。

## 语音推理位置与唤醒引擎切换

语音推理位置双模式（ADR 0008，见 `docs/design/05-speech.md`）在 GUI 首页三个面板联动操作：

- `SpeechServicePanel.vue`：推理位置下拉（PC 端 / 盒子端）+ 盒子 IP 输入 +「应用」按钮（唯一提交入口，
  调 `POST /api/speech/inference-location`，成功后以服务端返回的 `location`/`box_ip` 更新 saved）；
  唤醒引擎下拉（azure / kws，调 `GET/POST /api/speech/env`，切 kws 需模型就绪）；「检查端口」
  按钮（`GET /api/speech/port-check`，9765 占用诊断）。盒子端推理时「启动」按钮禁用（服务在盒子，不启本地）。
- `EaiBoxPanel.vue` / `EaiBoxEnvPanel.vue`：盒子部署目标包与 `.env` 编辑（`bridge_dist` / `speech_dist` 两套，
  分别走 `/api/eai_box/env` 与 `/api/eai_box/speech_env`）。
- `App.vue` 是推理位置与盒子 IP 草稿/已保存值的唯一拥有者（provide/inject 跨路由保留），浏览器刷新时单次
  `GET /api/speech/inference-location` 恢复，路由切换不重新 GET。

切换事务语义（`InferenceLocationSwitcher`）：切盒子端先探测 `http://<box_ip>:9765/health`，未就绪返回
`BOX_NOT_READY` 且不改配置，成功先 commit 再停本地服务；切 PC 端先启动本地语音服务（起不来配置不动），
成功再 commit（失败回滚停止已起服务）。

## 本地语音服务管理

`LocalSpeechServiceManager` 负责在 PC 本机启动/停止 `embodied-agent speech pc`。

### 启动：绝不用 PIPE

```python
def spawn_with_file_log(cmd: list[str], log_path: Path, cwd: str | None = None) -> subprocess.Popen:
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

`/api/speech/status` 返回（PC 端推理）：

```json
{"ok": true, "running": true, "reachable": true, "ready": true,
 "url": "http://127.0.0.1:9765", "location": "pc", "msg": "已就绪"}
```

盒子端推理时该端点代查盒子 `/health`（`location:"box"`，`url` 为 `http://<box_ip>:9765`），不返回本地服务状态。

前端 `SpeechServicePanel.vue` 从 `groups['语音'].speech_url` 读取地址，并以 `status.url` 兜底；端口占用诊断走 `GET /api/speech/port-check`。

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
| 语音 | `speech_` | `FileLogTail` 周期 tail `data/logs/speech_*.log`（PC 本地语音服务）+ `LogIngestServer` 接收盒子端语音服务（speech_dist `log_push.py`，source=speech）WS 推送 |
| EAI_BOX | `eai_box_` | `LogIngestServer` 接收盒子音频桥（bridge `eai_bridge.py`）WS 推送 |

`logs/reader.py` 统一归一化为 `{time, source, level, message, module, action}`，并提供 `/api/logs/files`、`/api/logs/read`、`/api/logs/read_before` 供日志页翻页查看。

### 心跳降级

EAI_BOX `hb alive` 与 PC 语音 `pc hb alive` 属于周期性心跳，文件必须全量保留（用于后端冻结取证）；但 5s 一条会把 Web 日志刷屏。`logs/reader.py` 在归一化入口把这类 `info` 心跳降级为 `debug`：

```python
_HEARTBEAT_MESSAGES = frozenset({"hb alive", "pc hb alive"})

def downgrade_heartbeat(level: str, message: str) -> str:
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

> 路径/事件全集以 `src/embodied_agent/gui/api/` 各 adapter 注册与 `frontend/src/api.js` 为准；
> 本表是全量清单。标定序列端点语义见 `src/embodied_agent/gui/AGENTS.md`。

### Socket.IO 事件（后端 → 前端）

| 事件 | payload | 说明 |
|------|---------|------|
| `state.update` | `{state: "idle"}` | Agent 状态变更；连接时后端主动推送当前值 |
| `log.entry` | `{time, source, level, message, module, action}` | 日志条目（经可见性裁决） |
| `health.snapshot` | `{items: [{name, ok, msg}]}` | 健康状态变化（任一服务 ok 翻转）及客户端连接时推送的五项兼容视图 |
| `task_image.snapshot` | 会话全量（与 `GET /api/task-image-preview` 同构） | 会话创建与客户端连接时推送 |
| `task_image.upsert` | `{session_id, revision, activity, record}` | 新增/更新的图片检测记录 |
| `task_image.activity` | `{session_id, revision, activity}` | 同 revision 下完整当前工作状态投影 |

### Socket.IO 事件（前端 → 后端）

| 事件 | payload | 说明 |
|------|---------|------|
| `task_abort` | — | 中止当前任务（唯一上行业务事件） |

### REST API（前端 → 后端）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/config` | 获取当前配置（分组） |
| POST | `/api/config` | 更新配置 + 保存到 `.env`，返回 `restart_required` |
| GET | `/api/health` | GUI 后端健康探针（服务状态兜底用） |
| GET | `/api/waypoints` | 全部点位字典（内设位按模板定义序 → 用户自建位随后；含 `builtin`/`pinned` 标注） |
| POST | `/api/waypoints/capture` | 获取当前位置并保存 `{name, note}` |
| POST | `/api/waypoints/create` | 新建点位 `{name, note}` |
| POST | `/api/waypoints/goto` | 移动到指定点位 `{name}`（debug 语义移动，经统一运动控制闸） |
| POST | `/api/waypoints/clear` | 清除内设点位示教坐标 `{name}`（坐标回未示教占位，note/pinned 保留） |
| POST | `/api/waypoints/note` | 点位改名 `{name, note}` |
| POST | `/api/waypoints/pin` | 点位置顶 `{name, pinned}` |
| DELETE | `/api/waypoints/{name}` | 删除点位（被观测站位引用或内设点位 400） |
| GET | `/api/observation-stations` | 任务二观测站位配置：`{areas: [{key, label, main, sub_stations}]}` |
| POST | `/api/observation-stations/sub` | 新建子点位 `{area}`（自动命名 `{area}_sub_{n}`） |
| DELETE | `/api/observation-stations/sub/{name}` | 移除子点位配置及点位 |
| GET | `/api/zones` | 四个拍照区点位（`label` 从点位 `note` 读取，含 `pinned`/`needs_calibration`） |
| POST | `/api/zones/save` | 把当前位姿保存为拍照区点位（标定观察位附带扫点可达性软警告） |
| POST | `/api/zones/goto` | 移动到拍照区点位（统一运动控制闸） |
| POST | `/api/text_command` | 文字指令 `{text}` → 走意图判断 |
| POST | `/api/task/abort` | 中止正式任务 |
| POST | `/api/precheck` | 触发预检（真实探活，decisive 刷新） |
| GET | `/api/service_status` | App 头部状态条：机器人/视觉/语音/EAI_BOX/大模型五项统一健康快照的兼容视图，响应项保留 `{name, ok, msg}`；前端 5s REST 兜底 |
| GET | `/api/task-image-preview` | 首页任务图片流会话快照 `{session: null} | {session: {...}}` |
| GET | `/api/images` | 图片列表（jpeg/jpg 都收，排除 `_` 前缀的内部文件，如 `_preview.jpeg`） |
| GET | `/api/images/{filename}` | 单张图片（ETag + `Cache-Control: no-cache`，支持 304） |
| POST | `/api/camera/snapshot` | 纯预览拍照（不触发标定流程）：调 `VisionService.capture_preview()` 覆写固定名 `_preview.<扩展名>`（jpeg/jpg 跟随源文件）并删除 VM 原文件防堆积；返回 `image_filename`，失败返回 502 |
| GET | `/api/logs/files` | 日志文件列表（可选 `source` 过滤） |
| GET | `/api/logs/read` | 日志尾部（`source`、`file`、`tail`） |
| GET | `/api/logs/read_before` | 往前翻页（`before_time` 游标） |
| GET | `/api/speech/status` | 语音服务状态；盒子端推理时代查盒子 `/health`（`location:"box"`） |
| POST | `/api/speech/start` | 启动本地语音服务 |
| POST | `/api/speech/stop` | 停止本地语音服务 |
| GET | `/api/speech/port-check` | 本地语音 HTTP 端口（9765）占用诊断 `{ok, port, in_use, pid, process_name, msg}` |
| GET | `/api/speech/inference-location` | 推理位置 `{ok, location(pc\|box), box_ip, speech_url}` |
| POST | `/api/speech/inference-location` | 切换推理位置 `{location, box_ip}`；切盒子端先探测 `/health` 未就绪返回 `BOX_NOT_READY` |
| GET | `/api/speech/env` | 唤醒引擎配置 `{ok, wakeup_engine, readiness}` |
| POST | `/api/speech/env` | 切换唤醒引擎 `{wakeup_engine}`，同时写 PC 根 `.env` 与 `speech_dist/.env` |
| POST | `/api/calibration/detect` | 校核页裸检测 `{color, waypoint?, zone?}` |
| GET | `/api/calibration/color/catalog` | 九色目录（前端唯一颜色消费源，`{colors: [{en, zh, display_hex, block_edge_mm, tray_allowed}]}`） |
| POST | `/api/calibration/color/capture` | 按观察位拍照取候选 `{waypoint}` |
| POST | `/api/calibration/color/sample` | 采样入库（用户断言制）`{waypoint, color, image_filename, corners_px?, rect?}` |
| GET | `/api/calibration/color/profile/{waypoint}` | 该点位各色样本统计 |
| DELETE | `/api/calibration/color/sample` | 删除单个样本 `{waypoint, color, index}` |
| GET | `/api/calibration/imaging-basis` | 成像基准状态 `{available, mode(locked\|auto), basis, channels}` |
| POST | `/api/calibration/imaging-basis/calibrate` | 当前机位标定并锁定成像基准 |
| DELETE | `/api/calibration/imaging-basis` | 删除基准档案并解锁回自动档 |
| GET | `/api/calibration/homography/status` | 全局相机模型状态（`calibrated`、质量指标、`plane_archives`、`plane_calibrated`、`world_offset_mm`、`intrinsics_estimate` 等） |
| GET | `/api/calibration/homography/session` | 相机标定会话全量（切页恢复） |
| POST | `/api/calibration/homography/start` | 开始相机标定会话 `{waypoint, color, grid_step_mm?, grid_step_y_mm?, shape, force}`；start 即 GETPOSE 前置记录 anchor，不移动机器人 |
| GET | `/api/calibration/homography/shapes` | 可用标定形状表 |
| POST | `/api/calibration/homography/step/{step_id}/prepare` | 当前步骤就位（通用序列端点）；tip `{"side": "pos"\|"neg"}`，locate 无载荷 |
| POST | `/api/calibration/homography/step/{step_id}/confirm` | 确认推进；locate 逐子阶段、sweep `{"index"}`、review 缺省即求解发布 |
| POST | `/api/calibration/homography/step/{step_id}/skip` | 跳过可选步骤（selfcheck 可跳过，必需步骤 400） |
| POST | `/api/calibration/homography/exclude` | 复核阶段剔除误识别点 `{index}` |
| POST | `/api/calibration/homography/cancel` | 安全取消当前标定会话 |
| DELETE | `/api/calibration/homography/model` | 整体删除相机模型（补偿经验按指纹链失效） |
| POST | `/api/calibration/plane/publish` | 平面标定一步发布 `{block_height_mm, slot_height_mm}`（测量输入制，无会话无运动） |
| GET | `/api/motion/configuration` | 运动配置完整草稿 `{revision, profiles, assignments, actions}` |
| PUT | `/api/motion/configuration` | 保存运动配置（须 `expected_revision` + 完整 `assignments` + 超档 `confirmations`） |
| GET | `/api/motion/profiles` | Lua 五档四参数实时只读查询 |
| GET | `/api/motion/active` | 统一运动控制：当前激活模块 `?holder=<module>`（心跳带身份续租） |
| GET | `/api/motion/step-options` | 离散步长档位表（垂直度旋转档唯一数据源） |
| POST | `/api/motion/activate` | 模块激活 `{module, force=False}`（他人占用 409；force 仅 debug 开放） |
| POST | `/api/motion/deactivate` | 释放模块 `{module}` |
| POST | `/api/motion/jog` | 统一点动 `{module, axis, direction, translation_step_mm, rotation_step_deg}` |
| GET | `/api/tool` | 吸盘工具标定状态全量（含已落盘偏心） |
| GET | `/api/tool/session` | 工具标定会话视图 |
| POST | `/api/tool/session/start` | 开始工具标定会话 `{waypoint}` |
| POST | `/api/tool/session/step/{step_id}/prepare` | tip 双触就位 `{"side": "pos"\|"neg"}` |
| POST | `/api/tool/session/step/{step_id}/confirm` | tip 双触齐自动完成落盘发布 |
| POST | `/api/tool/session/step/{step_id}/skip` | 跳过 tip（显式发布 w=None 置零） |
| POST | `/api/tool/session/cancel` | 取消会话 |
| POST | `/api/tool/session/end` | 结束会话 |
| DELETE | `/api/tool/eccentricity` | 删除偏心校正（`?confirmed=true` 二次确认） |
| GET | `/api/verticality` | 吸盘垂直度标定状态全量（含全局校正） |
| GET | `/api/verticality/session` | 垂直度会话视图 |
| POST | `/api/verticality/session/start` | 开始会话 `{scene_confirmed}` |
| POST | `/api/verticality/session/step/{step_id}/prepare` | 步骤就位（jogging 步人工点动就位） |
| POST | `/api/verticality/session/step/{step_id}/confirm` | 确认推进（jogging 无载荷即解算落盘） |
| POST | `/api/verticality/session/step/{step_id}/skip` | 跳过（必需步骤 400 拒绝） |
| POST | `/api/verticality/session/cancel` | 取消会话 |
| POST | `/api/verticality/session/end` | 结束会话 |
| POST | `/api/verticality/session/resolve-recovery` | 恢复状态 |
| DELETE | `/api/verticality/correction` | 删除垂直度校正（`?confirmed=true` 二次确认） |
| GET | `/api/placement-compensation` | 放置自动补偿会话状态 |
| GET | `/api/placement-compensation/precheck` | 补偿前置预检 |
| POST | `/api/placement-compensation/session/start` | 开始补偿会话 `{mode, rounds, block_colors?, tray_colors?}` |
| POST | `/api/placement-compensation/session/confirm-reset` | 确认重置 |
| POST | `/api/placement-compensation/session/cancel` | 取消会话 |
| POST | `/api/placement-compensation/session/resolve-recovery` | 恢复状态 |
| POST | `/api/placement-compensation/session/dismiss` | 关闭会话 |
| PUT | `/api/placement-compensation/layers` | 通道开关 `{xy_active?, yaw_active?}` |
| POST | `/api/placement-compensation/experience/reset` | 重置补偿经验 |
| GET | `/api/eai_box/env` | 读取 bridge_dist `.env` |
| POST | `/api/eai_box/env` | 保存 bridge_dist `.env` |
| GET | `/api/eai_box/speech_env` | 读取 speech_dist `.env` |
| POST | `/api/eai_box/speech_env` | 保存 speech_dist `.env` |
| GET | `/api/host/ips` | 本机候选 IP 列表（有线→无线，过滤虚拟/VPN/回环） |
| POST | `/api/eai_box/test` | 测试 AI 盒子 SSH 连接 `{ip, user, password}`；成功后扫盒子监听端口附空闲建议 |
| POST | `/api/eai_box/deploy` | 一键部署 `{ip, user, password, package(bridge\|speech), force_models?}`；后台任务，进行中再发 409 |
| GET | `/api/eai_box/deploy-status` | 部署进度轮询 `{ok, running, steps, result}` |
| POST | `/api/eai_box/start` | 按包启动 systemd 服务（先停对端，保证单活） |
| POST | `/api/eai_box/stop` | 按包停止 systemd 服务 |
| POST | `/api/eai_box/status` | 按包检查 systemd 状态（两服务 + `active_package`）；非 active 且 PC 语音服务未启动时返回 `waiting_pc_speech: true` |
| GET | `/api/debug/arm/pose` | 机械臂当前位姿（只读，不设闸） |
| GET | `/api/debug/arm/status` | 机械臂连接状态（只读） |
| POST | `/api/debug/arm/goto` | 移动到点位（`hub.require("debug")` 闸） |
| POST | `/api/debug/arm/save` | 保存当前位姿为点位 |
| POST | `/api/debug/arm/home` | 回原点 |
| POST | `/api/debug/arm/grip` | 吸盘吸取 |
| POST | `/api/debug/arm/release` | 吸盘释放 |
| POST | `/api/debug/arm/light` | 光源开关 |
| GET | `/api/debug/arm/limits` | 软限幅读取（只读） |
| POST | `/api/debug/arm/limits` | 软限幅写入 |
| POST | `/api/debug/arm/goto_pose` | 移动到位姿 |
| POST | `/api/debug/arm/command` | 命令终端（原始指令） |

## 界面布局

```
┌─────────────────────────────────────────────────────────────┐
│  具身智能 Agent 控制台                                         │
│  [机器人][视觉][语音][EAI_BOX][大模型]  ← 服务状态条             │
│  [首页] [点位与校核] [多高度标定] [颜色标定] [垂直度标定]         │
│  [工具标定] [放置补偿] [运动配置] [调试] [日志]                 │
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
│  │  目标包: [bridge/speech]  ☐ 强制重传模型             │   │
│  │  [测试连接] [部署服务] [启动服务] [停止服务] [检查状态] │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐   │
│  │  🎤 语音服务与推理位置                                  │   │
│  │  推理位置: [PC 端/盒子端] 盒子 IP: [192.168.1.153]    │   │
│  │  唤醒引擎: [azure/kws]                               │   │
│  │  URL: http://127.0.0.1:9765  [应用] [启动] [停止]     │   │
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
- **语音服务**：首页 `SpeechServicePanel` 承载推理位置切换（PC 端 / 盒子端）、唤醒引擎切换与本地服务启停；
  AI 盒子面板的目标包（bridge / speech）与推理位置联动。

## 编码原则

- **面向对象**：所有模块都是类，函数名简单易懂
- **功能化**：一个方法做一件事（和视觉模块一样）
- **已有业务逻辑非必要不重构**
- **前后端通信严格对应**：API 路径、字段名、事件名一一对应
- **路由实例每次新建**：公开入口 `routes.py::create_router(gui, config, calibration=None, *, camera_model_store, robot=None, image_dir=None, detection=None, motion=None, placement_compensation=None, verticality=None, tool_calibration=None, box_health=None, ssh=None)` 重导出 `api.router.create_router`；组合根每次调用返回新的 `APIRouter`，禁止模块级共享实例，避免测试/重复启动时闭包污染。`api/` 内按 agent、speech、media、eai、zones、motion（运动配置）、motion_control（统一运动控制）、calibration、homography（含平面标定）、tool（吸盘工具标定）、verticality（垂直度标定）、color_calibration（颜色标定 + 成像基准）、observation_stations（观测站位）、placement（放置补偿）分域注册既有端点，不改变 `/api` 方法、路径、请求体或响应字段。

## 文件结构

> 现行文件清单以 `src/embodied_agent/gui/AGENTS.md` 为准。

```
src/embodied_agent/gui/
├── __init__.py
├── server.py             # GuiServer（FastAPI + Socket.IO）
├── routes.py             # REST API 兼容入口（重导出 api.router.create_router）
├── api/                  # REST adapter（组合根 + 按领域路由）
│   ├── router.py         # create_router：创建 /api 路由并组合各领域 adapter
│   ├── agent.py          # 配置、点位、任务、预检与服务状态
│   ├── speech.py         # 语音服务、推理位置、唤醒引擎与语音环境
│   ├── media.py          # 图片、任务图片流、相机预览与日志读取
│   ├── eai.py            # EAI_BOX 环境（bridge/speech .env）、部署与主机 IP
│   ├── zones.py          # 拍照区点位
│   ├── calibration.py    # 固定偏移校核
│   ├── homography.py     # 全局相机模型标定会话与平面标定
│   ├── color_calibration.py # 颜色标定（九色档案）+ 成像基准
│   ├── motion.py         # 运动配置草稿读写与 Lua 档位实时查询
│   ├── motion_control.py # 统一运动控制（激活互斥 + 统一点动）
│   ├── observation_stations.py # 任务二观测站位
│   ├── tool.py           # 吸盘工具标定（杯尖偏心双触）
│   ├── verticality.py    # 吸盘垂直度标定
│   ├── placement/        # 放置自动补偿校正（compensation.py）
│   ├── step_payload.py   # 四会话通用步骤端点载荷模型（StepPayload）
│   └── router.py         # create_router：创建 /api 路由并组合各领域 adapter
├── ops/                  # 主机侧操作（.env 白名单读写、SSH 部署、模型同步、语音服务生命周期）
│   ├── env_file.py       # EnvFileStore 白名单式 .env 读写唯一实现
│   ├── host_info.py      # 本机 IP 发现（有线→无线，过滤虚拟/VPN/回环）
│   ├── eai_deploy.py     # EaiBoxDeployer（bridge 包部署）+ _SshDeployerBase 公共骨架
│   ├── model_sync.py     # 模型 manifest 增量同步（build_model_sources / sync_models）
│   └── speech/           # service（本地语音服务生命周期）/ location（推理位置切换）
│                         # env（唤醒引擎）/ box_env（speech_dist .env）/ port_check（端口占用）
│                         # box_deploy（SpeechBoxDeployer，speech 包部署）
├── logs/                 # 日志子系统（logger/reader/ingest/tail/visibility，issue #838 收编）
│   ├── logger.py         # AgentLogger（Agent 日志写文件 + 推 GUI）
│   ├── reader.py         # 日志历史读取与归一化
│   ├── ingest.py         # EAI_BOX WebSocket 日志推送接收
│   ├── tail.py           # PC 语音日志文件 tail
│   └── visibility.py     # Web 可见性裁决（debug 隐藏 + info 节流）
└── frontend/             # Vue 3 + Vite 前端项目
    ├── package.json
    ├── vite.config.js    # dev 代理与 Vitest jsdom 配置
    ├── index.html
    ├── src/
    │   ├── main.js       # Vue 入口
    │   ├── App.vue       # 根组件（顶部导航 + Socket 连接 + 推理位置状态唯一拥有者）
    │   ├── router/       # Vue Router（10 条路由：首页/点位与校核/多高度标定/颜色标定/垂直度标定/工具标定/放置补偿/运动配置/调试/日志）
    │   ├── socket.js     # Socket.IO 连接封装
    │   ├── api.js        # REST API 调用封装
    │   ├── i18n/         # vue-i18n（zh.json / en.json）
    │   ├── stores/       # colorCatalog.js（颜色目录唯一消费缓存）
    │   ├── utils/        # canvasOverlay.js（检测框绘制）/ motionErrors.js / messageTimer.js
    │   ├── serial_poller.js # 可取消串行轮询（单飞 + 页面隐藏暂停）
    │   ├── views/
    │   │   ├── HomeView.vue
    │   │   ├── CalibrationView.vue    # 点位与校核页
    │   │   ├── HomographyView.vue     # 多高度标定页（全局相机模型 + 平面标定）
    │   │   ├── ColorCalibView.vue     # 颜色标定页（九色档案 + 成像基准）
    │   │   ├── VerticalityView.vue    # 垂直度标定页
    │   │   ├── ToolCalibView.vue      # 工具标定页（杯尖偏心双触）
    │   │   ├── PlacementCompensationView.vue # 放置补偿页
    │   │   ├── MotionConfigurationView.vue   # 运动配置页
    │   │   ├── DebugView.vue          # 仅机械臂调试页
    │   │   └── LogsView.vue
    │   └── components/
    │       ├── StatusBar.vue       # 顶部 Agent 状态栏
    │       ├── ServiceStatusBar.vue # 头部五项服务徽标（5s 轮询）
    │       ├── LogViewer.vue       # 实时日志（自动滚动）
    │       ├── TextCommand.vue     # 文字指令输入（语音备用）
    │       ├── ImagePreview.vue    # 图片预览（任务图片流）
    │       ├── ConfigPanel.vue     # 配置面板（分组 + 保存）
    │       ├── PrecheckPanel.vue   # 预检面板
    │       ├── SpeechServicePanel.vue  # 语音服务起停 + 推理位置 + 唤醒引擎
    │       ├── EaiBoxPanel.vue     # AI 盒子 SSH 部署配置（bridge/speech 包）
    │       ├── EaiBoxEnvPanel.vue  # AI 盒子 .env 编辑（bridge/speech）
    │       ├── NetworkPanel.vue    # 本机 IP/网络提示
    │       ├── ArmMovePanel.vue    # 机械臂移动面板（compact 精简 / 全量，统一运动控制）
    │       ├── ArmSnapshot.vue     # 拍照预览（320x200 固定容器）
    │       ├── CalibrationStepBar.vue / CalibrationStepCard.vue # 标定序列步骤条/步骤卡
    ├── tests/            # Vitest 前端测试（生产代码与测试物理隔离）
    │   ├── setup.js      # 测试环境初始化
    │   ├── unit/         # API 封装、SerialPoller
    │   ├── components/   # Vue 组件业务测试
    │   ├── views/        # 页面级编排测试
    │   └── fixtures/     # 测试载荷与数据工厂
    └── dist/             # npm run build 输出（FastAPI 静态 serve）

src/embodied_agent/debug/
├── router.py             # /api/debug/* 聚合；当前仅挂载机械臂路由
└── arm_routes.py         # /api/debug/arm/* 手动调试（写端点挂 hub.require("debug") 闸）

data/
├── waypoints.json        # 机器人点位（持久化）
├── logs/                 # 日志文件（按启动时间命名）
│   ├── 20260722_143000.log
│   ├── speech_20260722_143000.log
│   ├── eai_box_20260722_143000.log
│   └── proxy_20260722_143000.log
└── images/               # 拍照图片
```
