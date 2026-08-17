"""吸盘弹簧参数与安装几何（值类型，纯数学，无 I/O）。

issue #444 票 04（ADR 0019 决策 7）：吸盘弹簧引擎化——旧的位姿感知解析接触数学
（SuctionSpring.contact 沿轴解算压缩量）已退役，仓库不留第二份弹簧数学。本模块只
保留：弹簧/吸盘的命名常量、吸盘安装几何派生（供引擎建模与快照展示）、密封阈值判定。

**参数映射（旧解析模型 → 引擎 physics.add_spring_slider）**：

| 旧常量/语义 | 引擎表达 |
| --- | --- |
| rest_length = 0.06 | 弹簧滑块 qpos=0 参考位姿：吸嘴尖 = 安装点 + 轴·rest_length（`simulator/physics/world.py`） |
| max_compression = 0.08 | slide 关节行程限位 range_=[−0.08, 0]（qpos 负向 = 压缩；超限为带轻微软性过冲的硬限位，不再抛 SpringOverCompressionError） |
| min_seal = 0.01 | 密封判定阈值：grip 读取引擎压缩量（`PhysicsWorld.get_spring_compression`）≥ 0.01 |
| （新增）stiffness = 100 N/m | 关节线性弹簧刚度：下压力 = stiffness·压缩量（单调递增） |
| （新增）damping = 1.5 N·s/m | 关节阻尼（近临界阻尼防振铃） |

**安装几何（ADR 0018，仍由本模块派生）**：安装点 = 法兰中心沿法兰局部 +Z 下垂
mount_drop；吸盘轴 = 局部 +Z 经小倾角 (tilt_sx, tilt_sy)（RPY Z-Y-X 序、yaw=0 的旋转
作用于 (0,0,1)）；无压缩尖 = 安装点 + 轴·rest_length。倾角大到轴不再指向工作方向
（局部 +Z 分量 ≤ 0）为非法安装，构造即抛 ValueError。
"""

from __future__ import annotations

from dataclasses import dataclass

from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion

# 法兰端面到吸嘴尖的静止长度（米）：引擎弹簧滑块 qpos=0 参考位姿的轴向下探量
SUCTION_REST_LENGTH = 0.06
# 弹簧最大压缩量（米）：引擎 slide 关节行程限位 range_=[−0.08, 0]
SUCTION_MAX_COMPRESSION = 0.08
# 吸取密封所需的最小压缩量（米）：grip 读引擎压缩量 ≥ 本值才绑定
SUCTION_MIN_SEAL_COMPRESSION = 0.01
# 法兰朝下工作姿态四元数 (qw, qx, qy, qz)，见 docs/design/coordinate-system.md §1
FLANGE_DOWN_QUATERNION = (0.0, 1.0, 0.0, 0.0)
# 吸嘴唇边直径（米）：9mm 实物口径（ADR 0018）；吸附判定用投影圆半径
SUCTION_TIP_DIAMETER = 0.009
SUCTION_TIP_RADIUS = SUCTION_TIP_DIAMETER / 2.0

# 引擎弹簧滑块参数（票 04 定稿，映射见模块 docstring）：
# 刚度（N/m）：下压力 = stiffness·压缩量；阻尼（N·s/m）：近临界阻尼防振铃。
# 相对 30mm 方块（27g）选值：密封压缩 0.01 → 1N，抓取压缩 0.02 → 2N，量级合理。
SUCTION_SPRING_STIFFNESS = 100.0
SUCTION_SPRING_DAMPING = 1.5
# 吸盘碰撞体圆柱半高（米）：柱顶 = 安装点、柱底（唇边）= 吸嘴尖，与面板画的吸盘柱一致
SUCTION_CUP_HALF_HEIGHT = 0.03


@dataclass(frozen=True)
class SuctionSpring:
    """吸盘弹簧参数 + 安装几何（ADR 0018，值类型）。

    接触解算（压缩量随表面高度解算）已由引擎弹簧滑块接管（issue #444 票 04），
    本类型只承载参数与安装几何派生：轴/安装点/无压缩尖（供引擎建模与快照展示），
    以及密封阈值判定。
    """

    rest_length: float = SUCTION_REST_LENGTH
    max_compression: float = SUCTION_MAX_COMPRESSION
    min_seal_compression: float = SUCTION_MIN_SEAL_COMPRESSION
    mount_drop: float = 0.0
    tilt_sx: float = 0.0
    tilt_sy: float = 0.0

    def __post_init__(self) -> None:
        axis_local = rotate_vector(rpy_to_quaternion(self.tilt_sx, self.tilt_sy, 0.0), (0.0, 0.0, 1.0))
        if axis_local[2] <= 0.0:
            raise ValueError(
                f"吸盘安装倾角 (tilt_sx={self.tilt_sx}, tilt_sy={self.tilt_sy}) 过大：轴不再指向法兰工作方向"
            )
        object.__setattr__(self, "_axis_local", axis_local)

    def axis_local(self) -> tuple[float, float, float]:
        """吸盘轴单位向量（法兰局部系，指向吸嘴侧）。"""
        return self._axis_local

    def mount_point_local(self) -> tuple[float, float, float]:
        """安装点（法兰局部系）：沿局部 +Z 下垂 mount_drop。"""
        return (0.0, 0.0, self.mount_drop)

    def tip_rest(self, flange: RobotPose) -> tuple[float, float, float]:
        """无接触（弹簧不压缩）时的吸嘴尖位置（基坐标系）：安装点 + 轴·rest_length。

        纯安装几何（ADR 0018），供吸附跟随簿记与快照展示；压缩后的实际吸嘴尖
        由引擎（physics.get_pose 读弹簧滑块）给出。
        """
        mount = self.mount_point(flange)
        axis = self.axis_base(flange)
        return tuple(mount[i] + axis[i] * self.rest_length for i in range(3))

    def mount_point(self, flange: RobotPose) -> tuple[float, float, float]:
        """安装点（基坐标系）：法兰中心 + R_flange·(0, 0, mount_drop)。"""
        offset = rotate_vector((flange.qw, flange.qx, flange.qy, flange.qz), (0.0, 0.0, self.mount_drop))
        return (flange.x + offset[0], flange.y + offset[1], flange.z + offset[2])

    def axis_base(self, flange: RobotPose) -> tuple[float, float, float]:
        """吸盘轴单位向量（基坐标系）。"""
        return rotate_vector((flange.qw, flange.qx, flange.qy, flange.qz), self._axis_local)

    def is_sealed(self, compression: float) -> bool:
        """压缩量是否达到吸取密封所需的最小值（min_seal=0.01，引擎压缩量口径）。"""
        return compression >= self.min_seal_compression
