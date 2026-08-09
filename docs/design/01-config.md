# 配置层详细设计

> ⚠️ **实现演进说明（2026-07-26）**：本文档已按当前代码重写。具体类签名、默认值与热更新行为以
> `src/embodied_agent/config.py`、`src/embodied_agent/speech/config.py` 及
> `src/embodied_agent/agent/context.py` 为准。

> ⚠️ **实现演进说明（2026-08-02）**：旧 `compensation_dx/dy/dz/dr` 与 `pick_press_offset` 配置已删除。放置误差由放置校正目录中绑定 Homography 指纹的六自由度样本校正；抓放下降终点就是标定工作高度，不叠加额外下压。该目录的当前默认路径见下方 2026-08-03 说明。

> ⚠️ **实现演进说明（2026-08-03）**：现场点位、运动动作分配和三类标定数据已收口到 `runtime_config/`。旧 `data/waypoints.json` 与 `calibration_data/` 只作首次迁移源且迁移后保留。运动执行已由 `MotionManager` 与六类 flow 接入全部生产运动边界；`.env` 中五项 `speed_gear_*` 用于首次迁移，并保留为 `RobotService` 未显式传入档案时的底层兼容默认，生产 flow 不依赖这些默认值。

> ⚠️ **实现演进说明（2026-08-09）**：配置保存已由旧 `config.update() + ctx.apply_config()` 改写为 `ConfigCommitter` 事务流程。`AppConfig.update()` 已删除，`save()` 已原子化；`AgentOrchestrator.apply_config` / `GuiServer.apply_config` 已删除，restart 判定移入 `config_committer.FIELD_CLASSES`。具体流程、字段分类与三条写入口以 `src/embodied_agent/config_committer.py`、`gui/api/agent.py`、`gui/api/speech.py`、`debug/arm_routes.py` 为准。


## 概述

配置层分为两条独立线：

1. **`AppConfig`**（`src/embodied_agent/config.py`）：机器人、视觉、AI、Web、日志、点位等
   主业务配置，环境变量前缀为空，从 `.env` 加载。
2. **`SpeechConfig`**（`src/embodied_agent/speech/config.py`）：语音子系统独立配置，
   环境变量前缀为 `AUBO_SPEECH_`，同样从 `.env` 加载。

`AppConfig.to_groups()` 暴露的字段可以通过 Web 前端实时调整，但所有写操作（设置页、`/speech/inference-location`、`/debug/arm/limits`）统一经由 `ConfigCommitter` 提交：验证 → diff → 按字段分类热应用 → 全部成功才原子写 `.env` 并换入运行时内存。
旧五项 `speed_gear_*` 仍由 `AppConfig` 读取，但不再进入 `to_groups()`。它们为新动作分配提供 `runtime_config/` 首次迁移输入，并保留为 `RobotService` 未显式传入档案时的底层兼容默认；生产 flow 均显式传入来自不可变配置快照的档案。
语音子系统配置因涉及引擎初始化参数，目前随进程启动读取，Web 保存 `.env` 后需重启语音服务生效。


## 设计原则

- 各模块构造时注入 config，不硬编码任何地址/参数。
- 修改 IP/端口/阈值只改配置，代码零改动。
- Web 保存 → 经 `ConfigCommitter` 验证、热应用后原子写回 `.env`，同时换入运行时内存（下次启动保留）。
- 连接参数变化时由对应客户端自动重连；无法热更新的结构性参数返回 `restart_required`，不伪装成已生效。
- 仓库根 `.env` 当前受版本控制，现场按设备网络与运行参数修改；不得在其中写入真实密钥。


## 配置层级

```text
.env
├── AppConfig 字段（空前缀）        → 机器人/视觉/AI/Web/日志/点位
└── SpeechConfig 字段（AUBO_SPEECH_ 前缀） → 语音引擎/模型/音频/网络
```

两个配置类都继承 `pydantic_settings.BaseSettings`，`extra="ignore"`，因此 .env 里
出现的未知键不会导致启动失败。


## 统一现场配置包

`src/embodied_agent/runtime_config.py` 的 `prepare_runtime_config()` 在组合根启动阶段准备唯一现场配置包，默认根目录为 `runtime_config/`：

