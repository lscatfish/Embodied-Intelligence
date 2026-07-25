# 坐标解算模块详细设计

> ⚠️ **实现演进说明（2026-07-24）**：本文档描述的是同步架构时期的设计。当前实现为
> **asyncio 原生 + 服务对象/任务对象** 架构——职责划分仍有效，具体类签名以代码
> （`src/embodied_agent/`）与 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md` 为准。

> ⚠️ **实现演进说明（2026-07-25）**：补偿升级为**固定偏移四分量**（dx/dy/dz/dr，
> `COMPENSATION_DX/DY/DZ/DR`），dz 叠加到工作高度、dr 叠加到目标 Rz。
> 偏移由校核流程自动产出（`calibration/offset.py` CalibrationService：识别→理论位→
> 人工示教微调→样本差值→多样本平均），生效值持久化在 `data/calibration/offset.json`
> （存在时优先于 .env 手动值），`CoordinateTransform.set_offset` 支持热更新。

> ⚠️ **实现演进说明（2026-07-26）**：补偿参数 `compensation_*` 在 Web 配置保存后的热更新
> 有**显式修改语义**——`AgentContext.apply_config` 仅在 `changed_keys` 包含
> `compensation_dx/dy/dz/dr` 时才调用 `transform.set_offset`；校核流程或 `offset.json`
> 产生的运行时偏移不会因配置批量刷新而被意外覆盖。


## 概述

坐标解算是一个独立模块，横跨视觉和机械臂，负责把 VM 返回的相机坐标转换为吸盘在机器人基坐标系下的目标位置。

**核心公式（向量叠加，不是复杂矩阵）：**

```
吸盘目标位置 = 拍照时机器人位姿 + VM偏移 + 相机→吸盘偏移 + 补偿偏移
吸盘目标姿态 = 拍照位姿的 Rx/Ry + (VM 返回的 Rz + 角度补偿)
Z 轴 = 固定工作高度 + 固定 Z 补偿
```

## 各分量说明

| 分量 | 来源 | 单位 | 说明 |
|------|------|------|------|
| 拍照时机器人位姿 | Lua GETPOSE | 米 | 拍照那一刻相机在基坐标的位置 |
| VM 偏移 (x, y) | VM 返回 | 毫米→米 | 物体相对相机光轴的偏移 |
| 相机→吸盘偏移 | 固定机械参数 | 米 | 相机和吸盘在末端法兰上的物理距离 |
| 补偿偏移 (dx, dy, dz) | 校核/手动调参 | 米 | 消除系统误差；dz 叠加到工作高度 |
| 角度补偿 dr | 校核/手动调参 | 度 | 叠加到目标 Rz（吸盘旋转对正） |
| Rz | VM 返回 | 度→弧度 | 方块旋转角度，吸盘需要匹配 |
| work_z | 配置 | 米 | 固定工作平面高度 |

## 计算逻辑

```python
class CoordinateTransform:
    """坐标解算：VM 相机坐标 → 吸盘机器人基坐标。"""

    def __init__(self, config: AppConfig):
        self._config = config
        self._offset = {
            "dx": config.compensation_dx,
            "dy": config.compensation_dy,
            "dz": config.compensation_dz,
            "dr": config.compensation_dr,
        }

    def set_offset(self, dx: float, dy: float, dz: float = 0.0, dr: float = 0.0) -> None:
        """更新固定偏移补偿（dx/dy/dz 米，dr 度），立即生效。"""
        self._offset = {"dx": dx, "dy": dy, "dz": dz, "dr": dr}

    def camera_to_robot(self, x_mm: float, y_mm: float,
                        robot_pose: RobotPose) -> tuple[float, float, float]:
        """将相机坐标转为机器人基坐标 (x_m, y_m, z_m)。"""
        rx = (robot_pose.x
              + x_mm / 1000.0
              + self._config.camera_to_suction_dx
              + self._offset["dx"])
        ry = (robot_pose.y
              + y_mm / 1000.0
              + self._config.camera_to_suction_dy
              + self._offset["dy"])
        rz = self._config.work_z + self._offset["dz"]
        return (rx, ry, rz)

    def compute_pick_target(self, vm_obj: VisionObject,
                            robot_pose: RobotPose) -> RobotPose:
        """计算吸取目标位姿。Rz 匹配方块角度 + 固定角度补偿。"""
        target_x, target_y, target_z = self.camera_to_robot(
            vm_obj.x, vm_obj.y, robot_pose
        )

        vm_rz_rad = math.radians(vm_obj.angle + self._offset["dr"])
        qw, qx, qy, qz = rpy_to_quaternion(
            robot_pose.rx, robot_pose.ry, vm_rz_rad
        )

        return RobotPose(x=target_x, y=target_y, z=target_z,
                         qw=qw, qx=qx, qy=qy, qz=qz)

    def compute_place_target(self, vm_obj: VisionObject,
                             robot_pose: RobotPose) -> RobotPose:
        """计算放置目标位姿。保持拍照位姿态 + 固定角度补偿。"""
        target_x, target_y, target_z = self.camera_to_robot(
            vm_obj.x, vm_obj.y, robot_pose
        )

        rz_rad = robot_pose.rz + math.radians(self._offset["dr"])
        qw, qx, qy, qz = rpy_to_quaternion(
            robot_pose.rx, robot_pose.ry, rz_rad
        )

        return RobotPose(x=target_x, y=target_y, z=target_z,
                         qw=qw, qx=qx, qy=qy, qz=qz)
