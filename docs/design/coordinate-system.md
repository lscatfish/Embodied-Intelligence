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

- `RobotPose`（`robot_protocol.pose`）：x/y/z 米 + qw/qx/qy/qz 四元数。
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
- 单位四元数 `(1,0,0,0)` = 法兰朝上，**不是**工作状态。仿真世界默认法兰姿态即法兰朝下 `(0,1,0,0)`（`FLANGE_DOWN_QUATERNION`）。

> **为什么 Rz 匹配不受翻转影响**：法兰朝下时（RX=±180°），工具 X 轴在世界系的方向为
> `[cos(Rz), sin(Rz), 0]`——只取决于 Rz，与翻转无关。因此"把方块世界角作为 Rz"的匹配逻辑
> 在法兰朝下时依然成立，无需额外修正。

---

## 2. 图像坐标系（Image Frame）

相机固定安装在法兰刚体上，主视方向朝向工作台；允许存在固定倾斜。图像坐标系：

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

OpenCV 后端通过**全局相机模型**（`embodied_agent/camera/model.py`，issue #590）将像素坐标解算为机器人基坐标系的世界坐标：像素先做显式畸变校正（k1/k2/p1/p2），再由结构列单应模型按「拍照位姿 − 标定基准位姿」与目标平面接触高度组装矩阵求交：

```
像素 (u, v) —去畸变—→ 去畸变像素 —结构列模型(拍照位姿, 平面接触高度)—→ 世界 (x_mm, y_mm)
```

- 标定后世界系单位：毫米 (mm)。
- 世界系 X/Y 方向与机器人基坐标系 X/Y 一致（标定过程确定对应关系）。
- 结构列模型 `H = [h1, h2, h3]`：前两列不随相机平移与目标面高度变化；第三列对「法兰抬升 − 平面抬高」的相对距离与相机世界系 XY 平移严格线性（`h3 = h3_ref + t·w − Δx·h1 − Δy·h2`，针孔模型下精确成立）。多档高度扫点共享 `(h1, h2, h3_ref, w)` 十二个结构参数，跨档结构约束正是畸变自标定的信号源；主点取画面中心，求解焦距只作去畸变归一化初值（`camera_focal_px`，仅 .env 可改）——有效像素焦距由结构列自动估计（issue #1811：投影块 `A=[1000·h1, 1000·h2, −w]=s·K·R` → `K·Kᵀ` 分解，3 组分层留出验证，估计通过才发布并把模型等价重参数化到估计焦距），不使用镜头标称值冒充测量。
- **平面高度统一用「接触高度」表达**（杯尖触到该平面时的法兰 Z，语义沿用旧 `anchor_z`；换吸盘或工具长度变了要重标）。高度来源二选一：方块类检测**逐检测单目估高**（30mm 边长先验，`estimate_plane_touch_z` 对平均边长二分求根），槽检测用**存档平面**（槽底/台面接触高度，多槽联合估计）。VM 后端仍由配置 `work_z` 决定（不变）。
- **位姿闸只保留旋转 1°**：XY 平移与高度平移都由模型按「拍照位姿 − 标定基准位姿」精确吸收，无需每个站位重新标定；只有整体旋转超过 1°（`validate_observation_pose` 三维旋转守卫，ADR 0014 观测 RZ 锁定）才判位姿不一致、拒绝解算。旧 ΔZ>5mm 高度闸已删除。
- 模型未标定、平面语义无效时直接报错，不跨用途、不跨层回退——高度不再有按用途分层的单一工作高度，旧「按用途分层 Homography」体系随之退役。

### 角度变换（camera/model.py 的 transform_angle）

```python
world_pts = model.transform_points(corners_px, capture_pose=..., plane_touch_z=...)
edge1 = (world_pts[1] - world_pts[0]) - (world_pts[3] - world_pts[2])
edge2 = (world_pts[2] - world_pts[1]) - (world_pts[0] - world_pts[3])
# mod 90 折叠与 4θ 圆平均均为 robot_protocol/placement_math.py 的共享实现（issue #386 后全库唯一实现地）
a1 = wrap_yaw_deviation_deg(degrees(atan2(edge1.y, edge1.x)))
a2 = wrap_yaw_deviation_deg(degrees(atan2(edge2.y, edge2.x)))
# 4θ 圆平均：在 4 倍角上向量求和，避免 [-45,45) 边界回绕；
# 仅 2 个方向估计、无冗余度，故显式关闭守卫（min_resultant=None）
angle_deg = mean_frame_angle_deg([a1, a2], min_resultant=None)
```

- 角点先经全局相机模型投到**世界系**（mm）。
- 正方形具有 90° 旋转对称，因此取**两对平行边向量相消平均**：
  - `v01 − v23`（第 0-1 边与对边 2-3 的差值，抵消角点噪声）；
  - `v12 − v30`（第 1-2 边与对边 3-0 的差值）。
