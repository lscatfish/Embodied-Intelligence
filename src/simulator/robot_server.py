"""仿真机械臂 TCP 服务端（全真 AUBO 协议，issue #405）。

与 src/embodied_agent/robot/client.py 的 RobotClient 全协议兼容：LF 分隔 ASCII、
一问一答、支持全部命令（MOVEJ/MOVEL/MOVE_REL/ROTATE_REL/DESCEND/ASCEND/GRIP/
RELEASE/LIGHT_ON/LIGHT_OFF/GETPOSE/GET_MOTION_PROFILES/STOP）。

与 tools/aubo_smoke_server 的差异：那是离线联调替身（瞬时跳变）；本服务是
真时长 + 真物理的仿真——运动时长按五档速度表解算（线距离/末端速度 与
姿态变化/关节速度 取大者），运动期间以约 20Hz 步进把插值位姿（位置线性 +
四元数 slerp）写入 SimWorld.move_flange，**到位才回 OK**；GRIP/RELEASE 走
SimWorld 的几何判定与弹簧语义；工作半径校验复用 SimWorld（越界回 ERROR,IK_FAIL）。

关键语义：

- time_scale（构造参数，默认 1.0 = 真机速度）：时间加速因子，运动时长除以它，
  供测试/调试加速；不影响距离/速度表语义，只压缩墙钟时长。
- 插值：位置线性；姿态 slerp（最短路径）。transform/ 与 robot_protocol.pose 均无
  现成四元数球面插值，本模块写最小实现（见 _slerp 注释）。
- **碰撞钳制（issue #444 票 06）**：运动插值每步写入 move_flange 后调
  SimWorld.check_motion_collision 判定引擎接触——发生碰撞（吸盘/被吸方块 vs
  方块/板/台面的非预期穿透；正常轴向下探被方块顶住/放置块底触板由弹簧吸收豁免）
  则回退到碰撞前最后无穿透位姿并**按到位语义回 OK**（协议零改动、永不回错误码，
  ADR 0019 决策 5）；超限（穿透/力超 simulator.yaml `collision` 节阈值）只写 sim
  内部日志（双方实体/量值/仿真时间），不进任何协议响应。
- STOP：取消在途运动——在途 move 回 ERROR,STOPPED，STOP 自身回 OK；运动外
  STOP 幂等回 OK。
- 幂等（真机盲发语义）：GRIP 已持有回 OK；GRIP 未吸到回 OK（吸没吸到由视觉
  复测暴露）；RELEASE 空吸盘回 OK（RobotClient.release() 双发兜底，第二次必须 OK）。
- 错误映射：WorkRadiusExceededError → ERROR,IK_FAIL；SpringOverCompressionError
  → ERROR,SPRING_OVERTRAVEL（**协议保留字段，引擎时代不再触发**：旧解析弹簧的
  过压缩异常已由引擎弹簧滑块行程限位承担，弹簧压满纳入碰撞钳制截停回 OK，见
  devlog 票 06 定性；异常类保留仅供防御捕获）；参数解析失败 → ERROR,BAD_ARGS；
  非法挡位 → ERROR,BAD_SPEED_GEAR；未知命令 → ERROR,UNKNOWN_CMD,<cmd>。
- MOVEJ/MOVEL 在仿真中不区分关节/直线轨迹（轨迹本身是仿真量），统一走同一
  插值通道；差异只在真机轨迹形状，对协议与时长语义无影响。

并发模型：多客户端各自一问一答；运动命令由锁串行化（后到者排队），STOP 经
共享事件打断在途运动，不需要任务取消。
"""

from __future__ import annotations

import asyncio
import logging
import math

from robot_protocol.pose import RobotPose, rpy_to_quaternion
from robot_protocol.speed import normalize_speed_gear
from simulator.errors import (
    EmptyGripperError,
    GripperBusyError,
    SpringOverCompressionError,
    WorkRadiusExceededError,
)
from simulator.world import WORK_RADIUS, SimWorld

logger = logging.getLogger(__name__)