```

## 视觉对象与 capture_pose

VM 返回的裸检测结果被包装成带类型的视觉对象，每个对象都记录拍照位姿，用于后续基坐标解算和已放置位置排除：

```python
@dataclass
class VisionObject:
    x: float
    y: float
    angle: float = 0.0
    capture_pose: RobotPose | None = None

    def to_base(self, transformer) -> tuple[float, float, float]:
        """将自身相机坐标转为机器人基坐标 (x_m, y_m, z_m)。"""
        if self.capture_pose is None:
            raise ValueError("capture_pose 未记录，无法做基坐标解算")
        return transformer.camera_to_robot(self.x, self.y, self.capture_pose)

@dataclass
class BlockObject(VisionObject):
    color: str = ""

    def to_pick_pose(self, transformer) -> RobotPose:
        return transformer.compute_pick_target(self, self.capture_pose)

@dataclass
class TrayObject(VisionObject):
    color: str = ""

    def to_place_pose(self, transformer) -> RobotPose:
        return transformer.compute_place_target(self, self.capture_pose)
```

`capture_pose` 由 `VisionService` 在检测时传入（见 `vision/service.py` 的 `_wrap`），
是"相机坐标 → 基坐标"换算的必需输入。

## 基坐标系同色消歧

装配过程中，已放置的方块可能与目标托盘颜色相同，导致 VM 把方块误检为托盘。
系统把候选物体换算到**基坐标系**后，与 `WorldState.placed_positions` 比较，
排除已放置位置附近的误检：

```python
# VisionService 内部换算
bx, by, _ = self._transform.camera_to_robot(obj.x, obj.y, obj.capture_pose)
if not self._world.is_near_placed((bx, by)):
    # 保留为有效候选
```

`VisionService.base_position(obj)` 是公开入口，供 `WorldState.mark_placed`
记录已放置方块的基坐标（`tests/agent/test_agent_flow.py` 的 `TestDisambiguation`
验证了这一行为）。

## 多点拍照减少误差

可以在多个位置拍照同一个目标，取平均值减少单次检测误差：

```python
def average_detections(detections: list[VisionObject]) -> tuple[float, float, float]:
    """多次检测结果取平均。返回 (avg_x_mm, avg_y_mm, avg_angle_deg)。"""
    if not detections:
        return (0.0, 0.0, 0.0)
    n = len(detections)
    avg_x = sum(d.x for d in detections) / n
    avg_y = sum(d.y for d in detections) / n
    avg_angle = sum(d.angle for d in detections) / n
    return (avg_x, avg_y, avg_angle)
