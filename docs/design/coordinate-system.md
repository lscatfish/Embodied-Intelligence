# 坐标系与角度约定

> **本文档是项目的唯一权威参考。** 所有涉及坐标、角度、旋转的代码必须遵循此约定。
> 修改本文档需经全员 review。

---

## 1. 机器人基坐标系（Base Frame）

AUBO-i5 基坐标系遵循**右手定则**，原点位于基座中心底面：

```
        Z（上 / 高度）
        ↑
        |
        |
        +———→ Y（左）
       /
      /
     ↓ X（前 / 远离基座）
```

| 轴 | 方向 | 单位 |
|----|------|------|
| X | 前方（远离基座） | 米 (m) |
| Y | 左方（面对 X 正方向时的左手侧） | 米 (m) |
| Z | 上方（高度） | 米 (m) |

### 姿态表示

- **原生格式**：四元数 `(qw, qx, qy, qz)`，单位四元数 `(1,0,0,0)` = 无旋转。
- **人类可读**：RPY（Roll / Pitch / Yaw），单位弧度，旋转顺序 **Z-Y-X**（先 Yaw，再 Pitch，再 Roll）。
- 正角度 = **逆时针**（右手定则：拇指指向轴正方向，四指弯曲方向为正）。

| 旋转 | 绕轴 | 正方向（从轴正方向看） |
|------|------|----------------------|
| Roll (Rx) | X 轴 | 逆时针 |
| Pitch (Ry) | Y 轴 | 逆时针 |
| Yaw (Rz) | Z 轴 | 从上方看逆时针（X→Y 方向） |

### 代码对应

- `RobotPose`（`robot/pose.py`）：x/y/z 米 + qw/qx/qy/qz 四元数。
- `rpy_to_quaternion(roll, pitch, yaw)`：输入弧度，Z-Y-X 顺序。
- `RobotPose.rx / .ry / .rz`：从四元数提取 RPY（弧度）。
- Lua 脚本 `rpy2quaternion({r, p, y})` / `quaternion2rpy({w, x, y, z})`：同为弧度。

---

## 2. 图像坐标系（Image Frame）

相机朝下安装，图像坐标系：

```
原点(0,0) —————→ u（右）
    |
    |
    ↓ v（下）
```

| 轴 | 方向 | 单位 |
|----|------|------|
| u | 图像水平向右 | 像素 (px) |
| v | 图像垂直向下 | 像素 (px) |

### 角度约定

- **0°**：水平方向（u 轴正方向）。
- **正角度 = 顺时针**（因为 v 轴朝下，与数学约定相反）。
- 这是 VisionMaster 和 OpenCV `minAreaRect` 的共同约定。

### VisionMaster 返回格式

```
BRANCH;COUNT;COLOR;(X;Y;ANGLE);(X;Y;ANGLE);...
```

- X, Y：毫米 (mm)，图像坐标系（u 方向为 X，v 方向为 Y）。
- ANGLE：度，**顺时针为正**，范围 [-90, 90]。

### OpenCV `minAreaRect` 角度

- 返回 `((cx, cy), (w, h), angle)`。
- `angle` 范围 [-90, 0)，表示矩形最长边与水平轴的夹角（顺时针）。
- **我们不直接使用此角度**——而是取 `boxPoints` 四角点经 homography 变换后在世界系中计算方向。

---

## 3. 世界坐标系（World Frame / 标定后）

通过单应性标定（Homography），将像素坐标映射到机器人基坐标系的 XY 平面：

```
像素 (u, v) ——H矩阵——→ 世界 (x_mm, y_mm)
```

- 标定后世界系单位：毫米 (mm)。
- 世界系 X/Y 方向与机器人基坐标系 X/Y 一致（标定过程确定对应关系）。
- Z 轴不参与 homography（相机固定高度，Z 由配置 `work_z` 决定）。

### 角度变换（homography.transform_angle）

```python
world_pts = [H.transform(u, v) for u, v in corners_px]
dx = world_pts[1][0] - world_pts[0][0]
dy = world_pts[1][1] - world_pts[0][1]
angle_deg = math.degrees(math.atan2(dy, dx))
```

- `atan2(dy, dx)`：世界系 XY 平面内从 X 轴**逆时针**的角度（标准数学约定）。
- 因为相机朝下（v 轴与世界 Y 方向相反），图像中的"顺时针"在世界系中恰好是"逆时针"。
- **结论**：`transform_angle` 输出 = 世界系逆时针角度 = 机器人 Rz 正方向，可直接使用。