# 五档运动档案：(挡位, 关节速度, 关节加速度, 末端速度, 末端加速度)，数值沿用冒烟服务
_MOTION_PROFILES: tuple[tuple[str, float, float, float, float], ...] = (
    ("VERY_SLOW", 0.05, 0.075, 0.025, 0.05),
    ("SLOW", 0.10, 0.15, 0.05, 0.10),
    ("MEDIUM", 0.20, 0.30, 0.10, 0.20),
    ("FAST", 0.40, 0.60, 0.20, 0.40),
    ("VERY_FAST", 0.80, 1.20, 0.40, 0.80),
)
_PROFILE_BY_GEAR = {name: (joint_v, joint_a, end_v, end_a) for name, joint_v, joint_a, end_v, end_a in _MOTION_PROFILES}

_MOTION_ARG_COUNTS = {
    "MOVEJ": 7,
    "MOVEL": 7,
    "MOVE_REL": 3,
    "ROTATE_REL": 3,
    "DESCEND": 1,
    "ASCEND": 1,
}

# 插值步进频率（仿真时间轴，Hz）：步进数 = ceil(仿真时长 × step_hz)
_DEFAULT_STEP_HZ = 20.0


class _CommandError(Exception):
    """命令解析/参数错误，消息即 ERROR 响应的原因字段（如 BAD_ARGS）。"""


class _MotionStoppedError(Exception):
    """在途运动被 STOP 取消。"""