- 每对边给出正方形主轴方向的一个估计，先**mod 90 折叠**到 `[-45, 45)`，再用**4θ 圆平均**合成最终方向。折叠（`robot_protocol/placement_math.py::wrap_yaw_deviation_deg`）含 ±45°/0° 浮点吸附：贴近边界的读数直接吸附到 −45°/0°，避免毛刺在两态间跳。
- **输出区间恒为 `[-45°, 45°)`**，可直接作为 Rz：世界系 XY 平面内从 X 轴**逆时针**为正（标准数学约定）。
- **设计动机（issue #261）**：OpenCV `minAreaRect` 返回的 `angle` 依赖 w/h 哪条边更长，正方形接近时长边与短边会交换，导致"第一条边"在 θ 与 θ+90° 之间跳变；旧实现（取第一条边 `atan2`）把这一跳变直接传给抓取 yaw，使吸盘每次抓取独立"掷 90° 硬币"，不对称贴合把落点偏置随机旋转 90°。新估计器从四角点几何内部消去 w/h 交换歧义，输出不再跳变。

---

## 4. 坐标转换与放置校正链路

### OpenCV 后端

```
像素 (u, v)
  → 去畸变（k1/k2/p1/p2）
  → 结构列模型：按「拍照位姿 − 标定基准位姿」+ 目标平面接触高度组装矩阵求交
  → 世界坐标 (x_mm, y_mm) + 该平面接触高度 z
  → VisionObject(x_m, y_m, z, angle_ccw_deg, capture_pose)
```

OpenCV 后端经全局相机模型直接输出机器人基坐标系世界位置。固定相机倾斜与透视已由结构列模型吸收；解算平面高度二选一——方块类检测**逐检测单目估高**（30mm 边长先验），槽检测用**存档槽底平面**（`PLANE_SLOT_FLOOR`）。位姿闸只保留**旋转 1°**（`validate_observation_pose` 三维旋转守卫）；XY/高度平移由模型按「拍照位姿 − 标定基准位姿」精确吸收，旧 ΔZ>5mm 高度闸已删除。

### VM 后端（相机→基坐标解算）

```
target_x = capture_pose.x + x_mm/1000 + camera_to_suction_dx
target_y = capture_pose.y + y_mm/1000 + camera_to_suction_dy
target_z = work_z
```

- VM 给出相机系毫米偏移，`VmDetectAdapter.detect` 内联完成上述平移和单位换算（issue #424：原 `transform/coordinate.py` 三行算术内联，`CoordinateTransform` 类与 `transform` 包退役）。
- `camera_to_suction_dx/dy` 是相机光心到吸盘中心的固定机械偏移。
- 旧 `COMPENSATION_DX/DY/DZ/DR`、`CalibrationService` 与 `offset.json` 已删除。
- VM 协议层已用 `angle=-float(angle)` 把顺时针图像角统一为世界系逆时针角。

### 抓取位姿

```
Rz = radians(block.angle)
T_pick = (block.x, block.y, block.z, capture_pose.Rx, capture_pose.Ry, Rz)
```

抓取只服从全局相机模型解算结果和方块世界角，不使用放置校正。

### 放置位姿

```
T0      = 视觉目标（槽世界 XYZ）+ 拍照姿态 rx/ry + 放置 rz（槽实测角对拍照 rz 就近对正）
T1      = T0 ⊗ ΔR                          # 垂直度：块底平行度（法兰局部右乘）
T2      = Rz(共享学习 yaw) ⊗ T1            # 世界系左乘（v6 单层共享 yaw）
heading = T2 四元数工具 X 轴水平投影        # 实际放置朝向
T3      = T2 + R2(heading)·(forward,left)  # 工具推压 XY
T_final = T3 + 放置高度偏移                # 世界系 Z 标量（最后施加）
```

