# 坐标解算模块详细设计

> ⚠️ **实现演进说明（2026-08-02）**：旧四分量固定偏移（`COMPENSATION_DX/DY/DZ/DR`）、
> `CalibrationService`、`calibration/offset.py` 和 `data/calibration/offset.json` 已退役。
> 当前实现将“视觉坐标解算”和“放置六自由度刚体校正”分离：前者由 OpenCV Homography 或
> VM `CoordinateTransform` 产生基坐标目标，后者仅在 `RobotService` 的正式放置出口应用。

## 概述

系统有两条视觉坐标入口，最终都输出统一的 `VisionObject`：位置为机器人基坐标系米，角度为世界系逆时针正的度数。

- **OpenCV 后端**：像素经过当前用途的 Homography schema v2 标定层，直接得到机器人基坐标系 XY；Z 来自层的 `anchor_z`。
- **VM 后端**：VM 输出相机系毫米偏移，`CoordinateTransform.camera_to_robot()` 完成相对量到机器人基坐标绝对量的换算；Z 使用 `work_z`。
- **放置校正**：`RobotService.compute_place_target()` 在未经校正的法兰位姿上右乘法兰局部六自由度校正 `ΔT_mean`。抓取不使用放置校正。

坐标与角度的完整符号约定见 [`coordinate-system.md`](coordinate-system.md)。

## OpenCV 坐标链路

```text
图像像素 (u, v, corners)
  → HomographyCatalog 当前作用域默认层
  → HomographyModel.transform / transform_angle
  → 世界坐标 (x_mm, y_mm, angle_ccw_deg)
  → 法兰观察位 XY 平移补偿
  → VisionObject(x_m, y_m, anchor_z, angle, capture_pose)
```

标定层必须是 `calibration_data/homography/` 中由 `HomographyCatalog.publish()` 生成的 schema v2 文件，内容包括：

- 完整 `calibration_pose`（x/y/z + qw/qx/qy/qz）；
- `anchor_z`、矩阵、点数与重投影误差；
- `revision_id`、`content_sha256` 与 `fingerprint`。

运行时规则：

1. 当前拍照法兰位姿相对 `calibration_pose` 的 XY 平移通过
   `x += (capture_pose.x - calibration_pose.x)`、`y += (capture_pose.y - calibration_pose.y)` 补偿。
2. Z 偏差绝对值超过 5 mm，或两姿态整体旋转差超过 1°，抛 `ObservationPoseMismatchError`，不继续解算。
3. 目标区 XY 使用 `tray_floor` 默认层；放置工作 Z 使用 `tray_block_top` 默认层的 `anchor_z`。
4. 默认层缺失、格式无效、用途不匹配时明确失败；不跨用途、不跨层、不使用旧 Homography 回退。
5. 重投影误差大于 3 px 的告警层发布后不会自动成为默认层；同名重标为告警层时会清除原默认指针。只有二次确认并 `force=True` 才能强制设为默认。

固定倾斜相机无需机械调成绝对竖直：只要相机、吸盘与法兰保持刚性固联，并分别标定工作高度平面，透视关系由 Homography 吸收。

## VM 坐标链路

`CoordinateTransform` 当前只服务 VM 适配器，其实现是固定的平移与单位换算：

```python
class CoordinateTransform:
    def __init__(self, config: AppConfig):
        self._config = config

    def camera_to_robot(
        self,
        x_mm: float,
        y_mm: float,
        robot_pose: RobotPose,
    ) -> tuple[float, float, float]:
        rx = robot_pose.x + x_mm / 1000.0 + self._config.camera_to_suction_dx
        ry = robot_pose.y + y_mm / 1000.0 + self._config.camera_to_suction_dy
        return (rx, ry, self._config.work_z)
```

| 分量 | 来源 | 单位 | 说明 |
|------|------|------|------|
| `robot_pose.x/y` | 拍照时 `GETPOSE` | m | 当前法兰基坐标 |
| `x_mm/y_mm` | VM 协议结果 | mm | 相机系偏移，转换为米后相加 |
| `camera_to_suction_dx/dy` | `AppConfig` | m | 相机光心到吸盘中心的固定机械平移 |
| `work_z` | `AppConfig` | m | VM 后端固定工作高度 |

VM 原始图像角为顺时针正；`VmProtocolV2` 在解析时取反，适配器输出的 `VisionObject.angle` 已统一为世界系逆时针正。