```text
runtime_config/
├── manifest.json
├── waypoints.json
├── motion/
│   └── assignments.json
└── calibration/
    ├── colors/
    ├── homography/
    └── placement_correction/
```

初始化与迁移遵循单一来源规则：

1. 若 `runtime_config/` 已存在，只校验并使用新根，不读取或拼接旧目录；部分存在、清单版本不支持或内容无效时直接报错。
2. 若新根完全不存在，先在同级临时目录写入 `schema_version=1` 的清单，复制旧 `data/waypoints.json`（缺失时写入默认点位），完整复制旧 `calibration_data/`，并依据旧五项运动配置创建 `motion/assignments.json`。
3. 补齐三类标定目录后，对必需文件和目录、JSON、清单版本、点位对象格式及运动配置完整性做读回校验；全部通过才以目录替换原子发布为 `runtime_config/`。
4. 迁移只复制数据，不删除旧 `data/waypoints.json` 或 `calibration_data/`，也不对旧目录双写或回退读取。

`manifest.json` 与 `motion/assignments.json` 当前均使用 `schema_version=1`，但二者是各自独立的格式版本。


## AppConfig

### 字段（当前代码）

```python
class AppConfig(BaseSettings):
    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    # ─── 网络配置 ───
    robot_host: str = "192.168.1.152"
    robot_port: int = 8888
    vision_host: str = "192.168.1.151"
    vision_port: int = 8000
    speech_url: str = "http://192.168.1.153:8765"
    ai_base_url: str = "http://198.18.0.1:1234/v1"
    web_host: str = "0.0.0.0"
    web_port: int = 8080
    web_open: bool = True                # serve 启动后是否自动打开浏览器

    # ─── AI 大模型 ───
    ai_model: str = "unsloth/qwen3.5-2b"
    ai_api_key: str = "not-needed"
    ai_max_tokens: int = 8000
    ai_temperature: float = 0.0
    ai_timeout_s: float = 120.0

    # ─── 坐标解算 ───
    camera_to_suction_dx: float = 0.0
    camera_to_suction_dy: float = 0.0
    work_z: float = 0.10
    capture_positions: int = 3

    # ─── 运动参数 ───
    # 抓放高度全部相对工作高度推导（OpenCV=标定层 anchor_z ≈物块顶面；VM=work_z）：
    # hover = 工作高度 + hover_clearance；下降终点 = 工作高度，不额外下压。
    hover_clearance: float = 0.05    # 抓放 hover 相对工作高度的抬升余量（米）
    release_settle_s: float = 1.5    # release 后到 ascend 的 Python 侧等待（秒）
    grip_settle_s: float = 0.5       # grip 后到 ascend 的 Python 侧等待（秒）
    # 旧五项运动配置：供 runtime_config 首次迁移及 RobotService 底层兼容默认，不再由通用设置页编辑
    speed_gear_hover: str = "MEDIUM"      # 抓放接近段（movel 直线到 hover）
    speed_gear_descend: str = "MEDIUM"    # 下降吸/放段（pick/place 共享，最危险段）
    speed_gear_ascend: str = "MEDIUM"     # 抬升段
    speed_gear_travel: str = "MEDIUM"     # 空载长距离移动（观察位/回原点/坐标移动）
    speed_gear_calibration: str = "SLOW"  # N 点标定/放置校正移动（慢速优先）
    # 软限幅（目标预检，不监控轨迹）：Z 下限 = 极限层，低于它的目标位姿一律拒绝
    z_lower_m: float = 0.0

    # ─── 标定质量门 ───
    anchor_min_drop_m: float = 0.05
    sweep_min_confirmed_ratio: float = 0.67

    # ─── 视觉参数 ───
    vision_backend: str = "vm"             # "vm" | "opencv"
    vision_timeout: float = 5.0
    image_dir: str = "./data/images"
    vision_capture_cmd: str = "CAPTURE"   # VM 拍照分支命令名
    vm_protocol: str = "v2"               # VM 协议策略

    # ─── 语音参数 ───
    speech_assets_dir: str = "./assets/speech"
    # 语音推理位置：pc（PC 端推理，现状）/ box（盒子端推理，语音服务部署在 AI 盒子，CPU 推理）
    speech_inference_location: str = "pc"
    # 盒子端推理时盒子语音服务 IP（SpeechClient 指向 http://<box_ip>:8765）
    speech_box_ip: str = ""

    # ─── 任务参数 ───
    task_timeout_s: float = 300

    # ─── 日志 ───
    log_level: str = "INFO"
    log_dir: str = "./data/logs"
    log_ingest_host: str = "0.0.0.0"      # EAI_BOX 日志推送接收监听地址
    log_ingest_port: int = 8081           # EAI_BOX bridge 推送日志的专用端口

    # ─── 点位文件 ───
    waypoint_file: str = "./runtime_config/waypoints.json"
```

