# 视觉模块详细设计

## 概述

视觉模块把“采一帧”和“从帧中检测目标”拆成两个独立接缝。检测可选 VisionMaster（VM）
或本地 OpenCV，采图可选 VM 或海康 MVS SDK 直连。

| `VISION_BACKEND`（检测） | `VISION_CAPTURE_BACKEND`（采图） | 状态 |
|---|---|---|
| `vm` | `vm` | 既有 VM 完整方案 |
| `opencv` | `vm` | VM 采图、本地 OpenCV 检测 |
| `opencv` | `mvs` | MVS SDK 直连采图、本地 OpenCV 检测 |
| `vm` | `mvs` | 启动时拒绝，避免 VM 与 SDK 同时独占相机 |

两套采图方案不做运行时自动降级；失败明确上浮，由操作员修改配置并重启切换，避免一次业务
请求在状态不明时跨后端重复拍照。

**核心原则：检测后端是纯检测工具，Agent 是决策者。**

- VM 只返回当前视野中**指定颜色**的所有色块（可能 0、1、2 个），每个带 `(X, Y, ANGLE)`。
- VM **不感知区域**：发 `RED` 和发 `YELLOW` 对 VM 来说没有区别，它不区分当前是物块区还是托盘区。
- **区域由机械臂所在的拍照位姿决定**：总控知道当前机器人停在哪个观察位，于是把裸颜色查询结果解释为"源区方块"或"目标托盘"。
- VM 采图由 `CAPTURE` 触发并等待新文件；MVS 采图由总控直接软触发、取帧并原子发布 JPEG。

## 坐标系说明

```text
相机坐标系（VM 输出）          机器人基坐标系（运动目标）
    X (mm) ──→                    X (m) ──→
    Y (mm) ──→      转化矩阵       Y (m) ──→
    Z = 固定高度   ──────────→    Z (m) ──→
```

- VM 输出：`(x_mm, y_mm)` 相对于相机自身原点（光轴中心）。
- 物体对象 `VisionObject` 携带 `capture_pose`：检测瞬间的机器人位姿，后续坐标解算依赖它。
- 相机系 mm → 基坐标米的转换由 `VmDetectAdapter.detect` 内联完成（issue #424：原
  `transform/coordinate.py` 三行算术内联，包退役）：
  - `target = capture_pose.xy + (x_mm, y_mm)/1000 + camera_to_suction_dx/dy`，Z = `work_z`。
  - 吸取/放置位姿合成（`compute_pick_target` / `compute_place_target`）在 `RobotService`。
- **消歧/占用比较全部在机器人基坐标系进行**：不同拍照位姿下的相机坐标不能直接比较。

## 数据模型

`src/embodied_agent/vision/models.py`：

```python
@dataclass
class VisionObject:
    x: float
    y: float
    angle: float = 0.0
    capture_pose: RobotPose | None = None

    def to_base(self, transformer): ...
    def distance_to(self, other: "VisionObject") -> float: ...

@dataclass
class BlockObject(VisionObject):
    color: str = ""
    def to_pick_pose(self, transformer) -> RobotPose: ...

@dataclass
class TrayObject(VisionObject):
    color: str = ""
    def to_place_pose(self, transformer) -> RobotPose: ...

@dataclass
class DetectResult:
    command: str
    objects: list[VisionObject] = field(default_factory=list)
    not_found: bool = False
    image_path: str = ""
    timestamp: str = ""

@dataclass(frozen=True)
class PlacementMeasurement:
    measured: VisionObject | None      # 最近点块观测（基坐标，米）；未检出为 None
    distance_m: float | None           # 最近点距期望槽位的距离
    image_path: str | None             # 证据帧路径（含失败帧）
    failure: Literal["not_detected", "out_of_tolerance"] | None  # None=在槽
```

`src/embodied_agent/vision/service.py` 同时定义 `VisionSelectionResult` / `SelectionCandidate`（详细定位结果）与 `PlacementMeasurement`（落槽测量结果）。

`src/embodied_agent/vision/colors.py`：中英文颜色映射。

```python
ZH_TO_EN = {
    "红": "RED", "橙": "ORANGE", "黄": "YELLOW",
    "绿": "GREEN", "蓝": "BLUE", "紫": "PURPLE",
}

def to_en(color: str) -> str: ...   # 中文/英文 → VM 大写命令
def to_zh(color: str) -> str: ...   # 英文 → 中文播报/日志
```