```

采样策略通过配置切换：
- `CAPTURE_POSITIONS=3`：标准设计（正上方 + 左斜 + 右斜），取平均
- `CAPTURE_POSITIONS=1`：调试基线（仅正上方），依靠每次抓取前实时检测补偿

## 配置项

坐标解算配置集中在统一的 `AppConfig`（`src/embodied_agent/config.py`），
不再单独维护 `transform/config.py`：

```python
class AppConfig(BaseSettings):
    # 相机→吸盘物理偏移（米，从机械图纸或实测获得）
    camera_to_suction_dx: float = 0.0
    camera_to_suction_dy: float = 0.0

    # 补偿偏移（米/度，现场调试或校核后填入）
    compensation_dx: float = 0.0
    compensation_dy: float = 0.0
    compensation_dz: float = 0.0
    compensation_dr: float = 0.0

    # 固定工作高度（米）
    work_z: float = 0.10

    # 采样点数
    capture_positions: int = 3
```

```env
# .env 配置
CAMERA_TO_SUCTION_DX=0.0
CAMERA_TO_SUCTION_DY=0.0
COMPENSATION_DX=0.0
COMPENSATION_DY=0.0
COMPENSATION_DZ=0.0
COMPENSATION_DR=0.0
WORK_Z=0.10
CAPTURE_POSITIONS=3
```

## 九点标定（预留，用户后续实现）

九点标定是一个**独立脚本**，不属于本模块：
- 控制机械臂在 9 个位置拍照
- 每个位置记录 GETPOSE + VM 返回坐标
- 计算映射矩阵，**保存在 VM 内部**
- 本模块不消费标定矩阵（VM 已经用矩阵把像素转成了 mm 偏移）
- 本模块只消费 VM 的最终输出 (x_mm, y_mm)

```
src/embodied_agent/calibration/
├── __init__.py
├── nine_point.py         # 九点标定脚本（预留）
└── offset.py             # 固定偏移校核与热更新
```

## 完整坐标链路

```
VM 检测 → (x_mm, y_mm, angle_deg) 相对相机偏移
                │
                ▼
GETPOSE → (robot_x, robot_y, robot_z, qw, qx, qy, qz) 拍照时位姿
                │
                ▼
VisionObject(capture_pose=...) / BlockObject / TrayObject
                │
                ▼
CoordinateTransform.compute_pick_target()
    = robot_pos + vm_offset/1000 + camera_suction_offset + compensation(dx/dy/dz)
    = 姿态: Rx/Ry 保持, Rz = VM角度 + dr 补偿
                │
                ▼
RobotPose → 发给 RobotClient.move_joint()
```

## 文件结构

```
src/embodied_agent/transform/
├── __init__.py
└── coordinate.py         # CoordinateTransform 类

src/embodied_agent/calibration/
├── __init__.py
├── nine_point.py         # 九点标定（预留）
└── offset.py             # 固定偏移校核（CalibrationService）
```

## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 主控 | `transform.compute_pick_target(vm_obj, pose)` | 计算吸取位置 |
| Agent 主控 | `transform.compute_place_target(vm_obj, pose)` | 计算放置位置 |
| 视觉模块 | `transform.camera_to_robot(x_mm, y_mm, pose)` | 任意相机坐标转基坐标 |
| 视觉模块 | 提供 `VisionObject`（含 `capture_pose`） | VM 检测结果 |
| 机械臂模块 | 提供 `robot_pose` (GETPOSE) | 拍照时位姿 |
| Config | 提供偏移量、工作高度 | 初始化 |
| 校核服务 | `transform.set_offset(dx, dy, dz, dr)` | 热更新固定偏移 |