### 核心方法

#### `save(path=".env")`

将当前配置**原子**写回 `.env`（issue #309）：

1. 读取原文件逐行扫描。
2. 对于已知的 `AppConfig` 字段，替换为当前值（key 转大写）。
3. 原样保留注释行、空行以及未知 key（例如 `AUBO_SPEECH_*` 语音配置、部署模板里的其他变量）。
4. 文件里还没有的字段追加到末尾。
5. 通过 `atomic_io.write_text_atomic` 落盘：同目录临时文件 → flush → fsync → `Path.replace` 原子替换，崩溃/断电不留半截文件。

```python
def save(self, path: str | Path = ".env") -> None:
    path = Path(path)
    known = {key.upper(): str(value) for key, value in self.model_dump().items()}
    lines: list[str] = []
    written: set[str] = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            key = None
            if "=" in line and not stripped.startswith("#"):
                candidate = line.split("=", 1)[0].strip().upper()
                if candidate in known:
                    key = candidate
            if key is not None:
                lines.append(f"{key}={known[key]}")
                written.add(key)
            else:
                lines.append(line)
    lines.extend(f"{key}={value}" for key, value in known.items() if key not in written)
    write_text_atomic(path, "\n".join(lines) + "\n")
```

`AppConfig` 不再提供 `update()`：配置更新统一走 `ConfigCommitter`，以避免 `bool("false")` 强转等类型安全问题，并保证「验证 → diff → 热应用 → 落盘」的事务顺序。

#### `to_groups()`

按分组返回字典，供前端配置面板渲染。当前分组：网络、AI 大模型、坐标解算、运动参数、日志、视觉、语音、任务、标定（issue #227：标定/日志字面交换，标定垫底）。
旧 `speed_gear_hover`、`speed_gear_descend`、`speed_gear_ascend`、`speed_gear_travel`、`speed_gear_calibration` 不进入返回结果。它们只在 `runtime_config/` 完全不存在时生成首份分配，并保留为 `RobotService` 未显式传入档案时的底层兼容默认；生产 flow 不依赖这些默认值。
注意：`web_host` 当前不在返回分组中（前端只展示 `web_port`），但 `cli.py` 启动 Web 服务时会使用它。

软限幅目标预检由 `RobotService` 收口（见 `04-robot.md`），唯一规则为目标 z ≥ `z_lower_m`，越界抛错中止；不再有 warnings 机制。


## SpeechConfig

语音子系统使用**独立前缀** `AUBO_SPEECH_`，避免与 `AppConfig` 字段冲突，也便于 `save()`
保留 `.env` 中的语音段不被覆盖。

### 关键字段

```python
class SpeechConfig(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="AUBO_SPEECH_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # 音频
    sample_rate: int = 16000
    channels: int = 1
    sample_width: int = 2
    bridge_chunk_ms: int = 100

    # 网络
    pc_host: str = "0.0.0.0"
    pc_port: int = 9000
    pc_http_port: int = 8765
    log_ingest_port: int = 8081
    bridge_target_host: str = "192.168.1.153"

    # 模型与引擎
    keyword_model_path: Path
    wakeup_engine: Literal["azure", "kws"] = "azure"
    vad_model_path: Path
    vad_threshold: float = 0.5
    vad_min_speech_ms: int = 128
    vad_min_silence_ms: int = 800

    asr_model_dir: Path
    asr_feature_dim: int = 128
    asr_decoding_method: Literal["greedy_search", "modified_beam_search"] = "greedy_search"
    asr_num_threads: int = 2
    asr_provider: Literal["cpu", "cuda", "tensorrt"] = "cuda"
    asr_idle_unload_s: float = 0.0        # ASR 解码后卸载显存的开关

    tts_model_path: Path
    tts_config_path: Path | None = None
    tts_length_scale: float = 1.05
    tts_noise_scale: float = 0.6
    tts_noise_w: float = 0.75

    # 超时
    wakeup_timeout_s: float = 30.0
    asr_start_timeout_s: float = 5.0
    asr_max_record_seconds: float = 10.0

    # 唤醒反馈
    wakeup_reply_path: Path | None = None
```

