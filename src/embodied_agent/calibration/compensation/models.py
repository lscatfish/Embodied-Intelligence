# SPDX-License-Identifier: Apache-2.0
"""补偿会话样本值对象簇（issue #840 自 session.py 拆出）：冻结 dataclass 纯值对象。

``CompensationSample``（+ ``CommandedTarget``/``ExecutedPlacement``/``ActualMeasurement``/
``PlacementDeviation``/``YawChain``/``ToolPushIncrement`` 子结构）是 samples.json
落盘/解析的唯一拆装点；``to_dict``/``from_dict`` 与 session 恢复标记一起被
持久化 golden 测试锁定。纯值对象、零 I/O、零会话引用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from robot_protocol.pose import RobotPose

__all__ = [
    "ActualMeasurement",
    "CommandedTarget",
    "CompensationSample",
    "ExecutedPlacement",
    "PlacementDeviation",
    "ToolPushIncrement",
    "YawChain",
]


# ─── 补偿会话样本值对象（issue #399）：_place_one 的 30+ 字段 dict 收敛为冻结 dataclass，
# to_dict/from_dict 是 samples.json 落盘/解析的唯一拆装点。键出现语义即格式的一部分：
# 可选字段为 None 时该键不写入（各失败分支落盘的键集合不同），改动会让存量会话文件漂移。


@dataclass(frozen=True)
class CommandedTarget:
    """指令目标：槽位世界坐标（mm）+ 合成命令位姿（ADR 0013 数据纪律落盘）。"""

    x_mm: float
    y_mm: float
    z_mm: float
    yaw_deg: float
    pose: RobotPose

    def to_dict(self) -> dict[str, Any]:
        return {
            "x_mm": self.x_mm,
            "y_mm": self.y_mm,
            "z_mm": self.z_mm,
            "yaw_deg": self.yaw_deg,
            "pose": self.pose.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CommandedTarget:
        return cls(
            x_mm=data["x_mm"],
            y_mm=data["y_mm"],
            z_mm=data["z_mm"],
            yaw_deg=data["yaw_deg"],
            pose=RobotPose.from_dict(data["pose"]),
        )


@dataclass(frozen=True)
class ExecutedPlacement:
    """实测放置位姿（放置动作完成后的 GETPOSE）。"""

    yaw_deg: float
    pose: RobotPose

    def to_dict(self) -> dict[str, Any]:
        return {"yaw_deg": self.yaw_deg, "pose": self.pose.to_dict()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ExecutedPlacement:
        return cls(yaw_deg=data["yaw_deg"], pose=RobotPose.from_dict(data["pose"]))


@dataclass(frozen=True)
class ActualMeasurement:
    """复检实测落点（mm/度）；z_mm 后端不测时为 None（键保留、值为 null）。"""

    x_mm: float
    y_mm: float
    z_mm: float | None
    yaw_deg: float

    def to_dict(self) -> dict[str, Any]:
        return {"x_mm": self.x_mm, "y_mm": self.y_mm, "z_mm": self.z_mm, "yaw_deg": self.yaw_deg}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ActualMeasurement:
        return cls(x_mm=data["x_mm"], y_mm=data["y_mm"], z_mm=data["z_mm"], yaw_deg=data["yaw_deg"])


@dataclass(frozen=True)
class PlacementDeviation:
    """偏差结算：XY 对指令目标（mm）；yaw 误差为块-框相对角；搬运旋转仅诊断。"""

    dx_mm: float
    dy_mm: float
    magnitude_mm: float
    yaw_err_deg: float
    transport_rotation_deg: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "dx_mm": self.dx_mm,
            "dy_mm": self.dy_mm,
            "magnitude_mm": self.magnitude_mm,
            "yaw_err_deg": self.yaw_err_deg,
            "transport_rotation_deg": self.transport_rotation_deg,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PlacementDeviation:
        return cls(
            dx_mm=data["dx_mm"],
            dy_mm=data["dy_mm"],
            magnitude_mm=data["magnitude_mm"],
            yaw_err_deg=data["yaw_err_deg"],
            transport_rotation_deg=data["transport_rotation_deg"],
        )


@dataclass(frozen=True)
class YawChain:
    """yaw 链全角度落盘：抓取角 / 指令放置 yaw / 实测放置 yaw / 复检块角 / 框角。"""

    pick_angle_deg: float
    commanded_place_yaw_deg: float
    executed_place_yaw_deg: float
    recheck_angle_deg: float
    tray_angle_deg: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "pick_angle_deg": self.pick_angle_deg,
            "commanded_place_yaw_deg": self.commanded_place_yaw_deg,
            "executed_place_yaw_deg": self.executed_place_yaw_deg,
            "recheck_angle_deg": self.recheck_angle_deg,
            "tray_angle_deg": self.tray_angle_deg,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> YawChain:
        return cls(
            pick_angle_deg=data["pick_angle_deg"],
            commanded_place_yaw_deg=data["commanded_place_yaw_deg"],
            executed_place_yaw_deg=data["executed_place_yaw_deg"],
            recheck_angle_deg=data["recheck_angle_deg"],
            tray_angle_deg=data["tray_angle_deg"],
        )


@dataclass(frozen=True)
class ToolPushIncrement:
    """学习入账的工具推压增量：入账朝向（实测位姿）+ 朝向系 forward/left（mm）。"""

    heading_deg: float
    forward_mm: float
    left_mm: float

    def to_dict(self) -> dict[str, Any]:
        return {"heading_deg": self.heading_deg, "forward_mm": self.forward_mm, "left_mm": self.left_mm}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ToolPushIncrement:
        return cls(heading_deg=data["heading_deg"], forward_mm=data["forward_mm"], left_mm=data["left_mm"])


@dataclass(frozen=True)
class CompensationSample:
    """一次抓放-复检的全特征样本（samples.json 逐条记录）。

    基础七字段恒在；其余字段按管线进度与分支出现（None = 该键不落盘）：
    早失败（托盘/块未检出）只有 fail_*；晚失败（复检失败）另含 pick_angle_deg/image；
    成功样本含 commanded/executed/actual/deviation/yaw_chain；学习模式另含
    tool_push_increment/yaw_status。
    """

    round: int
    block_color: str
    tray_color: str
    tray_key: str
    mode: str
    status: str
    timestamp: str
    pick_angle_deg: float | None = None
    image: str | None = None
    tray_angle_deg: float | None = None
    commanded: CommandedTarget | None = None
    executed: ExecutedPlacement | None = None
    actual: ActualMeasurement | None = None
    deviation: PlacementDeviation | None = None
    yaw_chain: YawChain | None = None
    accepted: bool | None = None
    tool_push_increment: ToolPushIncrement | None = None
    yaw_status: str | None = None
    fail_reason: str | None = None
    fail_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """落盘 dict 形态：基础键恒在，可选字段 None 时键不写入（键集合即格式）。"""
        data: dict[str, Any] = {
            "round": self.round,
            "block_color": self.block_color,
            "tray_color": self.tray_color,
            "tray_key": self.tray_key,
            "mode": self.mode,
            "status": self.status,
            "timestamp": self.timestamp,
        }
        if self.pick_angle_deg is not None:
            data["pick_angle_deg"] = self.pick_angle_deg
        if self.image is not None:
            data["image"] = self.image
        if self.tray_angle_deg is not None:
            data["tray_angle_deg"] = self.tray_angle_deg
        if self.commanded is not None:
            data["commanded"] = self.commanded.to_dict()
        if self.executed is not None:
            data["executed"] = self.executed.to_dict()
        if self.actual is not None:
            data["actual"] = self.actual.to_dict()
        if self.deviation is not None:
            data["deviation"] = self.deviation.to_dict()
        if self.yaw_chain is not None:
            data["yaw_chain"] = self.yaw_chain.to_dict()
        if self.accepted is not None:
            data["accepted"] = self.accepted
        if self.tool_push_increment is not None:
            data["tool_push_increment"] = self.tool_push_increment.to_dict()
        if self.yaw_status is not None:
            data["yaw_status"] = self.yaw_status
        if self.fail_reason is not None:
            data["fail_reason"] = self.fail_reason
        if self.fail_code is not None:
            data["fail_code"] = self.fail_code
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CompensationSample:
        """to_dict 的逆操作；缺省键按 None 还原（与落盘键出现语义互逆）。"""

        def _group(key: str, parser: Callable[[dict[str, Any]], Any]) -> Any:
            value = data.get(key)
            return None if value is None else parser(value)

        return cls(
            round=data["round"],
            block_color=data["block_color"],
            tray_color=data["tray_color"],
            tray_key=data["tray_key"],
            mode=data["mode"],
            status=data["status"],
            timestamp=data["timestamp"],
            pick_angle_deg=data.get("pick_angle_deg"),
            image=data.get("image"),
            tray_angle_deg=data.get("tray_angle_deg"),
            commanded=_group("commanded", CommandedTarget.from_dict),
            executed=_group("executed", ExecutedPlacement.from_dict),
            actual=_group("actual", ActualMeasurement.from_dict),
            deviation=_group("deviation", PlacementDeviation.from_dict),
            yaw_chain=_group("yaw_chain", YawChain.from_dict),
            accepted=data.get("accepted"),
            tool_push_increment=_group("tool_push_increment", ToolPushIncrement.from_dict),
            yaw_status=data.get("yaw_status"),
            fail_reason=data.get("fail_reason"),
            fail_code=data.get("fail_code"),
        )