def _normalize_quaternion(q: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """归一化四元数；零四元数非法（BAD_ARGS）。"""
    norm = math.sqrt(sum(c * c for c in q))
    if norm < 1e-12:
        raise _CommandError("BAD_ARGS")
    return (q[0] / norm, q[1] / norm, q[2] / norm, q[3] / norm)


def _slerp(
    q0: tuple[float, float, float, float], q1: tuple[float, float, float, float], t: float
) -> tuple[float, float, float, float]:
    """四元数球面线性插值（最短路径）。

    transform/ 与 robot_protocol.pose 均无现成 slerp，此处为最小实现：点积为负时翻转
    q1 取最短弧；近乎同向（sinθ→0）退化为线性插值后归一化，避免数值爆炸。
    输入必须已归一化；t∈[0,1]，端点直接返回原值保证到位精确。
    """
    if t <= 0.0:
        return q0
    if t >= 1.0:
        return q1
    dot = sum(a * b for a, b in zip(q0, q1, strict=True))
    if dot < 0.0:
        q1 = (-q1[0], -q1[1], -q1[2], -q1[3])
        dot = -dot
    if dot > 0.9995:
        return _normalize_quaternion(tuple(a + t * (b - a) for a, b in zip(q0, q1, strict=True)))
    theta = math.acos(min(dot, 1.0))
    sin_theta = math.sin(theta)
    wa = math.sin((1.0 - t) * theta) / sin_theta
    wb = math.sin(t * theta) / sin_theta
    return (wa * q0[0] + wb * q1[0], wa * q0[1] + wb * q1[1], wa * q0[2] + wb * q1[2], wa * q0[3] + wb * q1[3])


def _quaternion_angle(q0: tuple[float, float, float, float], q1: tuple[float, float, float, float]) -> float:
    """两单位四元数间的旋转夹角（弧度，最短路径）。"""
    dot = abs(sum(a * b for a, b in zip(q0, q1, strict=True)))
    return 2.0 * math.acos(min(dot, 1.0))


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
        step_hz: float = _DEFAULT_STEP_HZ,
    ) -> None:
        if time_scale <= 0:
            raise ValueError(f"time_scale 必须为正: {time_scale}")
        if step_hz <= 0:
            raise ValueError(f"step_hz 必须为正: {step_hz}")
        self._world = world
        self._host = host
        self._port = port
        self._time_scale = time_scale
        self._step_hz = step_hz
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()
        # 运动串行化锁与 STOP 事件：运动命令排队执行，STOP 打断在途那一个
        self._motion_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()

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
        logger.info("仿真机械臂 TCP 服务监听 %s:%d（time_scale=%g）", self._host, self.port, self._time_scale)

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

    # ---------- 命令分发 ----------

    async def _handle_command(self, line: str) -> str:
        parts = line.strip().split(",")
        cmd = parts[0].strip().upper() if parts and parts[0].strip() else ""
        if not cmd:
            return "ERROR,EMPTY"
        try:
            if cmd in _MOTION_ARG_COUNTS:
                target, gear = self._parse_motion(cmd, parts[1:])
                return await self._run_motion(target, gear)
            if cmd == "GETPOSE":
                # 运动中返回当前插值位姿（世界里的法兰即真值）
                return "POSE," + self._world.toolhead.flange.to_command_args()
            if cmd == "GET_MOTION_PROFILES":
                fields = ["MOTION_PROFILES"]
                for profile in _MOTION_PROFILES:
                    fields.extend(str(value) for value in profile)
                return ",".join(fields)
            if cmd == "GRIP":
                return self._grip()
            if cmd == "RELEASE":
                return self._release()
            if cmd == "LIGHT_ON":
                self._world.toolhead.light_on = True
                return "OK"
            if cmd == "LIGHT_OFF":
                self._world.toolhead.light_on = False
                return "OK"
            if cmd == "STOP":
                self._stop_event.set()
                return "OK"
            return f"ERROR,UNKNOWN_CMD,{cmd}"
        except _CommandError as exc:
            return f"ERROR,{exc}"
        except WorkRadiusExceededError:
            return "ERROR,IK_FAIL"
        except SpringOverCompressionError:
            return "ERROR,SPRING_OVERTRAVEL"

    def _parse_motion(self, cmd: str, raw_args: list[str]) -> tuple[RobotPose, str]:
        """解析运动命令为目标位姿 + 挡位；旧格式（无挡位字段）默认 MEDIUM。"""
        expected = _MOTION_ARG_COUNTS[cmd]
        if len(raw_args) == expected:
            gear = "MEDIUM"
            args = raw_args
        elif len(raw_args) == expected + 1:
            try:
                gear = normalize_speed_gear(raw_args[-1])
            except ValueError as exc:
                raise _CommandError("BAD_SPEED_GEAR") from exc
            args = raw_args[:-1]
        else:
            raise _CommandError("BAD_ARGS")
        try:
            values = [float(v) for v in args]
        except ValueError as exc:
            raise _CommandError("BAD_ARGS") from exc

        current = self._world.toolhead.flange
        if cmd in ("MOVEJ", "MOVEL"):
            qw, qx, qy, qz = _normalize_quaternion((values[3], values[4], values[5], values[6]))
            target = RobotPose(x=values[0], y=values[1], z=values[2], qw=qw, qx=qx, qy=qy, qz=qz)
        elif cmd == "MOVE_REL":
            target = RobotPose(
                x=current.x + values[0],
                y=current.y + values[1],
                z=current.z + values[2],
                qw=current.qw,
                qx=current.qx,
                qy=current.qy,
                qz=current.qz,
            )
        elif cmd == "ROTATE_REL":
            # RPY 增量叠加，Z-Y-X 序（docs/design/coordinate-system.md §1）
            qw, qx, qy, qz = rpy_to_quaternion(current.rx + values[0], current.ry + values[1], current.rz + values[2])
            target = RobotPose(x=current.x, y=current.y, z=current.z, qw=qw, qx=qx, qy=qy, qz=qz)
        elif cmd == "DESCEND":
            target = RobotPose(
                x=current.x,
                y=current.y,
                z=current.z - values[0],
                qw=current.qw,
                qx=current.qx,
                qy=current.qy,
                qz=current.qz,
            )
        else:  # ASCEND
            target = RobotPose(
                x=current.x,
                y=current.y,
                z=current.z + values[0],
                qw=current.qw,
                qx=current.qx,
                qy=current.qy,
                qz=current.qz,
            )
        return target, gear

    # ---------- 运动执行 ----------

    async def _run_motion(self, target: RobotPose, gear: str) -> str:
        """插值运动到目标位姿，到位回 OK；STOP 打断回 ERROR,STOPPED。

        碰撞钳制（issue #444 票 06）：每步插值写入 move_flange 后调
        SimWorld.check_motion_collision 判定非预期接触。发生碰撞则回退到**碰撞前
        最后无穿透位姿**（上一步已提交且通过判定的插值位姿 = 截停点）并按到位
        语义回 OK——协议零改动、永不回错误码（ADR 0019 决策 5）；超限（穿透/力
        超阈值）只写 sim 内部日志。正常轴向下探（弹簧行程内）由豁免不触发钳制。
        """
        # 工作半径预检：越界应在启动运动前失败（真机 IK_FAIL 不动机械臂）；
        # 直线插值路径在半径球内是凸的，端点合法即全程合法，最终校验仍以
        # SimWorld.move_flange 为准（每步都过它的校验）
        if math.sqrt(target.x**2 + target.y**2 + target.z**2) > WORK_RADIUS:
            return "ERROR,IK_FAIL"
        async with self._motion_lock:
            self._stop_event.clear()
            start = self._world.toolhead.flange
            joint_velocity, _, end_velocity, _ = _PROFILE_BY_GEAR[gear]
            distance = math.dist((start.x, start.y, start.z), (target.x, target.y, target.z))
            angle = _quaternion_angle(_normalize_quaternion(start.quaternion), target.quaternion)
            # 时长模型：线距离/末端速度 与 姿态变化/关节速度 取大者；time_scale 只压缩墙钟
            sim_duration = max(distance / end_velocity, angle / joint_velocity)
            wall_duration = sim_duration / self._time_scale
            steps = max(1, math.ceil(sim_duration * self._step_hz))
            step_wall = wall_duration / steps
            q0 = _normalize_quaternion(start.quaternion)
            q1 = target.quaternion
            # 碰撞前最后无穿透位姿（截停回退目标）：每步通过钳制判定后更新
            prev_pose = start
            try:
                for i in range(1, steps + 1):
                    if self._stop_event.is_set():
                        raise _MotionStoppedError
                    if i < steps and step_wall > 0:
                        # 用事件等待代替 sleep：STOP 立即唤醒，不用等满一个步进
                        try:
                            await asyncio.wait_for(self._stop_event.wait(), timeout=step_wall)
                        except TimeoutError:
                            pass
                        else:
                            raise _MotionStoppedError
                    t = i / steps
                    qw, qx, qy, qz = _slerp(q0, q1, t)
                    pose = RobotPose(
                        x=start.x + (target.x - start.x) * t,
                        y=start.y + (target.y - start.y) * t,
                        z=start.z + (target.z - start.z) * t,
                        qw=qw,
                        qx=qx,
                        qy=qy,
                        qz=qz,
                    )
                    self._world.move_flange(pose)
                    collision = self._world.check_motion_collision()
                    if collision is not None:
                        # 钳制截停：回退到碰撞前最后无穿透位姿，按到位语义回 OK
                        self._world.move_flange(prev_pose)
                        if collision.over_limit:
                            logger.warning(
                                "运动碰撞超限钳制: 双方实体=%s 穿透=%.4fm 法向力=%.1fN 仿真时间=%.3fs",
                                "+".join(collision.bodies),
                                collision.max_penetration,
                                collision.max_force,
                                self._world.physics.sim_time,
                            )
                        return "OK"
                    prev_pose = pose
            except _MotionStoppedError:
                return "ERROR,STOPPED"
            return "OK"

    # ---------- I/O ----------

    def _grip(self) -> str:
        """吸取：幂等回 OK。未吸到（None）也是 OK——真机盲发语义，吸没吸到由视觉复测暴露。"""
        try:
            self._world.grip()
        except GripperBusyError:
            pass  # 已持有再吸：幂等 OK
        return "OK"

    def _release(self) -> str:
        """释放：幂等回 OK（RobotClient.release() 双发兜底，空吸盘的第二次必须 OK）。"""
        try:
            self._world.release()
        except EmptyGripperError:
            pass  # 空吸盘释放：幂等 OK
        return "OK"


def create_robot_server(
    world: SimWorld,
    host: str,
    port: int,
    time_scale: float = 1.0,
    *,
    step_hz: float = _DEFAULT_STEP_HZ,
) -> SimRobotTcpServer:
    """构造仿真机械臂 TCP 服务端。世界由调用方构造注入（本服务不建默认世界）。

    time_scale：时间加速因子（默认 1.0 = 真机速度），运动墙钟时长除以它，
    供测试/调试加速；step_hz 为插值步进频率（仿真时间轴）。
    """
    return SimRobotTcpServer(world, host, port, time_scale, step_hz=step_hz)