VM 命令只接受六种大写颜色。`to_en` 未知颜色会原样转大写，由 VM 以 `ERROR` 回执拒绝。

## TCP 协议（V2.0）

权威说明见 `docs/VisionMaster_TCP视觉接口协议.md`。当前代码实现为 `src/embodied_agent/vision/vm/protocol.py` 中的 `VmProtocolV2`。

### 检测命令

- 请求：`RED\r\n`（裸颜色，**废弃旧 `B_RED`/`T_RED` 前缀**）。
- 识别到目标：`BRANCH;<COUNT>;<COLOR>;<POINTS>;\r\n`
  - 每个点：`(X;Y;ANGLE)`，多个点连续拼接。
  - 示例：`BRANCH;2;RED;(-47.437;-232.965;-9.174)(-15.530;-51.353;-0.348);\r\n`
- 零结果：`BRANCH;0;<COLOR>;;\r\n`
- 非法命令：`ERROR;0;<COMMAND>;\r\n`

### 拍照命令

- 请求：`CAPTURE\r\n`（命令文本由 `.env` 的 `VISION_CAPTURE_CMD` 配置，默认 `CAPTURE`）。
- 回执弱解析：含 `FAILED` 判失败，其余视为成功；含 `ERROR` 判为错误。
- 图片命名：`00_YYYYMMDDhhmmssXXXX.jpeg`，保存在 `IMAGE_DIR` 目录，VM 侧最多保留 50 张。
- 总控取图策略：拍照前记录当前最新图片，发送命令后轮询等待出现 `mtime` 更新的 `00_*.jpeg`，避免读到旧图。

### 区域机制

- VM 不感知区域。
- 区域由机械臂拍照位姿决定；测试服务端用 `--region {block,tray}` 在启动时定死当前观察区。
- 同一颜色在一条连接内多次查询，结果始终一致。

## VmClient —— 纯 TCP 连接层

`src/embodied_agent/vision/vm/client.py`。

```python
class VmClient:
    def __init__(self, host, port, timeout=5.0,
                 image_dir="./data/images",
                 protocol=None,
                 capture_cmd="CAPTURE",
                 logger=None): ...

    async def connect(self) -> bool: ...
    async def disconnect(self) -> None: ...
    async def close(self) -> None: ...
    @property
    def is_connected(self) -> bool: ...

    async def apply_config(self, *, host: str, port: int,
                           timeout: float, image_dir: str) -> None: ...
    async def probe(self) -> bool: ...
    async def send_command(self, command: str, *, timeout: float | None = None) -> str: ...
    async def detect_objects(self, color: str) -> DetectResult: ...
    async def capture_task_card(self, wait_timeout: float = 3.0) -> str: ...
```

关键行为：

- 全异步，基于 `asyncio.StreamReader/StreamWriter`。
- 一问一答串行：通过 `asyncio.Lock` 保证并发调用不会交错；发送后持续 `readline()` 直到收到 `\r\n`。
- `VmClient` 与 `RobotClient` 共用 `TcpLineClient`：建连失败和已建连后的超时、EOF、reset 等事务失败都会进入连接冷却；冷却期内排队/新增请求快速失败，不再逐个重连并重复等待完整超时。
- 通信失败会主动关闭 writer 并抛 `ConnectionError`，`is_connected` 随之反映真实状态。TCP 层不自动重试 `CAPTURE`、检测等结果可能已经在对端执行的命令，是否重试由明确了解业务语义的上层决定。
- `disconnect()` 是允许后续惰性重连的瞬时断开；终止型 `close()` 会主动打断挂起事务并禁止排队请求重新建连。运行时退出由 `VisionService.close()` 透传到该终止关闭。
- `apply_config`：热更新连接参数；`host`/`port` 变化时先断开再尝试重连一次。
- `probe`：真实探活。先尝试建连，然后发送非法命令 `PING`，利用协议 4.3 的 `ERROR` 回执验证对端进程确实活着。仅靠 socket 对象存在会被 TCP 半开连接欺骗，因此必须真实收发往返。
- `serve` 启动时直接调用 `VisionService.probe()`；只有 `PING` 完成协议请求/响应后才记录“VisionMaster 已连接”。纯 TCP 握手成功不代表 VM 协议服务业务就绪，探活失败只记录未连接，不阻塞主服务继续启动。

