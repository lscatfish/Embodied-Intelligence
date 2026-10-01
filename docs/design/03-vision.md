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
  - 抓取/放置目标位姿组装由 `VisionService.build_pick_target` / `build_place_target` 单点完成
    （issue #637：全触摸链 z 语义下沉视觉服务，调用方零取数）。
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
    def to_pick_target(self) -> PickTarget: ...

@dataclass
class TrayObject(VisionObject):
    color: str = ""
    def to_place_target(self) -> PickTarget: ...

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
    pixel: dict | None = None          # 最近点检测的像素 dict（归中双拍复用粗拍像素，issue #673）
```

`src/embodied_agent/vision/service.py` 同时定义 `VisionSelectionResult` / `SelectionCandidate`（详细定位结果）与 `PlacementMeasurement`（落槽测量结果）。

颜色词表唯一实现地在 `src/robot_protocol/colors.py`（issue #678/#1812；原
`embodied_agent/vision/colors.py` 转发层已按 ADR 0017「不留 re-export」前例删除）。

**#1812 九色分域**：方块共九色（红橙黄绿蓝紫 30mm 顶面 + 青粉棕 28mm 顶面），托盘槽位
严格六色（青/粉/棕无槽位）。`ZH_TO_EN` 是全 9 色词表；消费方按域取有序色表
（`BLOCK_COLORS_ZH` 九色 / `TRAY_COLORS_ZH` 六色 / `BLOCK_ONLY_COLORS` 补集三色），
托盘遍历一律用 `TRAY_COLORS_*`，不得随词表扩成九色。顶面边长规格在
`robot_protocol/block_specs.py` 的 `block_edge_m` 单点实现。

```python
# src/robot_protocol/colors.py
ZH_TO_EN: dict[str, str] = {
    "红": "RED", "橙": "ORANGE", "黄": "YELLOW",
    "绿": "GREEN", "蓝": "BLUE", "紫": "PURPLE",
    "青": "CYAN", "粉": "PINK", "棕": "BROWN",
}
BLOCK_COLORS_ZH = ("红", "橙", "黄", "绿", "蓝", "紫", "青", "粉", "棕")  # 方块九色
TRAY_COLORS_ZH = ("红", "橙", "黄", "绿", "蓝", "紫")                     # 托盘六色
BLOCK_ONLY_COLORS = ("青", "粉", "棕")                                   # 块独占三色（无槽位）

