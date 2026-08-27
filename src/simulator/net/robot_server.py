# SPDX-License-Identifier: Apache-2.0
"""仿真机械臂 TCP 服务端（全真 AUBO 协议，issue #405）。

与 src/embodied_agent/robot/client.py 的 RobotClient 全协议兼容：LF 分隔 ASCII、
一问一答，覆盖客户端全部命令（MOVEJ/MOVEL/MOVE_REL/ROTATE_REL/DESCEND/ASCEND/
GRIP/RELEASE/LIGHT_ON/LIGHT_OFF/GETPOSE/GET_MOTION_PROFILES）；STOP 为仿真侧
扩展命令（#75 起 Agent 已不再发送，生产客户端 client.py 无 STOP：真机 Lua 阻塞式
一问一答无法在运动中接收，发送触发保护性急停；仿真运动可中断故 STOP 功能成立）。

本服务是**薄 adapter**（issue #481）：运动语义（五档时长模型、slerp 插值、
碰撞钳制、STOP、运动串行锁）全部住在 `motion/motion_executor.MotionExecutor`——命令
解析后调 `executor.move_to`，把 `MotionOutcome` 映射回协议串；GRIP/RELEASE/
LIGHT/GETPOSE 等非运动命令仍在本层处理（GRIP=开泵、RELEASE=关泵，走 SimWorld
泵开关与持续判定语义，issue #508）。LIGHT_ON/LIGHT_OFF 写
`world.toolhead.light_on` 后经可选回调 `on_light_change(light_on)` 通知注入方
（#795 双光源模型「协议为源、渲染为果」：runner 闭包据此对 CAPTURE + 面板预览
两个渲染器同步切腕部光层 set_wrist_light——环境光档正交不受影响；缺省不注入
则不联动，本层不认识渲染器）。

关键语义（协议行为与迁移前完全一致）：

- 错误映射：out_of_radius → ERROR,IK_FAIL；clamped（碰撞钳制截停）→ 按到位
  语义回 OK（ADR 0019 决策 5，永不回错误码）；stopped → ERROR,STOPPED；
  WorkRadiusExceededError → ERROR,IK_FAIL；SpringOverCompressionError →
  ERROR,SPRING_OVERTRAVEL（**协议保留字段，引擎时代不再触发**：旧解析弹簧的
  过压缩异常已由引擎弹簧滑块行程限位承担，弹簧压满纳入碰撞钳制截停回 OK，见
  devlog 票 06 定性；异常类保留仅供防御捕获）；参数解析失败 → ERROR,BAD_ARGS；
  非法挡位 → ERROR,BAD_SPEED_GEAR；未知命令 → ERROR,UNKNOWN_CMD,<cmd>。
  无挡位运动命令一律 ERROR,BAD_ARGS——严格于真机宽容行为（AUBO Lua 侧
  DEFAULT_SPEED_GEAR=MEDIUM 兜底执行）：Agent 侧 RobotClient 经 _send_motion
  恒定携带挡位字段，无业务消费者，故为对真机的有意偏离（issue #587 定案，
  删除死兼容），便于未来调试判断"仿真器拒收/真机接收"的同一命令并非 bug。
- 超限碰撞（穿透/力超 simulator.yaml `collision` 节阈值）只写 sim 内部日志
  （双方实体/量值/仿真时间），不进任何协议响应。
- STOP：取消在途运动——在途 move 回 ERROR,STOPPED，STOP 自身回 OK；运动外
  STOP 幂等回 OK。
- 幂等（真机盲发语义，issue #508 泵开关模型）：GRIP = 开泵（泵开期间持续判定
  自动吸附）、RELEASE = 关泵（持有则放下）——两者均幂等恒回 OK；吸没吸到由
  视觉复测/快照 holding 暴露（RobotClient.release() 双发兜底，第二次必须 OK）。
- MOVEJ/MOVEL 在仿真中不区分关节/直线轨迹（轨迹本身是仿真量），统一走同一
  插值通道；差异只在真机轨迹形状，对协议与时长语义无影响。

并发模型：多客户端各自一问一答；运动命令由执行器锁串行化（后到者排队），
STOP 经共享事件打断在途运动，不需要任务取消。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass

from robot_protocol.pose import RobotPose, rpy_to_quaternion
from robot_protocol.speed import normalize_speed_gear
from simulator.motion.motion_executor import (
    DEFAULT_STEP_HZ,
    MOTION_PROFILES,
    MotionExecutor,
    MotionOutcome,
    normalize_quaternion,
)
from simulator.world.errors import SpringOverCompressionError, WorkRadiusExceededError
from simulator.world.world import SimWorld

logger = logging.getLogger(__name__)


class _CommandError(Exception):
    """命令解析/参数错误，消息即 ERROR 响应的原因字段（如 BAD_ARGS）。"""


def _parse_floats(args: list[str]) -> list[float]:
    """把运动命令数值参数转 float，解析失败统一映射 BAD_ARGS。"""
    try:
        return [float(v) for v in args]
    except ValueError as exc:
        raise _CommandError("BAD_ARGS") from exc


def _parse_absolute(args: list[str], current: RobotPose) -> RobotPose:
    """MOVEJ/MOVEL：绝对目标位姿（x,y,z,qw,qx,qy,qz，四元数归一化校验）。"""
    values = _parse_floats(args)
    try:
        qw, qx, qy, qz = normalize_quaternion((values[3], values[4], values[5], values[6]))
    except ValueError as exc:
        raise _CommandError("BAD_ARGS") from exc
    return RobotPose(x=values[0], y=values[1], z=values[2], qw=qw, qx=qx, qy=qy, qz=qz)


def _parse_relative(args: list[str], current: RobotPose) -> RobotPose:
    """MOVE_REL：相对当前位姿平移叠加（x,y,z 增量）。"""
    values = _parse_floats(args)
    return RobotPose(
        x=current.x + values[0],
        y=current.y + values[1],
        z=current.z + values[2],
        qw=current.qw,
        qx=current.qx,
        qy=current.qy,
        qz=current.qz,
    )


def _parse_rotate(args: list[str], current: RobotPose) -> RobotPose:
    """ROTATE_REL：RPY 增量叠加（Z-Y-X 序，docs/design/coordinate-system.md §1）。"""
    values = _parse_floats(args)
    qw, qx, qy, qz = rpy_to_quaternion(current.rx + values[0], current.ry + values[1], current.rz + values[2])
    return RobotPose(x=current.x, y=current.y, z=current.z, qw=qw, qx=qx, qy=qy, qz=qz)


def _parse_descend(args: list[str], current: RobotPose) -> RobotPose:
    """DESCEND：沿当前姿态 z 负向移动指定距离。"""
    values = _parse_floats(args)
    return RobotPose(
        x=current.x,
        y=current.y,
        z=current.z - values[0],
        qw=current.qw,
        qx=current.qx,
        qy=current.qy,
        qz=current.qz,
    )


def _parse_ascend(args: list[str], current: RobotPose) -> RobotPose:
    """ASCEND：沿当前姿态 z 正向移动指定距离。"""
    values = _parse_floats(args)
    return RobotPose(
        x=current.x,
        y=current.y,
        z=current.z + values[0],
        qw=current.qw,
        qx=current.qx,
        qy=current.qy,
        qz=current.qz,
    )


@dataclass(frozen=True)
class _MotionSpec:
    """运动命令解析元数据（命令注册表表项）。

    arg_count = 协议数值参数个数（不含挡位字段）；parse 为纯函数
    （(数值参数, current) -> 目标位姿），current 由调用方传入、不依赖服务端
    实例——命令行解析属薄 adapter 层纯转换（issue #870）。
    """

    arg_count: int
    parse: Callable[[list[str], RobotPose], RobotPose]


# 运动命令注册表（issue #870）：新运动命令接入 = 一条表项（参数个数 + 纯函数
# parse），不再堆 if 分支。
_MOTION_SPECS: dict[str, _MotionSpec] = {
    "MOVEJ": _MotionSpec(arg_count=7, parse=_parse_absolute),
    "MOVEL": _MotionSpec(arg_count=7, parse=_parse_absolute),
    "MOVE_REL": _MotionSpec(arg_count=3, parse=_parse_relative),
    "ROTATE_REL": _MotionSpec(arg_count=3, parse=_parse_rotate),
    "DESCEND": _MotionSpec(arg_count=1, parse=_parse_descend),
    "ASCEND": _MotionSpec(arg_count=1, parse=_parse_ascend),
}


def _handle_getpose(server: SimRobotTcpServer, args: list[str]) -> str:
    """GETPOSE：返回当前法兰位姿——运动中即当前插值位姿（世界里的法兰即真值）。"""
    return "POSE," + server._world.toolhead.flange.to_command_args()


def _handle_get_motion_profiles(server: SimRobotTcpServer, args: list[str]) -> str:
    """GET_MOTION_PROFILES：展开五档运动档案（名称 + 关节/末端速度与加速度）。"""
    fields = ["MOTION_PROFILES"]
    for profile in MOTION_PROFILES:
        fields.extend(str(value) for value in profile)
    return ",".join(fields)


def _handle_grip(server: SimRobotTcpServer, args: list[str]) -> str:
    """GRIP = 开泵（issue #508）：幂等恒回 OK——泵开期间持续判定自动吸附，
    吸没吸到由视觉复测/快照 holding 暴露，不再抛 GripperBusyError。"""
    server._world.grip()
    return "OK"


def _handle_release(server: SimRobotTcpServer, args: list[str]) -> str:
    """RELEASE = 关泵（issue #508）：持有则解焊沉降落定，未持有只关泵——幂等
    恒回 OK（RobotClient.release() 双发兜底，空吸盘第二次必须 OK）。"""
    server._world.release()
    return "OK"


def _handle_light_on(server: SimRobotTcpServer, args: list[str]) -> str:
    """LIGHT_ON：开腕部光（#795 双光源模型）——写 light_on 后回调注入方切渲染器腕部光层。"""
    server._world.toolhead.light_on = True
    server._notify_light_change(True)
    return "OK"