以上变更只收口 PC 侧连接生命周期与失败调度；VM 的 CRLF 分帧、现有命令名、响应字段、端口和 `VmProtocolV2` 解析规则均不改变。

## FrameSource —— 采图接缝

`src/embodied_agent/vision/capture.py` 定义最小 `FrameSource` 协议：`capture()`、`probe()`、
`close()`、`set_image_dir()`、`is_connected` 与稳定的 `backend_name`。`VmFrameSource` 只把
既有 `VmClient` 适配到该协议；`OpenCVDetectBackend` 和 `VisionService` 不感知具体采图实现。
组合根通过显式 `FRAME_SOURCE_FACTORIES` 注册表选择适配器。

`src/embodied_agent/vision/mvs.py` 的 `MvsFrameSource` / `MvsSdkDriver` 实现 MVS SDK 直连：

- 只枚举 GigE 相机；序列号优先、IP 可选，两者同时配置时必须指向同一台设备；均为空时只接受恰好一台相机。
- Python 封装从 `MVS_PYTHON_PATH` 加载；留空时按 `MVCAM_COMMON_RUNENV/Samples/Python/MvImport` 推导。厂商代码与 DLL 不进入仓库或 Python 依赖锁。
- 设备以独占方式打开，设置 GigE 最优包长、软件触发模式并复用连接；每次拍照执行软触发、取帧、SDK JPEG 编码、释放帧。
- SDK 与文件 I/O 全部经 `asyncio.to_thread` 移出事件循环；同一相机的探活、拍照与关闭由异步锁串行化。
- 图片先写隐藏临时文件，确认非空后原子改名为 `00_YYYYMMDDHHMMSSffffff.jpeg`；失败不留下半张正式图片。
- 当前 MVS 4.8 Python 文件保存接口只接受 ASCII 路径，路径不满足时明确报错，不静默改目录。
- 本机需安装 MVS SDK ≥ 4.8（4.8.1.2 / 5.0.0 实测通过）。≤3.x 旧版 Python 封装缺取帧/存图接口且按裸名加载 DLL，Python 3.8+ 下必然加载失败；SDK 缺失或过旧时 `MvsSdkNotAvailableError` 明确报错。
- `probe()` 保持布尔探活契约；失败原因以 `mvs_probe_failed` 事件落日志（模块 `vision`），操作员据此区分 SDK 缺失、无相机、多相机未指定等场景。断线重连时先完整释放旧会话（停流/关设备/毁句柄/Finalize）再重建，不泄漏句柄。

## VisionService —— 业务层与消歧

`src/embodied_agent/vision/service.py`。

台面模型（已放置、占用、建图先验、框角建档）已从 `VisionService` 迁出，统一由
`src/embodied_agent/agent/workspace.py` 的 `AssemblyWorkspace` 拥有。VisionService 只负责
检测与消歧算法，不持有任务状态；调用方通过 `hint_xy` / `exclude_near` 参数显式传入
建图先验与排除点。

### VisionService

```python
class VisionService:
    def __init__(self, vm: VmClient | None, backend: DetectBackend,
                 logger=None, image_presentation=None,
                 frame_source: FrameSource | None = None): ...

    @property
    def is_connected(self) -> bool: ...

    async def apply_config(self, *, host, port, timeout, image_dir): ...
    async def probe(self) -> bool: ...
    async def detect_raw(self, color: str) -> DetectResult: ...

    async def capture_task_card(self) -> str: ...

    def color_calibration_available(self) -> bool: ...
    def position_prior_colors(self, required_colors: dict[str, set[str]]) -> dict[str, set[str]]: ...

    async def detect_blocks(self, color, capture_pose, *, waypoint) -> list[BlockObject]: ...
    async def detect_trays(self, color, capture_pose, *, waypoint) -> list[TrayObject]: ...

    async def find_block(self, color, capture_pose, *, waypoint) -> BlockObject | None: ...
    async def find_tray(self, color, capture_pose, *, waypoint) -> TrayObject | None: ...
    async def find_block_detailed(
        self, color, capture_pose, *, waypoint, hint_xy=None, exclude_near=None
    ) -> VisionSelectionResult: ...
    async def find_tray_detailed(
        self, color, capture_pose, *, waypoint, hint_xy=None, exclude_near=None
    ) -> VisionSelectionResult: ...
    async def confirm_placed(
        self, tray_color, capture_pose, *, waypoint,
        block_color=None, expected_xy=None
    ) -> bool: ...
    async def measure_placement(
        self, block_color, capture_pose, *, waypoint, expected_xy
    ) -> PlacementMeasurement: ...

    def base_position(self, obj: VisionObject) -> (float, float): ...
```