### `asr_idle_unload_s` 语义

该字段已由"空闲卸载等待时间"演变为**显存常驻开关**：

- `> 0`：ASR 解码完成后先卸载引擎释放显存，再返回识别结果（牺牲一点延迟换取显存释放）。
- `0`（默认）：显存常驻，解码与结果返回之间不做卸载。


## Web 保存流程：统一走 ConfigCommitter 事务

所有写入口共享同一条铁律链：收 patch → pydantic 整候选验证 → 类型安全 diff →
按字段分类热应用 → **全部成功才原子写 `.env` + 换内存**。

```text
前端配置面板 / 语音切换页面 / debug 软限幅面板
    │
    │ 用户修改参数
    │
    ▼ POST /api/config               (设置页)
    │ POST /speech/inference-location (切换 PC/盒子推理)
    │ POST /api/debug/arm/limits      (机械臂 Z 下限)
    │
    ▼ gui.server.commit_config()
    │
ConfigCommitter.commit(patch)
    │
    ├── pydantic 候选验证（未知字段 / 非法值整批拒绝）→ ConfigPatchError
    ├── diff：实际发生变化的字段
    ├── 按 FIELD_CLASSES 调用对应 applier（ai / speech / vision / robot）
    │   （任一失败抛 ConfigApplyError，磁盘与运行时保持旧值）
    ├── 全部成功后换入内存
    └── atomic write_text_atomic 写 .env
        （落盘失败抛 ConfigPersistError：已生效但未落盘）
    │
    ▼ 返回 ConfigCommitResult
前端收到 {"ok": true, "restart_required": [...]}
```

为什么是这个顺序：先落盘再热应用会在中途失败时留下「磁盘新、运行时半旧」，
重启后配置悄悄变化（母票 #297 明令禁止）；先应用再落盘则任何失败都让磁盘与配置对象
保持旧值，仅落盘失败时「已生效但未落盘」——显式报错，不静默。

三条写入口只负责 patch 组装与 HTTP 状态码映射：

- `POST /api/config`（`gui/api/agent.py`）：通用设置面板，body 为字段字典。
- `POST /speech/inference-location`（`gui/api/speech.py`）：切换 PC/盒子推理位置。
  - 切 PC：先启动本地语音服务，起不来则配置不动；
  - 切盒子：先探测盒子 `/health`，未就绪拒绝；提交配置后再停本地服务，停失败无害。
- `POST /api/debug/arm/limits`（`debug/arm_routes.py`）：更新 `z_lower_m`。

错误映射：`ConfigPatchError` → 400；`ConfigApplyError` → 502；`ConfigPersistError` → 500。


## 各模块热更新语义

`ConfigCommitter` 通过 `FIELD_CLASSES` 显式决定每个字段的生效方式：

- **推 AI / 语音 / 视觉 / 机器人**：对应字段变化时，把完整候选 `AppConfig` 推给对应外设的 `apply_config`。
- **读 live**：消费方每次用的时候现读 `AppConfig`（`RobotService` 软限位/挡位、坐标解算、标定质量门、语音路由等），
  提交换内存即生效，无需额外推送。
- **需重启**：构造期捕获或无活读取路径，诚实归类；变更会落盘并换内存，但返回 `restart_required`，
  不伪装成热生效。

`test_every_field_classified` 强制 `AppConfig` 全字段必须在 `FIELD_CLASSES` 中登记，
新增字段不归类就红。

### AI 大模型（`src/embodied_agent/ai/client.py`）

`AIClient.apply_config(...)` 直接替换标量（`model`、`max_tokens`、`temperature`），
仅当连接参数（`base_url`、`api_key`、`timeout_s`）变化时才重建底层 `AsyncOpenAI` 客户端。
**无需重启进程。**