def _handle_light_off(server: SimRobotTcpServer, args: list[str]) -> str:
    """LIGHT_OFF：关腕部光（#795 双光源模型）——写 light_on 后回调注入方切渲染器腕部光层。"""
    server._world.toolhead.light_on = False
    server._notify_light_change(False)
    return "OK"


def _handle_stop(server: SimRobotTcpServer, args: list[str]) -> str:
    """STOP：取消在途运动（运动外幂等），STOP 自身回 OK。"""
    server._motion_executor.stop()
    return "OK"


# 非运动命令分发表（issue #870）：新命令接入 = 一条表项（handler 直接分发），
# 不再堆 if 分支。handler 统一签名 (服务端, 参数列表) -> 协议串；无参命令忽略
# 参数列表（本层不校验非运动命令参数，协议行为与迁移前一致）。
_SIMPLE_HANDLERS: dict[str, Callable[[SimRobotTcpServer, list[str]], str]] = {
    "GRIP": _handle_grip,
    "RELEASE": _handle_release,
    "LIGHT_ON": _handle_light_on,
    "LIGHT_OFF": _handle_light_off,
    "GETPOSE": _handle_getpose,
    "GET_MOTION_PROFILES": _handle_get_motion_profiles,
    "STOP": _handle_stop,
}


