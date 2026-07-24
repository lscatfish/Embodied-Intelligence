# 视觉模块详细设计

> ⚠️ **实现演进说明（2026-07-24）**：本文档描述的是同步架构时期的设计。当前实现为
> **asyncio 原生 + 服务对象/任务对象** 架构——职责划分仍有效，具体类签名以代码
> （`src/embodied_agent/`）与 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md` 为准。


## 概述

视觉模块负责与 VisionMaster (VM) 通信，获取检测结果。

**核心原则：VM 是纯检测工具，Agent 是决策者。**

- VM 返回它看到的**所有**该颜色物体（可能多个），每个带坐标
- Agent 根据任务状态（谁已放、放在哪）判断哪个是托盘、哪个是方块
- VM 拍照后图片保存在 PC 本地文件夹（`YYYYMMDDHHmmss.jpeg`）

## 坐标系说明

```
相机坐标系（VM 输出）          机器人基坐标系（运动目标）
    X (mm) ──→                    X (m) ──→
    Y (mm) ──→      转化矩阵       Y (m) ──→
    Z = 固定高度   ──────────→    Z (m) ──→
```

- VM 输出：`(x_mm, y_mm)` 相对于相机自身原点（光轴中心）
- 转化：相机坐标 → 机器人基坐标（需要标定参数 + 当前机械臂位姿）
- Z 轴：固定高度值，不参与平面转化

## "同色冲突"问题

### 问题描述

红方块放到黄色托盘上后，检测目标区发 `T_RED`：
- VM 看到**两个红色物体**：
  1. 红色托盘色块（它自己的位置）
  2. 放在黄色托盘上的红方块（也是红色的）
- VM **全部返回**，不做判断

反过来，源区检测 `B_RED` 时如果视野有重叠，也可能看到目标区的红方块。

### 处理方案：Agent 端决策

VmClient 只负责返回所有检测结果，**不做筛选**。Agent 维护状态表来消歧：

```python
# Agent 维护的状态
placed_blocks = {
    "red": "yellow",   # 红方块已放在黄托盘上
    "green": "red",    # 绿方块已放在红托盘上
}

# 检测目标区 T_RED 返回 2 个结果
results = vm_client.detect("T_RED")
# results = [
#   DetectedObject(x=10.2, y=30.5, ...),  # 真正的红色托盘
#   DetectedObject(x=-45.0, y=12.3, ...),  # 红方块（在黄托盘位置附近）
# ]

# Agent 决策：排除已知放置位置附近的物体
# 黄托盘位置已知 → 第二个结果在黄托盘附近 → 那是红方块，不是红托盘
```

### 消歧规则（Agent 逻辑，不在 VmClient 中）

1. 维护 `placed_blocks: dict[str, str]`（方块色 → 托盘色）
2. 维护各托盘的已知坐标
3. 检测结果中，坐标在已放置托盘附近的 → 判定为方块，排除
4. 剩余的结果 → 判定为真正的托盘色块
5. 如果无法消歧 → 结合面积/形状辅助判断（方块 30mm 立体 vs 色块平面印刷）

## 类设计（面向对象）

### 设计原则

- **VmClient** = 纯 TCP 连接层，只管发/收，不管解析
- **VmResponseParser** = 解析层，把原始字符串 → 对象列表。**协议变了只改这里**
- **VisionObject** = 父类，提供坐标转换能力（继承）
- **BlockObject / TrayObject** = 子类，携带业务属性
- **Agent** = 决策者，消歧、状态管理

### VisionObject — 视觉物体父类

```python
class VisionObject:
    """视觉检测到的物体。父类提供坐标转换能力。"""

    def __init__(self, x: float, y: float, width: float = 0.0,
                 height: float = 0.0, angle: float = 0.0, area: float = 0.0):
        self.x = x          # 相机坐标 X (mm)
        self.y = y          # 相机坐标 Y (mm)
        self.width = width
        self.height = height
        self.angle = angle  # 旋转角度 (度)
        self.area = area

    def to_robot_coords(self, transformer: "CoordinateTransformer",
                        robot_pose: "RobotPose") -> tuple[float, float, float]:
        """将自身相机坐标转为机器人基坐标 (x_m, y_m, z_m)。"""
        return transformer.camera_to_robot(self.x, self.y, robot_pose)

    def distance_to(self, other: "VisionObject") -> float:
        """计算与另一个物体的距离 (mm)。用于消歧。"""
        return ((self.x - other.x) ** 2 + (self.y - other.y) ** 2) ** 0.5


