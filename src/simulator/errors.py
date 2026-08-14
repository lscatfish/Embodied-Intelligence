"""仿真世界业务异常。

约定：物理不可达 / 逻辑错误一律抛异常，不做兜底（见根 AGENTS.md 安全规则）。
"""


class SimulatorError(Exception):
    """仿真世界业务异常基类。"""


class SpringOverCompressionError(SimulatorError):
    """吸盘弹簧压缩量超过物理上限：目标表面对当前法兰高度不可达。"""


class WorkRadiusExceededError(SimulatorError):
    """法兰目标位姿超出机械臂工作半径。"""


class EmptyGripperError(SimulatorError):
    """吸盘未持有方块时执行放下。"""


class GripperBusyError(SimulatorError):
    """吸盘已持有方块时重复吸取。"""