关键行为：

- `detect_blocks` / `detect_trays` 都向 VM 发**同一个裸颜色命令**；区别只在调用方传入的 `capture_pose` 以及结果包装成 `BlockObject` 还是 `TrayObject`。
- `find_block_detailed` / `find_tray_detailed` 是正式业务的权威选择接口：检测和消歧只做一次，并返回 `VisionSelectionResult`。
- `find_block` / `find_tray` 调用对应详细接口并只返回 `selected`，是保持原有签名语义的兼容包装，不存在另一套选择规则。
- `hint_xy`（`tuple[float, float] | None`）：调用方传入的建图先验位置提示；多候选时取离该点最近的候选，原因记为 `nearest_mapped_hint`。
- `exclude_near`（`list[tuple[float, float]] | None`）：调用方额外排除点（如任务二已放置位置、补偿会话的会话内已放置落点）走 20 mm 就近排除（`DISAMBIGUATE_THRESHOLD_M`）；排除算法只此一份，状态各归各。
- 详细结果的每个 `SelectionCandidate` 同时保留像素检测字典（中心、角点、面积等）、世界坐标对象、是否排除/选中、原因、到最近排除点的距离和到位置先验的距离；结果本身还保留最终选择原因、原图路径、解算平面（`plane`）和颜色档案状态。
- 同色消歧排除位于任一排除点 20 mm 内的候选；若仍有多个候选且存在 `hint_xy`，则取离先验位置最近的一个。没有候选、全部候选被排除、按先验选择和取首个可用候选分别给出明确原因。
- `measure_placement` 是 OpenCV 后端的落槽测量（按逐检测估高的解算平面检测槽内物块顶面）：统一双帧复核；取离期望槽位最近的块；距离 ≤ `_CONFIRM_SLOT_TOLERANCE_M`（20 mm）判为在槽，检出但在别处判为误放，两帧皆空判为未检出。返回结构化 `PlacementMeasurement`，供生产复检与补偿学习共用证据。
- `confirm_placed` 在 OpenCV 后端且调用方提供 `block_color` 与 `expected_xy` 时，直接消费 `measure_placement` 的成败语义；否则维持旧口径：在托盘拍照位查该颜色托盘，托盘色块消失/遮挡为成功，仍清晰可见为失败。方块与托盘同色时仍按同色不可视觉判定处理，不调用块色落槽测量。
- `base_position(obj)` 返回后端已经解算出的机器人基坐标 `(x, y)`，供 `AssemblyWorkspace` 记录放置结果。
- `color_calibration_available()` 按当前实际接线返回是否支持本地颜色标定，避免配置已切换但尚未重启接线时误放行。
- `position_prior_colors(required_colors)` 是装配位置先验的颜色门：OpenCV 仅允许已有本地颜色档案的颜色参与先验采样；VM 视 VisionMaster 内部标定经验为有效，保留全部请求颜色。它不改变正式检测的 HSV/档案策略、Homography 标定、候选过滤或本次任务所需颜色的完整性要求。

### 与任务二工作区的关系

`src/embodied_agent/agent/workspace.py` 的 `AssemblyWorkspace` 是台面模型的唯一 owner：

- 记录已放置：`record_placement(block_color, tray_color, tray_base, confirmed=True/False)`。
- 提供排除集：`placed_exclusions()` 返回已放置方块的基坐标元组。
- 提供先验 hint：`prior_positions(obj)` 返回某对象的建图先验位置元组（清单语义形状，现行实现恰为 0 或 1 个）。
- 板位姿跟随裁决：`follow_trigger` / `follow_board` / `commit_board_follow`，提交顺序保证补偿持久化成功后才会发布内存先验。

`AssemblyStepExecutor` 在定位方块/托盘时，把 `hint_xy` 与 `exclude_near` 显式传入 `VisionService`；视觉只执行排除与选择算法，不感知「这是已放置位置还是建图先验」。

### 落槽测量与详细定位参数扩展

