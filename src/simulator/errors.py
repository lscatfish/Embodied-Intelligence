"""仿真世界业务异常。

约定：物理不可达 / 逻辑错误一律抛异常，不做兜底（见根 AGENTS.md 安全规则）。
"""


class SimulatorError(Exception):
    """仿真世界业务异常基类。"""


class SpringOverCompressionError(SimulatorError):
    """吸盘弹簧压缩量超过物理上限：目标表面对当前法兰高度不可达。

    定性（issue #444 票 06）：**协议保留字段，引擎时代不再触发**——旧解析弹簧的
    过压缩异常已由引擎弹簧滑块行程限位承担（spring.py 退役解析接触数学，ADR 0019
    决策 7），弹簧压满纳入运动碰撞钳制（截停回 OK，见 robot_server docstring 与
    devlog 票 06）。类与 robot_server 的 `→ SPRING_OVERTRAVEL` 映射保留仅供防御
    捕获（协议字段既有语义，不新增/不删除），引擎时代无任何路径抛出本异常。
    """


class WorkRadiusExceededError(SimulatorError):
    """法兰目标位姿超出机械臂工作半径。"""


class EmptyGripperError(SimulatorError):
    """吸盘未持有方块时执行放下。"""


class GripperBusyError(SimulatorError):
    """吸盘已持有方块时重复吸取。"""