def to_en(color: str) -> str: ...   # 中文/英文（含"红色"别名）→ VM 大写命令
def to_zh(color: str) -> str: ...   # 英文 → 中文播报/日志
```

`to_en`/`to_zh` 接受中文（含"红色"等自然别名）与英文，未知颜色原样返回（`to_en` 转大写后
由 VM 侧以 `ERROR` 回执拒绝）。VM 六色 N+0 兼容路径仍只走托盘六色（`TRAY_COLORS_*`）；
青/粉/棕三色只由 OpenCV 等高任务路径消费。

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
                 frame_source: FrameSource | None = None,
                 surface_measure_policy=None, surface_evidence_policy=None): ...

    @property
    def is_connected(self) -> bool: ...

    async def apply_config(self, *, host, port, timeout, image_dir): ...
    async def probe(self) -> bool: ...
    async def detect_raw(self, color: str) -> DetectResult: ...

    async def capture_task_card(self) -> str: ...

    def color_calibration_available(self) -> bool: ...
    def position_prior_colors(self, required_colors: dict[str, set[str]]) -> dict[str, set[str]]: ...

    # 抓放目标高度组装（issue #637：全触摸链 z 语义单点，调用方零取数）
    def build_pick_target(self, block, *, press_m=None) -> PickTarget: ...
    def build_place_target(self, tray, *, press_m=None) -> PickTarget: ...
    def build_stack_target(self, support, *, geometry, press_m=None) -> PickTarget: ...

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
        block_color=None, expected_xy=None, exclude_near=None
    ) -> bool: ...
    async def measure_placement(
        self, block_color, capture_pose, *, waypoint, expected_xy
    ) -> PlacementMeasurement: ...

    # 等高任务几何（issue #1813 工包 C）：已知支撑面定位，正式任务替代逐检测估高
    def surface_tasks_available(self) -> bool: ...
    def geometry_snapshot(self) -> TaskGeometry: ...
    def validate_geometry(self, geometry) -> None: ...
    async def find_block_on_surface(
        self, color, capture_pose, *, waypoint, geometry, surface,
        hint_xy=None, exclude_near=None
    ) -> VisionSelectionResult: ...
    async def measure_block_on_surface(
        self, color, capture_pose, *, waypoint, geometry, surface,
        expected_xy, support=None, reference_angle_deg=None
    ) -> SurfaceMeasurement: ...
    async def detect_blocks_on_surface(
        self, colors, capture_pose, *, waypoint, geometry, surface
    ) -> dict[str, OpenCVDetectionBatch]: ...

    # 源区原位检查 / 携带块检查（issue #1813 工包 C，算法在 opencv/origin_inspection）
    async def inspect_source_origin(
        self, reference, capture_pose, *, waypoint, geometry, policy=None
    ) -> OriginInspection: ...
    async def inspect_carried_block(
        self, color, captures, *, geometry, policy=None
    ) -> CarriedInspection: ...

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
- `measure_placement` 是 OpenCV 后端的落槽测量（解算平面 = 落槽块顶已知平面
  `PLANE_SLOT_BLOCK_TOP`，槽底存档 + 块高，2026-09-25 红块事故修复；存档缺省窗口期
  降级回逐检测估高）：统一双帧复核；取离期望槽位最近的块；距离 ≤ `_CONFIRM_SLOT_TOLERANCE_M`
  （20 mm）判为在槽，检出但在别处判为误放，两帧皆空判为未检出。返回结构化
  `PlacementMeasurement`，供生产复检与补偿学习共用证据。空检出受控回退：档案链空检出时
  默认阈值同帧复检，全帧唯一候选才采纳，先验位置不再否决（#1891 + ADR 0030-4）。
- **等高任务几何（issue #1813 工包 C）**：正式任务以已知支撑面定位——`geometry_snapshot()`
  冻结 `TaskGeometry`（模型 + 平面存档 + 块高 + 指纹，`build_task_geometry` 单点构造），
  `validate_geometry()` 校验指纹（不符抛 `GeometryChangedError`）；`surface_tasks_available()`
  是能力查询（OpenCV 后端 + 平面存档齐备为 True，VM 为 False，任务预检用）。`find_block_on_surface`
  / `measure_block_on_surface` / `detect_blocks_on_surface` 按 `geometry.contact_z(surface)`
  固定接触高度解算（`ObservationSurface` 四表面：源区块顶 T+H / 槽面 S / 底层块顶 S+H /
  二层块顶 S+2H），替代逐检测估高；逐检测估高（`estimate_touch_zs`）仅作校准交叉校验保留。
  `measure_block_on_surface` 复检门（`SurfaceMeasurePolicy` 构造注入）：中心误差 ≤20 mm +
  上层块角差 ≤15°（mod 90 语义）+ 承载足迹 ±1 mm（ADR 0030，歪块记完成）；入槽复检经
  `reference_angle_deg` 传当步槽建档角走同一角差门（issue #1892）。层判别（`assess_block_surface`）
  自 2026-09-24 起只作诊断证据、不再产生失败类别。
- **源区原位检查与携带判别（issue #1813 工包 C）**：`inspect_source_origin` 四态裁决
  （empty / original_present / blocked / unknown）——基准帧块顶轮廓还原世界 XY 再投台面
  T 得到当前帧 ROI + 环带，环带 Lab 稳健中位/MAD 背景证据、候选占用/原色原规格比较、
  足迹内连续非背景连通域判 blocked；`inspect_carried_block` 同姿态横向基线两帧比较
  （随工具像素保持 vs 台面模型位移），基线不足/候选出视野不假确认。二者是持块异常原位
  归还（`AssemblyRecovery`，工包 F #1815）的视觉基础：原位 empty + 携带双帧基线证据才
  归还，归还原位由 SOURCE_BLOCK 表面复检确认。
- `confirm_placed` 在 OpenCV 后端且调用方提供 `block_color` 与 `expected_xy` 时，直接消费 `measure_placement` 的成败语义；否则维持旧口径：在托盘拍照位查该颜色托盘，托盘色块消失/遮挡为成功，仍清晰可见为失败。方块与托盘同色时仍按同色不可视觉判定处理，不调用块色落槽测量。
- `base_position(obj)` 返回后端已经解算出的机器人基坐标 `(x, y)`，供 `AssemblyWorkspace` 记录放置结果。
- `color_calibration_available()` 按当前实际接线返回是否支持本地颜色标定，避免配置已切换但尚未重启接线时误放行。
- `position_prior_colors(required_colors)` 是装配位置先验的颜色门：OpenCV 仅允许已有本地颜色档案的颜色参与先验采样；VM 视 VisionMaster 内部标定经验为有效，保留全部请求颜色。它不改变正式检测的 HSV/档案策略、Homography 标定、候选过滤或本次任务所需颜色的完整性要求。

### 与任务二工作区的关系

`src/embodied_agent/agent/workspace.py` 的 `AssemblyWorkspace` 是台面模型的唯一 owner：

- 记录已放置：`record_placement(block_color, tray_color, tray_base, confirmed=True/False)`；
  叠放关系 `record_stack` / `confirm_support` / `support_for_color`（S+H 表面证据才升级承载资格）。
- 提供排除集：`placed_exclusions()` 返回已放置方块的基坐标元组。
- 提供先验 hint：`prior_positions(obj)` 返回某对象的建图先验位置元组（清单语义形状，现行实现恰为 0 或 1 个）。
- 建档写入：`record_mapping(obj, base, frame_angle_deg)` 单帧六槽全检结果直接落先验（#1944：
  目标区主观察位一帧六槽同帧全检，与任务卡内容无关）。
- 板位姿跟随裁决：`follow_trigger` / `follow_board` / `commit_board_follow`，提交顺序保证补偿持久化成功后才会发布内存先验。

`AssemblySequence` / `AssemblyStepExecutor` 在定位方块/托盘时，把 `hint_xy` 与 `exclude_near`
显式传入 `VisionService`；视觉只执行排除与选择算法，不感知「这是已放置位置还是建图先验」。

### 落槽测量与详细定位参数扩展

#### `measure_placement`

`measure_placement(block_color, capture_pose, *, waypoint, expected_xy)` 是 OpenCV 后端的落槽测量接口，issue #310 把它从补偿会话的手搓复检循环里收编到 `VisionService`，供生产放置确认与补偿学习共用同一语义。

- **解算平面为落槽块顶已知平面 `PLANE_SLOT_BLOCK_TOP`**：槽底存档 + 块高（2026-09-25 红块事故修复）——块在槽内高度物理已知，掩码面积亏蚀（反光/斑驳）只脏 z 通道，不再经偏轴视差漏进 xy（修复前实测亏蚀 30% 下 xy 偏 ~9mm、z 低 ~52mm）。存档缺省（模块 2 未标定窗口期）降级回逐检测估高。
- **统一双帧复核（issue #193）**：连续拍两帧；若第一帧空检不立即判失败，第二帧仍空才返回 `failure="not_detected"`，避免单帧漏检把真实落点误判为未放置。
- **最近点原则**：两帧中只要有一帧检出，就取离 `expected_xy` 欧氏距离最近的块作为本次测量对象。
- **槽位容差**：最近点距离 ≤ `vision.service._CONFIRM_SLOT_TOLERANCE_M`（20 mm）判为在槽（`failure=None`）；超过容差返回 `failure="out_of_tolerance"`，给出块实际偏离期望槽位的距离。
- **空检出受控回退（#1891 + ADR 0030-4）**：档案链空检出时默认阈值同帧复检，全帧唯一候选才采纳（先验位置不再否决；远处候选由下游位置门如实判 `out_of_tolerance`）。
- **结构化结果**：`PlacementMeasurement` 同时携带 `measured`（最近点观测）、`distance_m`、`image_path`（证据帧，含失败帧）与 `failure`，方便调用方按需落盘或区分失败原因。
- **展示旁路不变（issue #294）**：`measure_placement` 内部仍走 `_publish_batches` 发布证据帧；补偿会话未设置 `task_image_stage`，因此不会向首页推送，与原先生产复检的展示契约一致。

调用方前置校验后端：VM 后端无落槽测量能力，直接调用会抛 `RuntimeError`。

**与等高复检的关系**：正式任务 tray 入槽复检（等高路径）经 `measure_block_on_surface`
（`ObservationSurface.SUPPORT_BLOCK`，S+H）与 `measure_placement` 共享 `PLANE_SLOT_BLOCK_TOP`
同源解算，复检门为中心误差 ≤20 mm + 上层块角差 ≤15°（ADR 0030，歪块记完成）；
`measure_placement` 保留为 VM 兼容路径 `confirm_placed` 与补偿学习的共享落槽语义
（双帧复核 + 最近点 + 20 mm 槽位容差）。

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

- `PROFILE_THEN_DEFAULT`：有档案用档案，无档案回退默认阈值——**工作检测**与**九点标定采集**使用（有档案且档案路径检出为空时，用默认阈值做一次旁路试检；旁路命中则记 warning「颜色档案疑似过期，请重新标定」（`color_profile_suspect_stale`），只告警不回退，守住有档案锁死的精度语义，issue #193）。
- `UNION`：档案 ∪ 默认阈值并集，档案命中优先去重——**颜色标定页找候选**使用（重做标定时旧档案可能失效，单靠旧范围会漏掉要重采的块）。
- `DEFAULT_ONLY`：仅默认阈值——**VM 模式九点标定**保持旧行为。

调用流程：

1. 从全局相机模型（`camera_model_store`，#590）解析解算平面语义：`PLANE_SLOT_FLOOR`
   （槽底存档，找槽）/ `PLANE_SLOT_BLOCK_TOP`（落槽块顶已知平面：槽底存档 + 块高，落槽复检，
   2026-09-25 红块事故修复）/ `None`（逐检测估高，方块找块与校准交叉校验），据此选择模型与平面基准。
2. 通过当前 `FrameSource` 获取一张本次新图片（VM `CAPTURE` 或 MVS SDK 软触发）。
3. 颜色统一经 `to_en` 归一化。
4. `DetectionService.detect(image, color, waypoint, policy=PROFILE_THEN_DEFAULT)` 返回像素候选与本次使用的档案状态（`calibrated` / `default`）；档案路径检出为空时做默认阈值旁路试检，旁路命中记 `color_profile_suspect_stale` 告警（只告警不回退，issue #193）。
5. 全局相机模型（内参 + 畸变 + 平面基准）把中心与角点解算为世界坐标和世界角度，并应用拍照位姿相对标定位姿的位移补偿。
6. `OpenCVDetectionBatch` 返回世界坐标对象、像素检测结果、原图路径，以及本次实际使用的解算平面 `plane` 和 `color_profile`。
7. **等高任务几何表面入口（issue #1813 工包 C）**：正式任务改走 `detect_on_surface` /
   `detect_colors_on_surface`——按冻结 `TaskGeometry` 的 `contact_z(surface)` 固定接触高度
   解算（已知支撑面定位，`ObservationSurface` 四表面），入口与曝光后两道指纹闸
   （`_guard_geometry`，中途换版弃帧抛 `GeometryChangedError`）；解算循环抽取 `_solve_batch`
   共享（估高 / 存档平面 / 任务表面三路单点）。逐检测估高（30mm 面积口径）保留用于校准
   交叉校验，但正式任务不允许用旧面积解算作新流程失败的 fallback（VM 六色 N+0 旧路径
   保留，`surface_tasks_available()` 为任务预检暴露能力查询）。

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

等高正式路径（工包 C）：tray 入槽复检改走 `measure_block_on_surface`（S+H 表面），复检门为
中心误差 ≤20 mm + 角度差 ≤15°（ADR 0030，歪块记完成）+ 足迹门（叠放）；`confirm_placed` /
`measure_placement` 语义保留给 VM 六色 N+0 兼容路径与补偿学习。

方块色与目标托盘色相同时，放置后仍检测到一个同色候选，无法仅凭当前颜色检测判断该候选是方块还是托盘色块；候选消失也不能独立证明物理放置成功。任务对象因此对该情况使用 `indeterminate` 语义，机械臂放置命令正常完成后按步骤完成处理，日志明确记录”同色不可视觉判定”。

不得在复测前提前写入 `AssemblyWorkspace` 来过滤目标位置候选，否则复测会由预写状态自证成功。

## 坐标获取完整流程

```text
1. 机械臂移动到源区观察位（预设点位）
2. GETPOSE → 记录当前位姿 capture_pose
3. vision.find_block("红", capture_pose, waypoint="source_area_obs") → BlockObject | None
4. 若找到：block.to_pick_target() → PickTarget（吸取目标，z = 台面触摸 + 块高 − 下压）
5. 机械臂移动到吸取位姿 → 吸取方块
6. 移动到托盘观察位 → GETPOSE → capture_pose
7. vision.find_tray("黄", capture_pose, waypoint="target_area_obs") → TrayObject | None
8. 若找到：tray.to_place_target() → PickTarget（放置目标，z = 槽底 + 块高 − 下压）
9. 放置
10. 异色 OpenCV：vision.confirm_placed(
      "黄", capture_pose, waypoint="target_area_obs",
      block_color="红", expected_xy=(tray.x, tray.y)
    ) → confirmed / failed；
    异色 VM：vision.confirm_placed("黄", capture_pose, waypoint="target_area_obs") → confirmed / failed；
    同色：indeterminate
