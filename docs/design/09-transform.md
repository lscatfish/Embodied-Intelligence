# 坐标解算模块详细设计

> ⚠️ **实现演进说明（2026-07-24）**：本文档描述的是同步架构时期的设计。当前实现为
> **asyncio 原生 + 服务对象/任务对象** 架构——职责划分仍有效，具体类签名以代码
> （`src/embodied_agent/`）与 `docs/superpowers/specs/2026-07-24-async-refactor-fix-plan.md` 为准。

> ⚠️ **实现演进说明（2026-07-25）**：补偿升级为**固定偏移四分量**（dx/dy/dz/dr，
> `COMPENSATION_DX/DY/DZ/DR`），dz 叠加到工作高度、dr 叠加到目标 Rz。
> 偏移由校核流程自动产出（`calibration/offset.py` CalibrationService：识别→理论位→
> 人工示教微调→样本差值→多样本平均），生效值持久化在 `data/calibration/offset.json`
> （存在时优先于 .env 手动值），`CoordinateTransform.set_offset` 支持热更新。


## 概述

坐标解算是一个独立模块，横跨视觉和机械臂，负责把 VM 返回的相机坐标转换为吸盘在机器人基坐标系下的目标位置。

**核心公式（向量叠加，不是复杂矩阵）：**

```
吸盘目标位置 = 拍照时机器人位姿 + VM偏移 + 相机→吸盘偏移 + 补偿偏移
吸盘目标姿态 = 拍照位姿的 Rx/Ry + VM 返回的 Rz
Z 轴 = 固定工作高度
```

## 各分量说明

| 分量 | 来源 | 单位 | 说明 |
|------|------|------|------|
| 拍照时机器人位姿 | Lua GETPOSE | 米 | 拍照那一刻相机在基坐标的位置 |
| VM 偏移 (x, y) | VM 返回 | 毫米→米 | 物体相对相机光轴的偏移 |
| 相机→吸盘偏移 | 固定机械参数 | 米 | 相机和吸盘在末端法兰上的物理距离 |
| 补偿偏移 (dx, dy) | 手动调参 | 米 | 消除系统误差 |
| Rz | VM 返回 | 弧度 | 方块旋转角度，吸盘需要匹配 |
| work_z | 配置 | 米 | 固定工作平面高度 |

## 计算逻辑

```python
class CoordinateTransform:
    """坐标解算：VM 相机坐标 → 吸盘机器人基坐标。"""

    def __init__(self, config: TransformConfig):
        self.config = config

    def compute_pick_target(self, vm_x_mm: float, vm_y_mm: float,
                            vm_rz: float, robot_pose: RobotPose) -> RobotPose:
        """计算吸取目标位姿。"""
        target_x = (robot_pose.x
                    + vm_x_mm / 1000.0
                    + self.config.camera_to_suction_dx
                    + self.config.compensation_dx)

        target_y = (robot_pose.y
                    + vm_y_mm / 1000.0
                    + self.config.camera_to_suction_dy
                    + self.config.compensation_dy)

        target_z = self.config.work_z

        # 姿态：保持拍照位的 Rx/Ry，用 VM 返回的 Rz 匹配方块角度
        target_qw, target_qx, target_qy, target_qz = rpy_to_quaternion(
            robot_pose.rx, robot_pose.ry, vm_rz
        )

        return RobotPose(target_x, target_y, target_z,
                         target_qw, target_qx, target_qy, target_qz)

    def compute_place_target(self, vm_x_mm: float, vm_y_mm: float,
                             robot_pose: RobotPose) -> RobotPose:
        """计算放置目标位姿。放置时 Rz 保持固定（托盘方向固定）。"""
        target_x = (robot_pose.x
                    + vm_x_mm / 1000.0
                    + self.config.camera_to_suction_dx
                    + self.config.compensation_dx)

        target_y = (robot_pose.y
                    + vm_y_mm / 1000.0
                    + self.config.camera_to_suction_dy
                    + self.config.compensation_dy)

        target_z = self.config.work_z

        # 放置时保持拍照位姿态（托盘方向固定，不需要旋转匹配）
        return RobotPose(target_x, target_y, target_z,
                         robot_pose.qw, robot_pose.qx,
                         robot_pose.qy, robot_pose.qz)
```

## 多点拍照减少误差

可以在多个位置拍照同一个目标，取平均值减少单次检测误差：

```python
def average_detections(detections: list[VisionObject]) -> tuple[float, float, float]:
    """多次检测结果取平均。"""
    n = len(detections)
    avg_x = sum(d.x for d in detections) / n
    avg_y = sum(d.y for d in detections) / n
    avg_rz = sum(d.angle for d in detections) / n
    return (avg_x, avg_y, avg_rz)
```

采样策略通过配置切换：
- `CAPTURE_POSITIONS=3`：标准设计（正上方 + 左斜 + 右斜），取平均
- `CAPTURE_POSITIONS=1`：调试基线（仅正上方），依靠每次抓取前实时检测补偿

## 配置项

```python
class TransformConfig:
    """坐标解算配置。"""

    # 相机→吸盘物理偏移（米，从机械图纸或实测获得）
    camera_to_suction_dx: float = 0.0
    camera_to_suction_dy: float = 0.0

    # 补偿偏移（米，现场调试后手动填入）
    compensation_dx: float = 0.0
    compensation_dy: float = 0.0

    # 固定工作高度（米）
    work_z: float = 0.10

    # 采样点数
    capture_positions: int = 3
```

```env
# .env 配置
TRANSFORM_CAMERA_SUCTION_DX=0.0
TRANSFORM_CAMERA_SUCTION_DY=0.0
TRANSFORM_COMPENSATION_DX=0.0
TRANSFORM_COMPENSATION_DY=0.0
TRANSFORM_WORK_Z=0.10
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
└── nine_point.py         # 九点标定脚本（TODO: 用户后续实现）
```

## 完整坐标链路

```
VM 检测 → (x_mm, y_mm, rz) 相对相机偏移
                │
                ▼
GETPOSE → (robot_x, robot_y, robot_z, qw, qx, qy, qz) 拍照时位姿
                │
                ▼
CoordinateTransform.compute_pick_target()
    = robot_pos + vm_offset/1000 + camera_suction_offset + compensation
    = 姿态: Rx/Ry 保持, Rz 匹配方块
                │
                ▼
RobotPose → 发给 RobotClient.move_joint()
```

## 文件结构

```
src/embodied_agent/transform/
├── __init__.py
├── coordinate.py         # CoordinateTransform 类
└── config.py             # TransformConfig

src/embodied_agent/calibration/
├── __init__.py
└── nine_point.py         # 九点标定（预留）
```

## 与其他模块的接口

| 调用方 | 调用什么 | 场景 |
|--------|----------|------|
| Agent 主控 | `transform.compute_pick_target(vm_x, vm_y, vm_rz, pose)` | 计算吸取位置 |
| Agent 主控 | `transform.compute_place_target(vm_x, vm_y, pose)` | 计算放置位置 |
| 视觉模块 | 提供 vm_x, vm_y, rz | VM 检测结果 |
| 机械臂模块 | 提供 robot_pose (GETPOSE) | 拍照时位姿 |
| Config | 提供偏移量、工作高度 | 初始化 |