> **实现演进说明（2026-10-01，同步 final 定型）**：本节 `measure_placement` 按「逐检测估高的解算平面」描述为早期口径。现行实现：正式任务走等高 `TaskGeometry` 表面路径（`detect_on_surface`，issue #1813 工包 C），落槽复检解算平面为槽底存档 + 块高已知平面 `PLANE_SLOT_BLOCK_TOP`（2026-09-25 红块事故修复）；逐检测估高仅作校准交叉校验保留。复检门为 20 mm 中心距 + 15° 角差（ADR 0030）。其余双帧复核、最近点原则、结构化结果等语义不变。

#### `measure_placement`

`measure_placement(block_color, capture_pose, *, waypoint, expected_xy)` 是 OpenCV 后端的落槽测量接口，issue #310 把它从补偿会话的手搓复检循环里收编到 `VisionService`，供生产放置确认与补偿学习共用同一语义。

- **解算平面为槽内物块顶面**：检测的是落在槽内的物块顶面（逐检测估高），而不是托盘底板。
- **统一双帧复核（issue #193）**：连续拍两帧；若第一帧空检不立即判失败，第二帧仍空才返回 `failure="not_detected"`，避免单帧漏检把真实落点误判为未放置。
- **最近点原则**：两帧中只要有一帧检出，就取离 `expected_xy` 欧氏距离最近的块作为本次测量对象。
- **槽位容差**：最近点距离 ≤ `vision.service._CONFIRM_SLOT_TOLERANCE_M`（20 mm）判为在槽（`failure=None`）；超过容差返回 `failure="out_of_tolerance"`，给出块实际偏离期望槽位的距离。
- **结构化结果**：`PlacementMeasurement` 同时携带 `measured`（最近点观测）、`distance_m`、`image_path`（证据帧，含失败帧）与 `failure`，方便调用方按需落盘或区分失败原因。
- **展示旁路不变（issue #294）**：`measure_placement` 内部仍走 `_publish_batches` 发布证据帧；补偿会话未设置 `task_image_stage`，因此不会向首页推送，与原先生产复检的展示契约一致。

调用方前置校验后端：VM 后端无落槽测量能力，直接调用会抛 `RuntimeError`。

#### `find_block_detailed` / `find_tray_detailed` 的 `hint_xy` 与 `exclude_near`

两个详细定位接口均新增可选参数：

- `hint_xy: tuple[float, float] | None`：建图先验位置提示。调用方（`AssemblyWorkspace`）通过它把建图先验传入视觉；多候选且存在 hint 时取离 hint 最近的候选，选择原因记为 `nearest_mapped_hint`。
- `exclude_near: list[tuple[float, float]] | None`：调用方排除点。任务二已放置位置、补偿会话本会话已放置落点等走同一条 20 mm 就近排除（`DISAMBIGUATE_THRESHOLD_M`）；状态归调用方持有，排除算法归 `VisionService`。

排除原因统一标记为 `near_placed_object`，不再区分是任务二已放置位置还是调用方传入的其他排除点。

调用流程示例：

```python
# 任务二单步定位托盘
vision.find_tray_detailed(
    "黄", capture_pose, waypoint="target_area_obs",
    hint_xy=workspace.prior_positions(WorkspaceObject.tray("黄"))[0] or None,
    exclude_near=list(workspace.placed_exclusions()),
)
```

`AssemblyWorkspace` 通过 `prior_positions` 与 `placed_exclusions` 暴露形状，视觉只执行排除与选择。

### 检测后端接缝

`src/embodied_agent/vision/backend.py` 只定义 `DetectBackend`。这是一个真实接缝：`VmDetectAdapter` 与 `OpenCVDetectBackend` 两个 adapter 都实现 `detect` / `reload` / `remove`；VM 无本地相机模型概念，OpenCV 据全局相机模型解算基坐标。

原先仅由 OpenCV 实现的 `EvidenceBackend` 以及向调用方暴露具体能力的 `VisionService.evidence_backend` 已删除。带证据检测、同帧多色检测和放置工作高度解析仍由 `OpenCVDetectBackend` 提供 concrete 实现，但只在 VisionService 内部使用；业务调用方通过 `detect_*_with_evidence`、`detect_*_multi`、`find_*_detailed` 等 VisionService 高阶接口取得结果。VM 的正式检测行为不变：基础检测继续走 `DetectBackend`，多色检测继续逐色执行。

### OpenCV 正式检测与运行元数据

VisionService 的详细定位与同帧多色路径在内部调用 concrete `OpenCVDetectBackend.detect_with_evidence` / `detect_colors`，其像素级检测统一委托 `DetectionService`（`src/embodied_agent/vision/opencv/detection_service.py`）。`DetectionService` 是色块检测的统一入口，构造时注入 `ColorDetector` 与 `ColorProfileStore`，对外暴露显式 `SearchPolicy`：