class BlockObject(VisionObject):
    """源区方块。"""

    def __init__(self, color: str, **kwargs):
        super().__init__(**kwargs)
        self.color = color  # "red" | "orange" | ...


class TrayObject(VisionObject):
    """目标托盘色块。"""

    def __init__(self, color: str, **kwargs):
        super().__init__(**kwargs)
        self.color = color
```

### VmResponseParser — 解析层（协议变了只改这里）

```python
class VmResponseParser:
    """把 VM 原始响应字符串解析为 VisionObject 列表。
    
    当前格式：每行一个物体，CRLF 分隔。
    行格式：BRANCH;<CMD>;<X>;<Y>;<W>;<H>;<ANGLE>;
    
    协议变化时只需修改此类，VmClient 和业务层不动。
    """

    def parse(self, raw: str, command: str) -> list[VisionObject]:
        """解析完整响应（可能多行），返回物体列表。
        
        raw: VM 返回的原始字符串（含多个 \r\n 分隔的行）
        command: 发送的命令（用于判断返回 Block 还是 Tray）
        """
        objects = []
        for line in raw.split("\r\n"):
            line = line.strip()
            if not line:
                continue
            obj = self._parse_line(line, command)
            if obj is not None:
                objects.append(obj)
        return objects

    def _parse_line(self, line: str, command: str) -> VisionObject | None:
        """解析单行。当前格式：BRANCH;CMD;X;Y;[W;H;ANGLE;]"""
        fields = [f for f in line.split(";") if f != ""]
        if len(fields) < 4:
            return None
        # fields[0]=状态, fields[1]=命令, fields[2]=X, fields[3]=Y, ...
        x, y = float(fields[2]), float(fields[3])
        w = float(fields[4]) if len(fields) > 4 else 0.0
        h = float(fields[5]) if len(fields) > 5 else 0.0
        angle = float(fields[6]) if len(fields) > 6 else 0.0

        color = self._extract_color(command)
        if command.startswith("B_"):
            return BlockObject(color=color, x=x, y=y, width=w, height=h, angle=angle)
        elif command.startswith("T_"):
            return TrayObject(color=color, x=x, y=y, width=w, height=h, angle=angle)
        return VisionObject(x=x, y=y, width=w, height=h, angle=angle)

    @staticmethod
    def _extract_color(command: str) -> str:
        """从命令中提取颜色：B_RED → red"""
        return command.split("_", 1)[1].lower() if "_" in command else ""
```

### VmClient — 纯 TCP 连接层

```python
class VmClient:
    """VisionMaster TCP 客户端。
    
    职责：连接管理 + 发命令 + 收原始字符串。
    不做：解析（交给 VmResponseParser）、决策（交给 Agent）。
    """

    def __init__(self, host: str, port: int, timeout: float = 5.0,
                 parser: VmResponseParser | None = None):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._parser = parser or VmResponseParser()
        self._sock: socket.socket | None = None

    # ─── 连接管理 ───

    def connect(self) -> bool:
        """建立 TCP 连接。"""

    def disconnect(self):
        """断开连接。"""

    @property
    def is_connected(self) -> bool:
        """当前是否已连接。"""

    # ─── 底层收发 ───

    def send_raw(self, command: str) -> str:
        """发送命令，等待原始响应字符串（可能多行）。
        
        自动追加 \r\n，等待直到收到完整响应。
        超时/断连时抛异常。
        """

    # ─── 业务方法（调用 send_raw + parser） ───

    def detect(self, command: str) -> list[VisionObject]:
        """发送检测命令，返回解析后的物体列表。"""
        raw = self.send_raw(command)
        return self._parser.parse(raw, command)

    def detect_block(self, color: str) -> list[BlockObject]:
        """检测源区指定颜色。发送 B_{COLOR}。"""
        return self.detect(f"B_{color.upper()}")

    def detect_tray(self, color: str) -> list[TrayObject]:
        """检测目标区指定颜色。发送 T_{COLOR}。"""
        return self.detect(f"T_{color.upper()}")

    def capture_task_card(self) -> str:
        """触发任务卡拍照，返回图片路径。"""