---

## 4. 坐标转换链路

```
┌─────────────────────────────────────────────────────────────────────┐
│  图像像素 (u_px, v_px, angle_cw_deg)                                │
│       │                                                             │
│       │  [Homography 标定矩阵]                                      │
│       ↓                                                             │
│  世界坐标 (x_mm, y_mm, angle_ccw_deg)                               │
│       │                                                             │
│       │  [CoordinateTransform.camera_to_robot]                      │
│       ↓                                                             │
│  机器人基坐标 (x_m, y_m, z_m, qw, qx, qy, qz)                      │
└─────────────────────────────────────────────────────────────────────┘
```

### 位置转换（camera_to_robot）

```
target_x = robot_pose.x + x_mm/1000 + camera_to_suction_dx + offset_dx
target_y = robot_pose.y + y_mm/1000 + camera_to_suction_dy + offset_dy
target_z = work_z + offset_dz
```

- `robot_pose.x/y`：拍照时机器人位姿（米）。
- `x_mm/1000`：VM/OpenCV 返回的毫米偏移 → 米。
- `camera_to_suction_dx/dy`：相机光心到吸盘中心的固定机械偏移（米）。
- `offset_dx/dy/dz`：校核补偿（米），来自 `CalibrationService`。

### 角度转换（compute_pick_target）

```
Rz = radians(vm_angle + offset_dr)
quaternion = rpy_to_quaternion(robot_pose.rx, robot_pose.ry, Rz)
```

- `vm_angle`：VM 或 OpenCV 返回的角度（度，顺时针为正 = 世界系逆时针）。
- `offset_dr`：校核角度补偿（度）。
- Rx/Ry 保持拍照位姿态不变，仅 Rz 匹配方块角度。

### 放置角度（compute_place_target）

```
Rz = robot_pose.rz + radians(offset_dr)
```

- 放置时不匹配方块角度，保持拍照位姿态 + 补偿。

---

## 5. 符号一致性验证

| 场景 | VM 报角度 | OpenCV transform_angle | 机器人 Rz | 物理旋转 |
|------|-----------|----------------------|-----------|----------|
| 方块水平 | 0° | 0° | 0 rad | 无旋转 |
| 方块顺时针转 30°（从上方看） | +30° | +30° | +0.524 rad | 逆时针（从上方看） |
| 方块逆时针转 45°（从上方看） | -45° | -45° | -0.785 rad | 顺时针（从上方看） |

> 注意："从上方看逆时针" = 右手定则正方向 = Rz 正值。
> VM 说"顺时针 +30°"是因为它从图像视角（从下往上看）描述，物理上和 Rz +30° 是同一个旋转。

---

## 6. 常见陷阱

| 陷阱 | 说明 |
|------|------|
| `cv2.minAreaRect` 的 angle | 范围 [-90, 0)，含义反直觉。**不要直接用**，用 corners + homography。 |
| 图像 Y 轴朝下 | 导致图像顺时针 = 世界逆时针。VM 和 OpenCV 的"顺时针正"在世界系里是"逆时针正"。 |
| RPY 顺序 | 必须是 Z-Y-X（先 Yaw 再 Pitch 再 Roll），与 AUBO Lua `rpy2quaternion` 一致。 |
| 单位混用 | 位置：VM/OpenCV 返回 mm，RobotPose 用 m。角度：VM 返回度，rpy_to_quaternion 用弧度。 |
| 四元数顺序 | AUBO 用 (w, x, y, z)，某些库用 (x, y, z, w)。本项目统一 (w, x, y, z)。 |

---

## 7. 文件索引

| 文件 | 职责 |
|------|------|
| `src/embodied_agent/robot/pose.py` | RobotPose + rpy_to_quaternion |
| `src/embodied_agent/transform/coordinate.py` | CoordinateTransform（位置+角度解算） |
| `src/embodied_agent/vision/models.py` | VisionObject（angle 定义：顺时针为正） |
| `src/embodied_agent/vision/opencv/homography.py` | HomographyModel（像素→世界 + transform_angle） |
| `src/embodied_agent/vision/opencv/detector.py` | ColorDetector（minAreaRect + corners） |
| `src/embodied_agent/calibration/offset.py` | CalibrationService（dx/dy/dz/dr 校核） |
| `src/embodied_agent/robot/lua/robot_tcp_server.aubo` | 真机 Lua（quaternion2rpy / rpy2quaternion） |