- `PROFILE_THEN_DEFAULT`：有档案用档案，无档案回退默认阈值——**工作检测**与**九点标定扫点（sweep）**使用（sweep 侧另有二级降级：档案存在但档案检测空检时，自动用 `UNION` 兜底重试一次，兜底命中则 `color_profile` 标 `fallback` 并提醒档案可能失效或采错颜色，issue #129）。
- `UNION`：档案 ∪ 默认阈值并集，档案命中优先去重——**颜色标定页找候选**使用（重做标定时旧档案可能失效，单靠旧范围会漏掉要重采的块）。
- `DEFAULT_ONLY`：仅默认阈值——**VM 模式九点标定**保持旧行为。

调用流程：

1. 从全局相机模型（`camera_model_store`，#590）解析解算平面：槽底存档（`slot_floor`）或逐检测估高（`None`），据此选择模型与平面基准。
2. 通过当前 `FrameSource` 获取一张本次新图片（VM `CAPTURE` 或 MVS SDK 软触发）。
3. 颜色统一经 `to_en` 归一化。
4. `DetectionService.detect(image, color, waypoint, policy=PROFILE_THEN_DEFAULT)` 返回像素候选与本次使用的档案状态（`calibrated` / `default`；九点标定 sweep 兜底命中时为第三个值 `fallback`，表示档案未命中、由 `UNION` 兜底检出，档案仍需到颜色标定页核查重采，issue #129）。
5. 全局相机模型（内参 + 畸变 + 平面基准）把中心与角点解算为世界坐标和世界角度，并应用拍照位姿相对标定位姿的位移补偿。
6. `OpenCVDetectionBatch` 返回世界坐标对象、像素检测结果、原图路径，以及本次实际使用的解算平面 `plane` 和 `color_profile`。

常规检测后端仍允许缺少档案时使用默认 HSV 阈值，以保持既有正式任务和校核工具兼容。

颜色标定路由不属于检测后端接缝：它直接使用 `cli.py` 组合根注入的共享 `DetectionService` 读取颜色档案并执行 `find_candidates`，通过 VisionService 完成拍照和标定写入后的 `reload_calibration`，并调用 `VisionService.color_calibration_available()` 按当前实际接线判断是否支持 OpenCV 本地颜色标定。该调整不改变 `/api/calibration/color/*` 的 REST 路径、请求体或响应字段。

## "同色冲突"问题

### 问题描述

红方块放到黄色托盘上后，在托盘区发 `RED`：

- VM 看到两个红色物体：红色托盘色块、黄托盘上的红方块。
- VM **全部返回**，不做判断。

反过来，在源区检测 `RED` 时如果视野有重叠，也可能看到目标区的红方块。

### 处理方案：基坐标系消歧

`VisionService` 不依赖命令前缀区分区域，而是由调用方显式传入排除点与先验 hint：

1. `AssemblyWorkspace` 维护 `placed_exclusions()`：每次放置成功后记录托盘基坐标。
2. 检测返回多个同色结果时，把每个候选先转成基坐标。
3. 若候选基坐标落在任一排除点 20 mm 范围内，则判定为"已放置的方块"并排除。
4. 剩余候选即为真正的托盘/源区目标。
5. 仍有多候选时，若调用方传入 `hint_xy`（建图先验），取离先验位置最近的一个。

### 异色放置的确认边界

OpenCV 后端（issue #310）：`confirm_placed` 在调用方提供 `block_color` 与 `expected_xy` 时，直接消费 `measure_placement` 的落槽测量结果：

- 双帧皆空 → `failed`（未放置或掉落）；
- 检出但偏离期望槽位 > `_CONFIRM_SLOT_TOLERANCE_M` → `failed`（误放）；
- 检出且在容差内 → `confirmed`。

VM 后端，或 OpenCV 调用方未提供块色/期望位姿时，维持旧口径：在托盘拍照位再次查询托盘色，托盘色块消失/被遮挡判为 `confirmed`，仍清晰可见判为 `failed`。

方块色与目标托盘色相同时，放置后仍检测到一个同色候选，无法仅凭当前颜色检测判断该候选是方块还是托盘色块；候选消失也不能独立证明物理放置成功。任务对象因此对该情况使用 `indeterminate` 语义，机械臂放置命令正常完成后按步骤完成处理，日志明确记录“同色不可视觉判定”。