```

### CoordinateTransformer — 坐标转化（预留接口）

```python
class CoordinateTransformer:
    """相机坐标 → 机器人基坐标。
    
    需要：标定参数（九点标定输出）+ 当前机械臂位姿。
    """

    def __init__(self, calibration_data: dict):
        """加载标定参数。"""

    def camera_to_robot(self, x_mm: float, y_mm: float, robot_pose: RobotPose) -> tuple[float, float, float]:
        """将相机坐标转为机器人基坐标 (x_m, y_m, z_m)。"""

    def update_calibration(self, calibration_data: dict):
        """更新标定参数（现场重新标定后调用）。"""
```

### NinePointCalibration — 九点标定（预留，后续实现）

```python
class NinePointCalibration:
    """九点标定程序。
    
    控制机械臂在 9 个位置拍照，
    对比 VM 返回坐标和机械臂实际坐标，
    计算转化矩阵。
    
    TODO: 后续实现
    """

    def run_calibration(self, robot, vm_client) -> dict:
        """执行九点标定流程，返回标定参数。"""
        raise NotImplementedError("九点标定待实现")

    def save(self, path: str):
        """保存标定结果到文件。"""

    def load(self, path: str) -> dict:
        """加载已有标定结果。"""
```

## TCP 协议细节

### 帧格式

| 方向 | 格式 | 示例 |
|------|------|------|
| PC→VM | `COMMAND\r\n` | `B_RED\r\n` |
| VM→PC | 多行，每行一个物体 | 见下方 |

### VM 响应格式（多物体）

一次命令可能返回多个物体，格式待与 VM 方案配置确认。预期格式：

```
BRANCH;B_RED;<N>;<X1>;<Y1>;<W1>;<H1>;<A1>;<X2>;<Y2>;<W2>;<H2>;<A2>;\r\n
```

或逐行返回：
```
OBJ;B_RED;<X1>;<Y1>;<W1>;<H1>;<A1>\r\n
OBJ;B_RED;<X2>;<Y2>;<W2>;<H2>;<A2>\r\n
END;B_RED\r\n
```

> **注意**：具体格式取决于 VM 通信管理模块的配置。VmClient 的解析逻辑需要适配实际格式。
> 现有的 `vm_tcp_tester.py` 是单物体格式 `BRANCH;<CMD>;<X>;<Y>;\r\n`，后续需扩展。

### 命令表

| 命令 | 含义 | 区域 |
|------|------|------|
| `B_RED` ~ `B_PURPLE` | 检测该颜色所有物体 | 源区（待装配区） |
| `T_RED` ~ `T_PURPLE` | 检测该颜色所有物体 | 目标区（装配区） |
| `CAPTURE` | 触发拍照（任务卡） | 任务卡区域 |

### 连接约束

- 单次请求-响应，**不可并发**（发一条等一条回）
- 最大响应 4096 字节
- 超时默认 5 秒（VM 执行检测需要时间）
- 断线后需重新 connect

### 图片保存

- VM 拍照后自动保存到 PC 本地文件夹
- 文件名：`YYYYMMDDHHmmss.jpeg`
- 路径可配置（默认 `./data/images/`）
- Agent 通过时间戳排序读取最新图片

## 两个区域的识别方法

### 区域1：源区（待装配区）— 方块检测

- 命令：`B_{COLOR}`
- VM 返回：该颜色**所有**被检测到的物体（可能包含误检的已放置方块）
- Agent 决策：根据状态表排除不属于源区的物体
- **每次抓取前必须重新检测**（裁判可能二次调整位置）

### 区域2：目标区（装配区）— 托盘检测

- 命令：`T_{COLOR}`
- VM 返回：该颜色**所有**被检测到的物体（可能包含已放置的同色方块）
- Agent 决策：排除已知放置位置附近的物体，剩余为真正的托盘色块

### 区域分离原则

- 机械臂在源区上方拍照 → 发 B_ 命令
- 机械臂在目标区上方拍照 → 发 T_ 命令
- 两个区域的 VM 分支方案独立配置
- 但即使区域分离，同色问题仍可能存在（视野边缘、反射等）

## 坐标获取完整流程

```
1. 机械臂移动到源区上方（预设观察位）
2. GETPOSE → 记录当前位姿 robot_pose
3. vm_client.detect_block("red") → [DetectedObject(x=40.2, y=-15.3), ...]
4. Agent 消歧：确认哪个是源区的红方块
5. transformer.camera_to_robot(40.2, -15.3, robot_pose) → (0.312, -0.185, 0.05)
6. 机械臂移动到 (0.312, -0.185) 上方 → 吸取
```

## 异常处理

| 异常 | 检测方式 | 处理 |
|------|----------|------|
| VM 连接失败 | connect() 超时 | GUI 告警，检查 VM 是否启动 |
| 命令超时无响应 | 5s 内无返回 | 重试 3 次，仍失败报错 |
| 某颜色返回空列表 | len(objects)==0 | 播报"{color}未检测到，跳过" |
| 同色多物体无法消歧 | Agent 逻辑判断失败 | 取面积最大的 / 播报异常 |
| 响应格式异常 | 解析失败 | 重试 1 次，仍失败跳过 |
| TCP 连接中途断开 | recv 异常 | 自动重连 1 次，失败报错 |
| 任务卡拍照失败 | 图片文件不存在 | 重试 3 次，仍失败播报错误 |
| 图片文件夹为空 | 无 jpeg 文件 | 检查 VM 保存路径配置 |

## 文件结构

```
src/embodied_agent/vision/
├── __init__.py
├── vm_client.py              # VmClient 类（TCP 抽象层，只收发不决策）
├── models.py                 # DetectedObject, DetectResult 数据类
├── transformer.py            # CoordinateTransformer（坐标转化）
└── calibration/
    ├── __init__.py
    └── nine_point.py         # NinePointCalibration（预留，后续实现）