11. workspace.record_placement(block_color, target_color, tray_base, confirmed=...) → 记录占用与位置保护
```

注：以上为通用流程示意。等高正式路径（工包 C）中，第 3/7 步改走 `find_block_on_surface`
（SOURCE_BLOCK 表面）与 `find_tray`（槽面 SLOT 仍走既有找槽路径），第 10 步复检改走
`measure_block_on_surface`（S+H，中心门 20mm + 角门 15°，ADR 0030）；叠放步另经
`build_stack_target` 组装叠放目标，复检走 S+2H 表面。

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

原 Web Debug 页的独立视觉探活/裸检测/拍照模块已经删除，`/api/debug/vision/*` 不再注册；
实验性"任务二识别调试"会话（`ColorRecognitionDebugSession/Task`）也已整体删除（issue #240），
Debug 路由收敛为机械臂手动调试（`/api/debug/arm/*`，`src/embodied_agent/debug/arm_routes.py`）。
颜色识别验证经正式任务路径（`find_block_detailed` / `find_tray_detailed` 与等高表面路径）
和颜色标定页完成，不再有独立调试会话。以上不影响 VM 冒烟服务、`embodied-agent debug vm`
CLI、`VisionService.probe` / `capture_task_card` 或标定页面。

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

`src/embodied_agent/gui/api/media.py`（`create_media_router`）：

- `GET /api/images`：列出 `IMAGE_DIR` 下最新的 20 张图片（`*.jpeg`/`*.jpg`，排除 `_` 前缀的内部文件）。
- `GET /api/images/{filename}`：返回单张图片。使用 `ETag`（`mtime_ns-size`）支持条件请求 304；响应头带 `Cache-Control: no-cache`，保证浏览器每次重新验证，覆盖同名文件也能正确刷新。
- 配套 `POST /api/camera/snapshot`（拍照预览，走 `VisionService.capture_preview`）与
  `GET /api/task-image-preview`（当前任务图片展示会话快照）。

## 文件结构

```text
src/embodied_agent/vision/
├── __init__.py
├── capture.py              # FrameSource 接缝、VmFrameSource 与显式工厂注册表
├── mvs.py                  # MVS SDK GigE 枚举、选机、软触发与原子 JPEG 发布
├── imaging_basis.py        # 现场成像基准档案（ImagingBasis + ImagingBasisStore，ADR 0031-6）
├── image_selector.py       # latest_capture_image：最新图选择原语（issue #1029）
├── service.py              # VisionService（检测路由、消歧、复测、等高表面、原位检查；不持有任务状态）
├── surface_geometry.py     # 等高任务几何纯层：ObservationSurface/TaskGeometry/复检门（工包 C）
├── models.py               # VisionObject / BlockObject / TrayObject / DetectResult
├── vm/
│   ├── client.py           # VmClient（异步 TCP，连接/探活/拍照/取图）
│   ├── protocol.py         # VmProtocolV2（协议 V2.0 请求构造与响应解析）
│   ├── adapter.py          # VmDetectAdapter（VM 检测 + 相机→基坐标内联解算）
│   └── task_image.py       # TaskImageStage / 图片阶段展示窄观察缝
└── opencv/
    ├── backend.py          # OpenCVDetectBackend（FrameSource+DetectionService+全局相机模型；表面入口 + 指纹闸）
    ├── detection_service.py # DetectionService：色块检测统一入口 + SearchPolicy（九色并发扇出）
    ├── detector.py         # ColorDetector（HSV 颜色块检测管线，九色）
    ├── color_arbitration.py # 跨色同块仲裁纯数学（#1871）
    ├── color_profile.py    # 颜色档案：按观察位采样、持久化、编译
    ├── lighting.py         # 光照自适应预处理（洗白场景 S 增强）
    ├── origin_inspection.py # 源区原位检查与携带检查（inspect_source_origin / inspect_carried_block）
    └── touch_estimate.py   # estimate_touch_zs：逐检测估高批处理（校准交叉校验用）

src/embodied_agent/calibration/
├── homography/
│   └── sweep.py            # HomographySweepService（多档扫点 + DLT + 畸变自标定，issue #590/#649）
├── plane/
│   └── service.py          # 平面标定会话（槽底/台面接触高度存档）
└── tool/
    └── session.py          # 杯尖偏心双触标定（issue #735）

src/embodied_agent/camera/
├── model.py                # GlobalCameraModel：多档扫点标定 + 畸变自标定 + 任意平面/位姿解算
└── store.py                # CameraModelStore：单文件持久化 + 内容指纹 + 「写入即通知」热更新

src/embodied_agent/gui/
└── api/media.py            # /api/images/*、/api/camera/snapshot 等（create_media_router）

src/embodied_agent/cli.py   # debug vm 命令

tools/vm_smoke_server/
└── main.py                 # VM 冒烟服务端
```

## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 主控 / 任务对象 | `vision.find_block(color, pose, waypoint=...)` | 抓取前定位源区方块（旧 VM/估高路径） |
| Agent 主控 / 任务对象 | `vision.find_tray(color, pose, waypoint=...)` | 放置前定位目标托盘 |
| 单步装配（等高，工包 C） | `vision.find_block_on_surface(...)` / `vision.measure_block_on_surface(...)` / `vision.detect_blocks_on_surface(...)` | 已知支撑面定位 / 复检 / 板观测多色单拍 |
| 单步装配 | `vision.find_*_detailed(..., hint_xy=..., exclude_near=...)` | 与正式选择同源的候选、坐标和消歧证据 |
| 补偿会话 | `vision.find_tray_detailed(..., exclude_near=...)` | 本会话已放置落点的额外排除 |
| Agent 主控 / 任务对象 | `vision.capture_task_card()` | 任务卡拍照 |
| Agent 主控 / 任务对象 | `vision.confirm_placed(color, pose, block_color=..., expected_xy=...)` | 异色放置后复测；OpenCV 走落槽测量，VM 走后端旧口径 |
| 生产复检 / 补偿会话 | `vision.measure_placement(block_color, pose, waypoint=..., expected_xy=...)` | 落槽块顶已知平面测量（双帧复核 + 最近点 + 20mm 槽位容差） |
| 恢复协调（工包 F） | `vision.inspect_source_origin(...)` / `vision.inspect_carried_block(...)` | 持块异常原位归还的视觉判定（四态原位 / 携带双帧基线） |
| Agent 主控 | `workspace.record_placement(...)` / `workspace.is_tray_occupied(...)` / `workspace.placement_of(...)` / `workspace.record_mapping(...)` | 放置记录与占用检查 / 建档写入 |
| 预检 | `vision.probe()` | 真实探活 |
| Robot 模块 | 提供 `RobotPose`（`GETPOSE`） | 检测时记录 `capture_pose` |
| Config | 提供检测/采图后端、VM 连接参数、MVS SDK/选机参数与 `image_dir` | 组合根装配及热更新 |
| GUI | `GET /api/images/{filename}` | 图片展示 |