不得在复测前提前写入 `AssemblyWorkspace` 来过滤目标位置候选，否则复测会由预写状态自证成功。

## 坐标获取完整流程

```text
1. 机械臂移动到源区观察位（预设点位）
2. GETPOSE → 记录当前位姿 capture_pose
3. vision.find_block("红", capture_pose, waypoint="source_area_obs") → BlockObject | None
4. 若找到：block.to_pick_pose(transform) → RobotPose（吸取位姿）
5. 机械臂移动到吸取位姿 → 吸取方块
6. 移动到托盘观察位 → GETPOSE → capture_pose
7. vision.find_tray("黄", capture_pose, waypoint="target_area_obs") → TrayObject | None
8. 若找到：tray.to_place_pose(transform) → RobotPose（放置位姿）
9. 放置
10. 异色 OpenCV：vision.confirm_placed(
      "黄", capture_pose, waypoint="target_area_obs",
      block_color="红", expected_xy=(tray.x, tray.y)
    ) → confirmed / failed；
    异色 VM：vision.confirm_placed("黄", capture_pose, waypoint="target_area_obs") → confirmed / failed；
    同色：indeterminate
11. workspace.record_placement(block_color, target_color, tray_base, confirmed=...) → 记录占用与位置保护
```

## 异常处理

| 异常 | 检测方式 | 处理 |
|------|----------|------|
| VM 连接失败 | `connect()`/`probe()` 失败 | 预检/Web 提示检查 `VISION_HOST`/`VISION_PORT`，可热更新重试 |
| MVS SDK/相机不可用 | SDK 加载、枚举、独占打开或 `probe()` 失败 | 检查 SDK、GigE 网卡和设备选择器；修复后重试探活 |
| MVS 设备不唯一 | 未配置选择器且枚举到多台，或序列号/IP 不匹配 | 配置 `MVS_CAMERA_SERIAL` 或 `MVS_CAMERA_IP` 后重启 |
| MVS 软触发/取帧/存图失败 | SDK 返回非零十六进制错误码 | 释放已取得帧并明确上抛；不自动切换 VM |
| 命令超时无响应 | `asyncio.wait_for(readline())` 超时 | 关闭连接、进入冷却并抛 `ConnectionError`；不自动重试命令 |
| 某颜色返回零结果 | `DetectResult.not_found == True` | 流程层播报"未检测到"并跳过/重试 |
| 同色多物体无法消歧 | `_disambiguate` 排除后无候选 | 返回 `None`，流程层处理 |
| 响应格式异常 / `ERROR` / `FAILED` | `VmProtocolV2` 弱匹配抛 `VmProtocolError` | 不执行动作，向上抛错 |
| TCP 半开连接 | `probe()` 真实收发 `PING` | 失败时关闭 writer 并进入冷却，避免误报已连接及并发重连雪崩 |
| 拍照后未等到新图 | `_wait_for_new_image` 超时 | 返回最新图路径或空字符串，Debug 页返回 502 |
| 图片目录为空 | `_latest_image()` 无 `00_*.jpeg` | 返回空字符串，调用方处理 |

## 调试与冒烟体系

原 Web Debug 页的独立视觉探活/裸检测/拍照模块已经删除，`/api/debug/vision/*` 不再注册。
颜色识别验证迁移到实验性任务二会话：它调用正式 `find_block_detailed` /
`find_tray_detailed` 和单步装配业务，能够制造并展示真实的托盘区同色歧义。该变更不影响
VM 冒烟服务、`embodied-agent debug vm` CLI、`VisionService.probe` /
`capture_task_card` 或标定页面。

### CLI 调试命令

`src/embodied_agent/cli.py`：

```bash
python -m embodied_agent.cli debug vm \
  --region {block,tray} \
  --host 0.0.0.0 --port 8000 \
  --capture-image {taskcard1,taskcard2} \
  --capture-fail \
  --move 黄:红 --move 绿:蓝
```

说明：

- `--region`：冒烟服务固定观察的区域（block=物块区，tray=托盘区）。
- `--capture-image`：指定后，`CAPTURE` 固定从 `data/image_pool/.single_<name>/` 单文件照片池返回该任务卡照片。
- `--capture-fail`：模拟拍照失败，`CAPTURE` 一律回 `FAILED`。
- `--move 块:盘`：指定已完成的移动（可多次），中英文颜色均可。