## 统一视觉对象

```python
@dataclass
class VisionObject:
    x: float
    y: float
    z: float = 0.0
    angle: float = 0.0
    capture_pose: RobotPose | None = None

@dataclass
class BlockObject(VisionObject):
    color: str = ""

    def to_pick_target(self) -> PickTarget: ...

@dataclass
class TrayObject(VisionObject):
    color: str = ""

    def to_place_target(self) -> PickTarget: ...
```

`capture_pose` 是抓取/放置姿态合成的基准。`VisionObject` 已经持有绝对基坐标，业务层不再调用 `to_base()` 或由 Agent 直接调用 transform。

同色候选消歧也直接比较 `VisionObject.x/y` 与 `WorldState.placed_positions`，无需再次进行相机坐标换算。

## 抓取与放置位姿合成

### 抓取

```text
T_pick.position = (block.x, block.y, block.z)
T_pick.Rx/Ry    = block.capture_pose.Rx/Ry
T_pick.Rz       = radians(block.angle)
```

抓取只使用来源区 N 点结果和方块角度，不应用放置校正。

### 未校正放置

```text
T_raw.position = (tray.x, tray.y, tray.z)
T_raw.RPY      = tray.capture_pose.RPY
```

`tray.x/y` 来自托盘底板层，`tray.z` 来自槽内物块顶层；保持目标区拍照位的完整法兰姿态，不额外下压。

### 正式放置六自由度校正

```text
T_final = T_raw * ΔT_mean
```

- `ΔT` 定义在法兰局部坐标系；三轴平移先由 `T_raw` 的旋转变换到基坐标，再与位置相加。
- 姿态用四元数相乘，避免直接叠加欧拉角。
- 多样本平移取算术平均，旋转取 Markley 四元数等权平均。
- 样本绑定来源区、托盘底板和槽内物块顶层三个 Homography 指纹；仅当前指纹完全一致且已启用的样本参与平均。
- 正式放置热路径通过 `PlacementCorrectionService.current_correction()` 读取内存快照，不做磁盘或目录 I/O。样本启停、删除或标定变化时由显式刷新重建快照。
- 当前基础标定下没有有效样本时使用单位校正，并只记录一次 warning；这不代表 Homography 可以回退。

## 配置项与运行时数据

坐标解算配置只保留：

```env
CAMERA_TO_SUCTION_DX=0.0
CAMERA_TO_SUCTION_DY=0.0
WORK_Z=0.10
CAPTURE_POSITIONS=3
```

放置校正不是 `.env` 固定偏移，存储在：

```text
calibration_data/
├── colors/
├── homography/
└── placement_correction/
    ├── samples/
    ├── evidence/
    ├── settings.json
    └── session.json        # 仅未安全结束会话存在
```

旧 `data/calibration/homography`、`samples.json` 和 `offset.json` 不迁移；启动升级会清理它们。颜色档案经完整校验后可迁移到 `calibration_data/colors/`。

## 文件结构与接口

| 文件 | 当前职责 |
|------|----------|
| `transform/coordinate.py` | VM 相机系毫米偏移 → 机器人基坐标米 |
| `vision/opencv/backend.py` | OpenCV Homography 解算、观察位姿校验与 XY 平移补偿 |
| `vision/models.py` | 统一绝对坐标 `VisionObject` 与 `PickTarget` 转换 |
| `calibration/homography_catalog.py` | schema v2 层、作用域、默认层、指纹和热更新 |
| `calibration/placement.py` | 六自由度刚体校正数学、样本与持久化 |
| `calibration/placement_session.py` | 人工微调会话、有效样本平均与正式放置内存快照 |
| `robot/service.py` | 抓取、原始放置与正式校正放置位姿合成 |

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| `VmDetectAdapter` | `transform.camera_to_robot(...)` | VM 检测结果转绝对坐标 |
| `OpenCVDetectBackend` | `HomographyCatalog` 快照 | OpenCV 像素转绝对坐标 |
| `BlockObject` / `TrayObject` | `to_pick_target()` / `to_place_target()` | 输出业务目标 |
| `RobotService` | `compute_pick_target()` / `compute_raw_place_target()` / `compute_place_target()` | 合成最终法兰位姿 |
| `PlacementCorrectionService` | `current_correction()` | 正式放置内存快照提供者 |