```

## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 主控 | `vm_client.detect_block(color)` | 抓取前定位方块 |
| Agent 主控 | `vm_client.detect_tray(color)` | 放置前定位托盘 |
| Agent 主控 | `vm_client.capture_task_card()` | 任务卡拍照 |
| Agent 主控 | 消歧逻辑（Agent 内部） | 同色冲突判断 |
| Agent 主控 | `transformer.camera_to_robot(...)` | 坐标转换 |
| Robot 模块 | 提供 `robot_pose`（GETPOSE） | 拍照时记录位姿 |
| Config | 提供 host/port/timeout/image_dir | 初始化 |

## Mock 方案（开发用）

```python
class MockVmClient(VmClient):
    """模拟 VM 响应，返回预设坐标。"""
    
    def detect(self, command: str) -> list[DetectedObject]:
        # 模拟：B_RED 返回 1 个，T_RED 返回 2 个（模拟同色冲突）
        if command == "T_RED":
            return [
                DetectedObject(x=10.0, y=30.0, area=900),   # 真托盘
                DetectedObject(x=-45.0, y=12.0, area=900),  # 已放置的红方块
            ]
        return [DetectedObject(x=30.0, y=-20.0, area=900)]
```

开发阶段用 MockVmClient 跑通 Agent 全流程（含同色消歧逻辑），无需真实 VM。