- `T0` 的 XY 由存档槽底平面（`PLANE_SLOT_FLOOR`）解算，Z 为槽底接触高度（`plane_archives.slot_floor_touch_z`）；姿态 rx/ry 取拍照姿态，放置 rz = 目标角（槽实测角）对拍照位姿 rz 的**就近对正**（`nearest_square_alignment_rad`，issue #1892 / ADR 0029——推翻旧「锁拍照 rz」：槽实测角是每轮建图的新鲜事实，托盘摆角经此进入执行链；板 yaw 叠加通道随之退役，避免双重修正）。
- 合成顺序与每层所有权同 `docs/任务二全流程与误差修正体系.md` §6，生产实现收敛于 `robot/placement/composition.py::compose_place_pose`：垂直度 ΔR 为法兰局部刚体校正（右乘，`compose_raw_place_pose` 内联施加）；共享学习 yaw 绕世界 Z 左乘一次施加（板 yaw 不参与合成，其事实留补偿经验供缺测传播/守卫比对）；工具推压 XY 在 yaw 确定后按最终工具朝向生成（`to_world_xy`，保证 wrap90 等价分支与真实推压方向一致，issue #328）；放置高度偏移为世界系 Z 标量、与姿态解耦，最后直接加（ADR 0013）。
- **历史注（ΔT_mean，已整套退役）**：ΔT_mean 是最早的端到端法兰局部六自由度校正（三轴平移算术平均 + Markley 四元数等权平均），能吸一切误差也因此什么误差都吸、没有独占物理量；ADR 0013 先令其退出生产热路（存量样本一次性折算进 ΔR/共享 yaw/工具推压/高度偏移四 owner），issue #594 将手动校正会话、样本持久化与 GUI 校正页面整套删除，仅剩「放置高度偏移」标量经 `PlaceHeightOffsetStore` 作只读存量通道。详见 `docs/任务二全流程与误差修正体系.md` §6.1。

---

## 5. 符号一致性验证

以"方块绕 Z 轴旋转"为例（相机朝下、无水平翻转）：

| 物理旋转（俯视） | VM 报角度（顺时针正） | OpenCV transform_angle（世界逆时针正，mod 90 规范角） | 正确 Rz |
|------------------|----------------------|------------------------------------------------------|---------|
| 不转 | 0° | 0° | 0 |
| 俯视逆时针 30° | **-30°** | **+30°** | **+0.524 rad** |
| 俯视顺时针 45° | **+45°** | **-45°** | **-0.785 rad** |
| 俯视逆时针 100° | **-100°** | **+10°**（100° mod 90 = 10°） | **+0.175 rad** |

**关键结论**：

- VM 原始角和 OpenCV 世界角对同一物理旋转报**相反符号**。
- 正确 Rz = OpenCV 的符号（世界系逆时针为正）。
- VM 协议解析已经取反，因此两个后端输出的 `VisionObject.angle` 均可直接作为正确 Rz：`Rz = radians(angle)`。
- OpenCV `transform_angle` 输出为**mod 90 规范角**，恒在 `[-45°, 45°)`；例如俯视逆时针 100° 的方块与 10° 等价，输出 +10°。折叠与 4θ 圆平均的全库唯一实现为 `robot_protocol/placement_math.py` 的 `wrap_yaw_deviation_deg` / `mean_frame_angle_deg`（issue #386），折叠含 ±45°/0° 浮点吸附。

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
| `src/robot_protocol/pose.py` | RobotPose + 四元数/RPY 数学原语（ADR 0017） |
| `src/robot_protocol/placement_math.py` | mod 90 折叠 `wrap_yaw_deviation_deg` / 4θ 圆平均 `mean_frame_angle_deg` / `canonical_angle_from_corners`（issue #386 后全库唯一实现地） |
| `src/embodied_agent/robot/placement/math.py` | PickTarget + 方块/框角任务域数学（issue #452，自 pose.py 改名） |
| `src/embodied_agent/vision/vm/adapter.py` | VmDetectAdapter（VM 相机系 mm → 基坐标米内联解算，issue #424） |
| `src/embodied_agent/vision/models.py` | VisionObject（基坐标米；angle 为世界系逆时针正） |
| `src/embodied_agent/camera/model.py` | GlobalCameraModel（世界→去畸变像素结构列 h1/h2/h3_ref/w + 畸变系数 + 逐检测单目估高，#590） |
| `src/embodied_agent/camera/store.py` | 全局相机模型持久化（模型 + 槽底/台面平面存档 + revision 指纹，写入即通知，#590） |
| `src/embodied_agent/vision/opencv/detector.py` | ColorDetector（minAreaRect + corners） |
| `src/embodied_agent/calibration/placement/correction.py` | 放置域残留公共件：`relative_correction` 相对位姿求解、标定指纹解析、`PlaceHeightOffsetStore` 放置高度偏移只读存量（手动六自由度校正机制已整套退役，issue #594） |
| `src/embodied_agent/robot/placement/composition.py` | 放置校正栈与合成链（ΔR → 共享学习 yaw → 工具推压 → 高度偏移，ADR 0013；放置 rz 就近对正 #1892） |
| `src/embodied_agent/robot/service.py` | 抓取/原始放置位姿合成及正式放置校正出口 |
| `src/embodied_agent/robot/lua/robot_tcp_server.aubo` | 真机 Lua（quaternion2rpy / rpy2quaternion） |
| `docs/design/10-tool-push-heading-compensation.md` | 工具推压、实际放置朝向与三类 yaw 的边界 |
