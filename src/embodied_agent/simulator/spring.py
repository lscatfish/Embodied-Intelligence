"""吸盘弹簧模型（纯数学，无 I/O）。

语义：法兰端面到吸嘴尖的静止长度为 L；法兰下降时吸嘴不能穿透接触面，
弹簧被压缩，吸嘴尖停在接触面上：

    tip_z = max(flange_z - L, surface_z)
    compression = clamp(surface_z - (flange_z - L), 0, MAX_COMPRESSION)

压缩量超过 MAX_COMPRESSION 即物理不可达，抛 SpringOverCompressionError。
吸取密封需要压缩量 >= MIN_SEAL_COMPRESSION。
"""

from __future__ import annotations

from dataclasses import dataclass

from embodied_agent.simulator.errors import SpringOverCompressionError

# 法兰端面到吸嘴尖的静止长度（米）
SUCTION_REST_LENGTH = 0.06
# 弹簧最大压缩量（米）：超过即物理不可达
SUCTION_MAX_COMPRESSION = 0.08
# 吸取密封所需的最小压缩量（米）
SUCTION_MIN_SEAL_COMPRESSION = 0.01
# 法兰朝下工作姿态四元数 (qw, qx, qy, qz)，见 docs/design/coordinate-system.md §1
FLANGE_DOWN_QUATERNION = (0.0, 1.0, 0.0, 0.0)


@dataclass(frozen=True)
class SpringContact:
    """一次弹簧接触解算结果。"""

    tip_z: float  # 吸嘴尖实际高度（基坐标系，米）
    compression: float  # 弹簧压缩量（米），[0, max_compression]


class SuctionSpring:
    """吸盘弹簧：由法兰高度与接触面高度解算吸嘴尖位置与压缩量。"""

    def __init__(
        self,
        rest_length: float = SUCTION_REST_LENGTH,
        max_compression: float = SUCTION_MAX_COMPRESSION,
        min_seal_compression: float = SUCTION_MIN_SEAL_COMPRESSION,
    ) -> None:
        self.rest_length = rest_length
        self.max_compression = max_compression
        self.min_seal_compression = min_seal_compression

    def contact(self, flange_z: float, surface_z: float) -> SpringContact:
        """解算法兰位于 flange_z、接触面位于 surface_z 时的弹簧状态。

        压缩量超过 max_compression 时抛 SpringOverCompressionError（物理不可达）。
        """
        tip_rest_z = flange_z - self.rest_length
        penetration = surface_z - tip_rest_z
        if penetration <= 0.0:
            return SpringContact(tip_z=tip_rest_z, compression=0.0)
        if penetration > self.max_compression:
            raise SpringOverCompressionError(
                f"弹簧压缩量 {penetration:.4f}m 超过上限 {self.max_compression}m："
                f"法兰 z={flange_z:.4f}m 对接触面 z={surface_z:.4f}m 物理不可达"
            )
        return SpringContact(tip_z=surface_z, compression=penetration)

    def is_sealed(self, compression: float) -> bool:
        """压缩量是否达到吸取密封所需的最小值。"""
        return compression >= self.min_seal_compression