### 冒烟服务端

`tools/vm_smoke_server/main.py`：

- 有状态 TCP 服务端，协议与 VM V2.0 对齐。
- 启动时通过 `--region` 固定观察区域；所有颜色查询都返回该区结果。
- 支持 `initial`（六个物块均未移动）和 `moved BLOCK:TRAY ...` 两种模式。
- `CAPTURE` 按真机命名规则写 `00_*.jpeg` 到 `--image-dir`；照片池 `--image-pool` 循环取图；为空时写占位 JPEG。
- `--capture-fail` 模拟失败回执。

### 图片查看接口

`src/embodied_agent/gui/routes.py`：

- `GET /api/images`：列出 `IMAGE_DIR` 下最新的 20 张图片（`*.jpeg`/`*.jpg`，排除 `_` 前缀的内部文件）。
- `GET /api/images/{filename}`：返回单张图片。使用 `ETag`（`mtime_ns-size`）支持条件请求 304；响应头带 `Cache-Control: no-cache`，保证浏览器每次重新验证，覆盖同名文件也能正确刷新。

## 文件结构

```text
src/embodied_agent/vision/
├── __init__.py
├── capture.py              # FrameSource 接缝、VmFrameSource 与显式工厂注册表
├── mvs.py                  # MVS SDK GigE 枚举、选机、软触发与原子 JPEG 发布
├── service.py              # VisionService（检测路由、消歧、复测；不持有任务状态）
├── models.py               # VisionObject / BlockObject / TrayObject / DetectResult
├── colors.py               # ZH_TO_EN 映射与 to_en / to_zh
├── vm/
│   ├── client.py           # VmClient（异步 TCP，连接/探活/拍照/取图）
│   ├── protocol.py         # VmProtocolV2（协议 V2.0 请求构造与响应解析）
│   └── adapter.py          # VmDetectAdapter（VM 检测 + 相机→基坐标内联解算）
└── opencv/
    ├── backend.py          # OpenCVDetectBackend（FrameSource+DetectionService+全局相机模型）
    ├── detection_service.py # DetectionService：色块检测统一入口 + SearchPolicy
    ├── detector.py         # ColorDetector（HSV 颜色块检测管线）
    ├── homography.py       # HomographyModel（纯数学：单应性求解+像素→世界坐标映射）
    └── color_profile.py    # 颜色档案：按观察位采样、持久化、编译

src/embodied_agent/calibration/
└── homography_sweep.py    # HomographySweepService（相机模型标定会话：扫点 + 求解 + 发布，issue #590/#649）

src/embodied_agent/gui/
└── routes.py               # /api/images/*、标定与业务端点

src/embodied_agent/cli.py   # debug vm 命令

tools/vm_smoke_server/
└── main.py                 # VM 冒烟服务端
```

## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 主控 / 任务对象 | `vision.find_block(color, pose, waypoint=...)` | 抓取前定位源区方块 |
| Agent 主控 / 任务对象 | `vision.find_tray(color, pose, waypoint=...)` | 放置前定位目标托盘 |
| 单步装配 | `vision.find_*_detailed(..., hint_xy=..., exclude_near=...)` | 与正式选择同源的候选、坐标和消歧证据 |
| 补偿会话 | `vision.find_tray_detailed(..., exclude_near=...)` | 本会话已放置落点的额外排除 |
| Agent 主控 / 任务对象 | `vision.capture_task_card()` | 任务卡拍照 |
| Agent 主控 / 任务对象 | `vision.confirm_placed(color, pose, block_color=..., expected_xy=...)` | 异色放置后复测；OpenCV 走落槽测量，VM 走后端旧口径 |
| 生产复检 / 补偿会话 | `vision.measure_placement(block_color, pose, waypoint=..., expected_xy=...)` | 块顶层落槽测量（双帧复核 + 最近点 + 容差） |
| Agent 主控 | `workspace.record_placement(...)` / `workspace.is_tray_occupied(...)` / `workspace.placement_of(...)` | 放置记录与占用检查 |
| 预检 | `vision.probe()` | 真实探活 |
| Robot 模块 | 提供 `RobotPose`（`GETPOSE`） | 检测时记录 `capture_pose` |
| Config | 提供检测/采图后端、VM 连接参数、MVS SDK/选机参数与 `image_dir` | 组合根装配及热更新 |
| GUI | `GET /api/images/{filename}` | 图片展示 |