```python
def apply_config(self, *, base_url: str, model: str, max_tokens: int,
                 temperature: float, timeout_s: float, api_key: str) -> None:
    ...
    if (base_url, api_key, timeout_s) != (self._base_url, self._api_key, self._timeout_s):
        self._client = AsyncOpenAI(base_url=base_url, api_key=api_key, timeout=timeout_s)
```

### 语音（`src/embodied_agent/speech/client.py`）

`SpeechClient.apply_config(base_url)` 只关心语音服务 URL。URL 变化时关闭当前 WebSocket，
依靠后台自动重连循环接上新地址。**无需重启 Agent 进程。**

```python
async def apply_config(self, base_url: str) -> None:
    if base_url == self._base_url:
        return
    self._base_url = base_url
    await self._close_ws()
    self._set_connected(False)
```

### 视觉（`src/embodied_agent/vision/service.py` → `vm_client.py`）

`VisionService.apply_config(host, port, timeout, image_dir)` 透传到 `VmClient.apply_config`。
`host/port` 变化时断开并尝试重连一次；`timeout` 与 `image_dir` 直接替换。**无需重启。**

```python
async def apply_config(self, *, host: str, port: int, timeout: float, image_dir: str) -> None:
    self._timeout = timeout
    self._image_dir = Path(image_dir)
    if (host, port) == (self._host, self._port):
        return
    self._host, self._port = host, port
    await self._close()
    await self.connect()
```

### 机器人（`src/embodied_agent/robot/client.py`）

`RobotClient.apply_config(host, port)`：断开当前连接，下一条命令在锁内惰性重连新地址。**无需重启。**

```python
async def apply_config(self, *, host: str, port: int) -> bool:
    if (host, port) == (self._host, self._port):
        return True
    self._host, self._port = host, port
    await self._close()
    return True
```

### 放置校正（独立于 `AppConfig`）

六自由度放置校正不是 `.env` 配置，也不经过 `ConfigCommitter`。样本、启用状态、证据和微调起始余量由 `PlacementCorrectionService` / `PlacementCorrectionStore` 管理，默认存于 `runtime_config/calibration/placement_correction/`；正式放置仅读取服务维护的内存快照。


## 哪些参数改后必须重启

`FIELD_CLASSES` 中标记为 `restart` 的字段会进入 `ConfigCommitResult.restart_required`：

| 参数 | 原因 |
|------|------|
| `web_host` | uvicorn 绑定地址在进程启动时确定。 |
| `web_port` | Web 服务端口在进程启动时绑定，FastAPI/uvicorn 不支持运行时换端口。 |
| `web_open` | 服务启动后是否自动打开浏览器，由启动流程读取。 |
| `log_level` | 当前 `src` 中无消费方（完全未接线），归 restart 是最不撒谎的分类。 |
| `log_dir` | 日志目录由启动阶段初始化。 |
| `log_ingest_host` | EAI_BOX 日志推送监听地址在启动时绑定。 |
| `log_ingest_port` | EAI_BOX bridge 日志推送监听端口在启动时绑定。 |
| `vision_backend` | 检测后端（vm/opencv）在启动时构建适配器，切换需重启。 |
| `vision_capture_cmd` | VM 拍照分支命令名由 `VmClient` 构造时读取。 |
| `vm_protocol` | VM 协议策略在启动时创建协议实例。 |
| `speech_assets_dir` | 语音素材目录由 `SpeechClient` 构造时读取。 |
| `waypoint_file` | 点位文件路径由启动阶段准备。 |
| `task_timeout_s` | 当前 `src` 中无消费方（完全未接线），归 restart 是最不撒谎的分类。 |

其余通用设置字段（AI 模型、温度、吸盘时序、视觉 IP/端口、语音 URL、机械臂 IP/端口、
`z_lower_m`、`speech_inference_location`、`speech_box_ip` 等）均可热更新，或换内存后由消费方 live 读取。


## `.env` 管理

- 仓库根 `.env` 当前受版本控制；首次部署后按现场网络和设备参数修改。
- `ConfigCommitter` 调用 `AppConfig.save()` 原子写回 `.env`，保证语音段的 `AUBO_SPEECH_*` 变量、注释、空行不被破坏，实现 AppConfig 与 SpeechConfig 在同一份 `.env` 中安全共存。


## 文件结构