class SimRobotTcpServer:
    """仿真机械臂 TCP 服务端（asyncio，一问一答）。

    start()/close() 或 async with 管理生命周期；port=0 时由系统分配端口，
    start 后经 port 属性读取实际端口。
    """

    def __init__(
        self,
        world: SimWorld,
        host: str = "0.0.0.0",
        port: int = 8888,
        time_scale: float = 1.0,
        *,
        step_hz: float = DEFAULT_STEP_HZ,
        motion_executor: MotionExecutor | None = None,
        on_light_change: Callable[[bool], None] | None = None,
    ) -> None:
        self._world = world
        self._host = host
        self._port = port
        # 运动执行器容纳全部运动语义（五档时长/slerp/碰撞钳制/STOP/串行锁），
        # 本类只是薄 adapter。默认自建（create_robot_server 兼容路径，time_scale/
        # step_hz 由执行器构造校验）；runner 为 #457 面板复用同一实例而显式注入。
        self._motion_executor = (
            motion_executor if motion_executor is not None else MotionExecutor(world, time_scale, step_hz=step_hz)
        )
        # 灯态联动回调（#795 双光源模型「协议为源、渲染为果」）：LIGHT_ON/LIGHT_OFF 写
        # world.toolhead.light_on 后回调注入方（runner 闭包切两个渲染器的腕部光层）。
        # 缺省 None 不联动（渲染器不进 net 层，同 motion_executor 注入先例 #481）。
        self._on_light_change = on_light_change
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    @property
    def port(self) -> int:
        """实际监听端口（start 后可用）。"""
        if self._server is None or not self._server.sockets:
            raise RuntimeError("服务未启动")
        return self._server.sockets[0].getsockname()[1]

    @property
    def light_on(self) -> bool:
        """光源状态（LIGHT_ON/LIGHT_OFF 记录；真值存 ToolHead.light_on，供快照/面板读取）。"""
        return self._world.toolhead.light_on

    async def start(self) -> None:
        """启动监听。"""
        self._server = await asyncio.start_server(self._handle_client, self._host, self._port)
        logger.info(
            "仿真机械臂 TCP 服务监听 %s:%d（time_scale=%g）",
            self._host,
            self.port,
            self._motion_executor.time_scale,
        )

    async def close(self) -> None:
        """停止监听并断开所有客户端连接。"""
        for writer in list(self._writers):
            writer.close()
        self._writers.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def __aenter__(self) -> SimRobotTcpServer:
        await self.start()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # ---------- 连接处理 ----------

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._writers.add(writer)
        peer = writer.get_extra_info("peername")
        logger.debug("客户端接入: %s", peer)
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    break
                line = raw.decode("ascii", errors="replace").rstrip("\r\n")
                response = await self._handle_command(line)
                logger.debug("%s -> %s", line, response)
                writer.write((response + "\n").encode("ascii"))
                await writer.drain()
        except (ConnectionResetError, BrokenPipeError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    # ---------- 命令分发（薄 adapter） ----------

    async def _handle_command(self, line: str) -> str:
        parts = line.strip().split(",")
        cmd = parts[0].strip().upper() if parts and parts[0].strip() else ""
        if not cmd:
            return "ERROR,EMPTY"
        try:
            spec = _MOTION_SPECS.get(cmd)
            if spec is not None:
                target, gear = self._parse_motion(spec, parts[1:])
                outcome = await self._motion_executor.move_to(target, gear)
                return self._motion_outcome_to_response(outcome)
            handler = _SIMPLE_HANDLERS.get(cmd)
            if handler is not None:
                return handler(self, parts[1:])
            return f"ERROR,UNKNOWN_CMD,{cmd}"
        except _CommandError as exc:
            return f"ERROR,{exc}"
        except WorkRadiusExceededError:
            return "ERROR,IK_FAIL"
        except SpringOverCompressionError:
            return "ERROR,SPRING_OVERTRAVEL"

    def _motion_outcome_to_response(self, outcome: MotionOutcome) -> str:
        """把执行器结果映射回协议串（ADR 0019 决策 5：clamped 仍回 OK，永不回错误码）。

        completed/clamped → OK；stopped → ERROR,STOPPED；out_of_radius → ERROR,IK_FAIL。
        超限（穿透/力超 CollisionLimits）只写 sim 内部日志（双方实体/量值/仿真时间），
        不进任何协议响应（措辞与迁移前 net/robot_server 一致）。
        """
        if outcome.status in ("completed", "clamped"):
            if outcome.status == "clamped" and outcome.collision is not None and outcome.collision.over_limit:
                logger.warning(
                    "运动碰撞超限钳制: 双方实体=%s 穿透=%.4fm 法向力=%.1fN 仿真时间=%.3fs",
                    "+".join(outcome.collision.bodies),
                    outcome.collision.max_penetration,
                    outcome.collision.max_force,
                    self._world.physics.sim_time,
                )
            return "OK"
        if outcome.status == "stopped":
            return "ERROR,STOPPED"
        return "ERROR,IK_FAIL"  # out_of_radius

    def _parse_motion(self, spec: _MotionSpec, raw_args: list[str]) -> tuple[RobotPose, str]:
        """解析运动命令为目标位姿 + 挡位；运动命令必须携带挡位字段（末位），无挡位报 BAD_ARGS。

        参数个数/挡位校验在此统一（协议语义，issue #587 定案）；各命令目标位姿
        计算由 spec.parse 纯函数承担（issue #870 命令注册表，内部无命令 if 链）。
        """
        if len(raw_args) != spec.arg_count + 1:
            raise _CommandError("BAD_ARGS")
        try:
            gear = normalize_speed_gear(raw_args[-1])
        except ValueError as exc:
            raise _CommandError("BAD_SPEED_GEAR") from exc
        args = raw_args[:-1]
        current = self._world.toolhead.flange
        target = spec.parse(args, current)
        return target, gear

    # ---------- I/O ----------

    def _notify_light_change(self, light_on: bool) -> None:
        """灯态联动通知（issue #763）：LIGHT_ON/OFF 写 world 后回调注入方。

        缺省未注入时静默不联动（协议行为与迁移前完全一致）；回调异常不吞——
        联动失败即暴露（禁过度兜底）。"""
        if self._on_light_change is not None:
            self._on_light_change(light_on)


def create_robot_server(
    world: SimWorld,
    host: str,
    port: int,
    time_scale: float = 1.0,
    *,
    step_hz: float = DEFAULT_STEP_HZ,
) -> SimRobotTcpServer:
    """构造仿真机械臂 TCP 服务端。世界由调用方构造注入（本服务不建默认世界）。

    time_scale：时间加速因子（默认 1.0 = 真机速度），运动墙钟时长除以它，
    供测试/调试加速；step_hz 为插值步进频率（仿真时间轴）。内部自建运动执行器
    （issue #481）；需要与其他消费者（如 #457 面板）共用同一执行器实例时，
    直接构造 `SimRobotTcpServer(..., motion_executor=executor)`。
    """
    return SimRobotTcpServer(world, host, port, time_scale, step_hz=step_hz)
