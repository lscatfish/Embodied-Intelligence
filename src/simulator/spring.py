"""吸盘弹簧模型（纯数学，无 I/O）。

语义（ADR 0018，位姿感知版）：吸盘经安装点刚性挂在法兰上——安装点 = 法兰中心沿
法兰局部 +Z（工作方向）下垂 mount_drop；吸盘轴相对法兰局部 +Z 带小倾角
(tilt_sx, tilt_sy)（RPY Z-Y-X 序、yaw=0 的旋转作用于 (0,0,1)）。法兰端面到吸嘴尖
的静止长度为 L（沿吸盘轴）；法兰下降时吸嘴不能穿透接触面（水平面 z=surface_z），
弹簧沿倾斜后的轴被压缩，吸嘴尖停在接触面上：

    tip_rest = mount + axis·L
    compression δ = (surface_z − tip_rest.z) / (−axis.z)   （沿轴投影）

压缩量超过 MAX_COMPRESSION 即物理不可达，抛 SpringOverCompressionError。
吸取密封需要压缩量 >= MIN_SEAL_COMPRESSION。
"""

from __future__ import annotations

from dataclasses import dataclass

from robot_protocol.pose import RobotPose, rotate_vector, rpy_to_quaternion
from simulator.errors import SpringOverCompressionError

# 法兰端面到吸嘴尖的静止长度（米）
SUCTION_REST_LENGTH = 0.06
# 弹簧最大压缩量（米）：超过即物理不可达
SUCTION_MAX_COMPRESSION = 0.08
# 吸取密封所需的最小压缩量（米）
SUCTION_MIN_SEAL_COMPRESSION = 0.01
# 法兰朝下工作姿态四元数 (qw, qx, qy, qz)，见 docs/design/coordinate-system.md §1
FLANGE_DOWN_QUATERNION = (0.0, 1.0, 0.0, 0.0)
# 吸嘴唇边直径（米）：9mm 实物口径（ADR 0018）；吸附判定用投影圆半径
SUCTION_TIP_DIAMETER = 0.009
SUCTION_TIP_RADIUS = SUCTION_TIP_DIAMETER / 2.0


def _flange_quaternion(flange: RobotPose) -> tuple[float, float, float, float]:
    return (flange.qw, flange.qx, flange.qy, flange.qz)


@dataclass(frozen=True)
class SpringContact:
    """一次弹簧接触解算结果。"""

    tip: tuple[float, float, float]  # 吸嘴尖实际位置（基坐标系，米）
    compression: float  # 弹簧压缩量（米，沿吸盘轴），[0, max_compression]


class SuctionSpring:
    """吸盘弹簧：由法兰位姿与接触面高度解算吸嘴尖位置与压缩量。

    安装几何（ADR 0018）：mount_drop = 安装点相对法兰中心的下垂距离（法兰局部 +Z）；
    tilt_sx/tilt_sy = 吸盘轴相对法兰局部 +Z 的小倾角（弧度，RPY Z-Y-X 序 yaw=0）。
    倾角大到轴不再指向工作方向（局部 +Z 分量 ≤ 0）为非法安装，构造即抛 ValueError。
    """

    def __init__(
        self,
        rest_length: float = SUCTION_REST_LENGTH,
        max_compression: float = SUCTION_MAX_COMPRESSION,
        min_seal_compression: float = SUCTION_MIN_SEAL_COMPRESSION,
        mount_drop: float = 0.0,
        tilt_sx: float = 0.0,
        tilt_sy: float = 0.0,
    ) -> None:
        self.rest_length = rest_length
        self.max_compression = max_compression
        self.min_seal_compression = min_seal_compression
        self.mount_drop = mount_drop
        self.tilt_sx = tilt_sx
        self.tilt_sy = tilt_sy
        self._axis_local = rotate_vector(rpy_to_quaternion(tilt_sx, tilt_sy, 0.0), (0.0, 0.0, 1.0))
        if self._axis_local[2] <= 0.0:
            raise ValueError(f"吸盘安装倾角 (tilt_sx={tilt_sx}, tilt_sy={tilt_sy}) 过大：轴不再指向法兰工作方向")

    def axis_local(self) -> tuple[float, float, float]:
        """吸盘轴单位向量（法兰局部系，指向吸嘴侧）。"""
        return self._axis_local

    def mount_point_local(self) -> tuple[float, float, float]:
        """安装点（法兰局部系）：沿局部 +Z 下垂 mount_drop。"""
        return (0.0, 0.0, self.mount_drop)

    def mount_point(self, flange: RobotPose) -> tuple[float, float, float]:
        """安装点（基坐标系）：法兰中心 + R_flange·(0, 0, mount_drop)。"""
        offset = rotate_vector(_flange_quaternion(flange), (0.0, 0.0, self.mount_drop))
        return (flange.x + offset[0], flange.y + offset[1], flange.z + offset[2])

    def axis_base(self, flange: RobotPose) -> tuple[float, float, float]:
        """吸盘轴单位向量（基坐标系）。"""
        return rotate_vector(_flange_quaternion(flange), self._axis_local)

    def tip_rest(self, flange: RobotPose) -> tuple[float, float, float]:
        """无接触（弹簧不压缩）时的吸嘴尖位置（基坐标系）。"""
        mount = self.mount_point(flange)
        axis = self.axis_base(flange)
        return tuple(mount[i] + axis[i] * self.rest_length for i in range(3))

    def contact(self, flange: RobotPose, surface_z: float) -> SpringContact:
        """解算法兰位于 flange、水平接触面位于 surface_z 时的弹簧状态。

        压缩沿倾斜后的吸盘轴解算（穿透深度沿轴投影）；压缩量超过
        max_compression 时抛 SpringOverCompressionError（物理不可达）。
        """
        mount = self.mount_point(flange)
        axis = self.axis_base(flange)
        tip_rest = tuple(mount[i] + axis[i] * self.rest_length for i in range(3))
        if tip_rest[2] > surface_z:
            return SpringContact(tip=tip_rest, compression=0.0)
        compression = (surface_z - tip_rest[2]) / (-axis[2])
        if compression > self.max_compression:
            raise SpringOverCompressionError(
                f"弹簧压缩量 {compression:.4f}m 超过上限 {self.max_compression}m："
                f"法兰 z={flange.z:.4f}m 对接触面 z={surface_z:.4f}m 物理不可达"
            )
        effective = self.rest_length - compression
        tip = tuple(mount[i] + axis[i] * effective for i in range(3))
        return SpringContact(tip=tip, compression=compression)

    def is_sealed(self, compression: float) -> bool:
        """压缩量是否达到吸取密封所需的最小值。"""
        return compression >= self.min_seal_compression