```text
src/embodied_agent/
├── config.py              # AppConfig
├── config_committer.py    # ConfigCommitter：配置事务管家，.env 更新唯一入口
├── atomic_io.py           # write_text_atomic（.env 原子落盘）
├── runtime_config.py      # 现场配置包准备、迁移与完整性校验
├── motion/
│   ├── configuration.py   # 运动动作目录、不可变快照与档案分配持久化
│   ├── executor.py        # MotionManager 异步读取配置快照并创建流程对象
│   └── flows/             # 六类 flow 接入全部生产运动边界
├── speech/
│   └── config.py          # SpeechConfig（AUBO_SPEECH_ 前缀）
├── agent/
│   └── context.py         # 任务对象运行上下文（config 活引用）
├── gui/
│   ├── server.py          # set_config_committer / commit_config facade
│   ├── routes.py          # create_router 公开入口
│   └── api/
│       ├── agent.py       # POST /api/config 保存入口
│       └── speech.py      # POST /speech/inference-location
├── debug/
│   └── arm_routes.py      # POST /api/debug/arm/limits
├── ai/client.py           # AIClient.apply_config
├── speech/client.py       # SpeechClient.apply_config
├── robot/
│   ├── client.py          # RobotClient.apply_config
│   └── service.py         # RobotService（读 live 挡位 / z_lower_m）
└── vision/
    ├── service.py         # VisionService.apply_config
    └── vm_client.py       # VmClient.apply_config
```


## `.env` 示例

```env
# ─── 网络 ───
ROBOT_HOST=192.168.1.152
ROBOT_PORT=8888
VISION_HOST=192.168.1.151
VISION_PORT=8000
SPEECH_URL=http://192.168.1.153:8765
AI_BASE_URL=http://198.18.0.1:1234/v1
WEB_HOST=0.0.0.0
WEB_PORT=8080
WEB_OPEN=true                    # serve 启动后自动打开浏览器（false 禁用）

# ─── AI ───
AI_MODEL=unsloth/qwen3.5-2b
AI_API_KEY=not-needed
AI_MAX_TOKENS=8000
AI_TEMPERATURE=0.0
AI_TIMEOUT_S=120.0

# ─── 坐标解算 ───
CAMERA_TO_SUCTION_DX=0.0
CAMERA_TO_SUCTION_DY=0.0
WORK_Z=0.10
CAPTURE_POSITIONS=3

# ─── 运动 ───
HOVER_CLEARANCE=0.05
RELEASE_SETTLE_S=1.5
GRIP_SETTLE_S=0.5
Z_LOWER_M=0.0

# 旧五项运动配置：供 runtime_config 首次迁移及 RobotService 底层兼容默认
SPEED_GEAR_HOVER=MEDIUM
SPEED_GEAR_DESCEND=MEDIUM
SPEED_GEAR_ASCEND=MEDIUM
SPEED_GEAR_TRAVEL=MEDIUM
SPEED_GEAR_CALIBRATION=SLOW

# ─── 标定 ───
ANCHOR_MIN_DROP_M=0.05
SWEEP_MIN_CONFIRMED_RATIO=0.67

# ─── 视觉 ───
VISION_BACKEND=opencv
VISION_TIMEOUT=5.0
IMAGE_DIR=./data/images
VISION_CAPTURE_CMD=CAPTURE
VM_PROTOCOL=v2

# ─── 语音（AppConfig 侧） ───
SPEECH_ASSETS_DIR=./assets/speech
SPEECH_INFERENCE_LOCATION=pc
SPEECH_BOX_IP=

# ─── 任务 ───
TASK_TIMEOUT_S=300

# ─── 日志 ───
LOG_LEVEL=INFO
LOG_DIR=./data/logs
LOG_INGEST_HOST=0.0.0.0
LOG_INGEST_PORT=8081

# ─── 点位 ───
WAYPOINT_FILE=./runtime_config/waypoints.json

# ─── 语音子系统（AUBO_SPEECH_ 前缀） ───
AUBO_SPEECH_WAKEUP_ENGINE=azure
AUBO_SPEECH_ASR_IDLE_UNLOAD_S=0.0
AUBO_SPEECH_BRIDGE_TARGET_HOST=192.168.1.153
AUBO_SPEECH_PC_HTTP_PORT=8765
```
