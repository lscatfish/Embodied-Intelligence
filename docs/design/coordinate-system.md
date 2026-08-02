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

### 实际工作姿态（法兰朝下）

真机抓取/拍照时末端**法兰朝下**（吸盘对准桌面），示教器实测拍照位：

```
位置 (m):  X=-0.502  Y=-0.018  Z=0.588
姿态 (deg): RX=-179.76  RY=0.0004  RZ=-90.04
```

- **RX ≈ ±180°**：法兰绕 X 翻转，吸盘朝下。对应四元数 `(0, 1, 0, 0)`（或等价的 `(0,-1,0,0)`）。
- **RZ ≈ -90°**：拍照位的具体朝向（随安装而定，需现场标定）。
- 单位四元数 `(1,0,0,0)` = 法兰朝上，**不是**工作状态。冒烟服务预设已统一改为法兰朝下 `(0,1,0,0)`。

> **为什么 Rz 匹配不受翻转影响**：法兰朝下时（RX=±180°），工具 X 轴在世界系的方向为
> `[cos(Rz), sin(Rz), 0]`——只取决于 Rz，与翻转无关。因此"把方块世界角作为 Rz"的匹配逻辑
> 在法兰朝下时依然成立，无需额外修正。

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
- Z 轴不参与 homography；OpenCV 后端的抓放工作高度取自标定层 `anchor_z`（≈物块顶面法兰 Z，issue #125 起由检测输出携带），VM 后端仍由配置 `work_z` 决定。

### 角度变换（homography.transform_angle）

```python
world_pts = [H.transform(u, v) for u, v in corners_px]
dx = world_pts[1][0] - world_pts[0][0]
dy = world_pts[1][1] - world_pts[0][1]
angle_deg = math.degrees(math.atan2(dy, dx))
```

- 角点先经 homography 投到**世界系**（mm），再在世界系里 `atan2(dy, dx)`。
- `atan2(dy, dx)`：世界系 XY 平面内从 X 轴**逆时针**的角度（标准数学约定）= **Rz 正方向**。
- **正确且稳健**：homography 标定用真实点对拟合，本身吸收了相机安装朝向（含拍照位 RZ≈-90° 的旋转），输出与相机姿态无关，可直接作为 Rz。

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
Rz = radians(obj_angle + offset_dr)
quaternion = rpy_to_quaternion(robot_pose.rx, robot_pose.ry, Rz)
```

- `obj_angle`：`VisionObject.angle`，直接当作 Rz（世界系逆时针为正）。
- `offset_dr`：校核角度补偿（度），吸收相机安装旋转等固定偏移。
- Rx/Ry 保持拍照位姿态不变，仅 Rz 匹配方块角度。

> **⚠️ 已确认的符号 Bug（VM 后端）**
>
> `VisionObject.angle` 在两个后端约定**不一致**：
> - **OpenCV 后端**：`transform_angle` 输出世界系逆时针角（= Rz 约定）。直接当 Rz 用 **正确**。
> - **VM 后端**：VM 报"图像顺时针为正"。相机朝下无水平翻转时，图像顺时针 = 俯视顺时针 = **负 Rz**。
>   所以 VM 角度必须先**取反**才能当 Rz 用，但 `protocol.py` 直接把 `float(angle)` 塞进 `VisionObject`，
>   `compute_pick_target` 也没取反 → **符号错误**。
>
> 后果：方块转 θ（非 45° 倍数）时，吸盘会转到 -θ，误差 2θ。0°/45°/90° 时恰好不显现（方块对称），
> 裁判随机摆角（如 30°）会导致抓取/放置歪斜。
>
> **修复方案**：在 VM 协议解析处取反（`angle=-float(angle)`），使 `VisionObject.angle` 统一为
> "世界系逆时针为正"，并同步更新 `models.py` 的字段注释。修复后 `dr` 需重新校核。
>
> 已确认前提：工业相机**无水平翻转**（若有翻转则现有代码反而正确）。

### 放置角度（compute_place_target）

```
Rz = robot_pose.rz + radians(offset_dr)
```

- 放置时不匹配方块角度，保持拍照位姿态 + 补偿。

---

## 5. 符号一致性验证

以"方块绕 Z 轴旋转"为例（相机朝下、无水平翻转）：

| 物理旋转（俯视） | VM 报角度（顺时针正） | OpenCV transform_angle（世界逆时针正） | 正确 Rz |
|------------------|----------------------|--------------------------------------|---------|
| 不转 | 0° | 0° | 0 |
| 俯视逆时针 30° | **-30°** | **+30°** | **+0.524 rad** |
| 俯视顺时针 45° | **+45°** | **-45°** | **-0.785 rad** |

**关键结论**：

- VM 和 OpenCV 对同一物理旋转报**相反符号**。
- 正确 Rz = OpenCV 的符号（世界系逆时针为正）。
- VM 角度必须**取反**后才等于正确 Rz：`Rz = radians(-vm_angle + dr)`。
- 现有代码对 VM 没取反（`coordinate.py:50`），是已确认的符号 Bug（见第 4 节）。

> "俯视逆时针" = 右手定则正方向 = Rz 正值。
> VM 的"顺时针正"是图像视角约定；相机朝下时图像顺时针 = 俯视顺时针 = 负 Rz。

---

## 6. 常见陷阱

| 陷阱 | 说明 |
|------|------|
| `cv2.minAreaRect` 的 angle | 范围 [-90, 0)，含义反直觉。**不要直接用**，用 corners + homography。 |
| VM 角度符号 | VM"顺时针正" = 俯视顺时针 = **负 Rz**。与 OpenCV `transform_angle`（世界逆时针正）**符号相反**，用前必须取反。 |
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
| `src/embodied_agent/calibration/homography_catalog.py` | 标定层作用域、工作高度、默认选择与持久化；向 OpenCV 后端发布目录快照 |
| `src/embodied_agent/vision/opencv/detector.py` | ColorDetector（minAreaRect + corners） |
| `src/embodied_agent/calibration/offset.py` | CalibrationService（dx/dy/dz/dr 校核） |
| `src/embodied_agent/robot/lua/robot_tcp_server.aubo` | 真机 Lua（quaternion2rpy / rpy2quaternion） |
