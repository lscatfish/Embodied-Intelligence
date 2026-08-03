"""AUBO 机械臂 TCP 控制客户端（asyncio 原生）。

连接模式：机器人做 TCP 服务端，PC 作为客户端主动连接机械臂。
对应 Lua 脚本 robot_tcp_server.aubo（tcp.server，手册 10.2 节），脚本带断线重等
循环：PC 断开后自动等待重连，无需重启脚本。host 为机械臂 IP（config.robot_host）。

并发模型：
- 命令一问一答，由 asyncio.Lock 串行化。
- 命令 I/O 用 asyncio.shield 保护：调用方协程被取消时，底层收发仍会完成，
  保证 socket 流不会因中途取消而错位（Lua 的响应总能被正确消费）。
- Lua 返回 ERROR,* 时抛 RobotCommandError（IK 失败/参数错误/未知命令），
  不做静默 False——执行失败必须显式上浮，禁止带病继续抓放序列。

继承 TcpLineClient：连接/锁/_send_locked 收发模板/探活；LF 分隔，探活发 GETPOSE，_parse_response 剥离行尾。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from math import isfinite

from embodied_agent.logging_utils import logged
from embodied_agent.net.tcp_line_client import TcpLineClient
from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.speed import SpeedGear, normalize_speed_gear

# RELEASE 双发间隔（秒）：指令层与物理层之间偶发丢失/未生效的兜底间隔（issue #207）
_RELEASE_DOUBLE_SEND_INTERVAL_S = 0.3
_MOTION_PROFILE_ORDER = tuple(gear.value for gear in SpeedGear)


class RobotCommandError(RuntimeError):
    """Lua 返回 ERROR,* 或异常响应（IK 失败/参数错误/未知命令）。"""


@dataclass(frozen=True)
class MotionProfileParameters:
    """Lua 中一个运动档案的四项只读物理参数。"""

    joint_velocity: float
    joint_acceleration: float
    end_velocity: float
    end_acceleration: float


class RobotClient(TcpLineClient):
    """AUBO 机械臂 TCP 控制客户端（全异步）。

    每个方法 = 一个原子命令，发送后等待响应。
    """

    _DELIMITER = b"\n"

    def __init__(self, host: str = "0.0.0.0", port: int = 8888, timeout: float = 30.0, logger=None):
        super().__init__(host, port, timeout=timeout, logger=logger)

    # ─── 连接管理 ───

    async def establish(self) -> bool:
        """建立连接，返回是否已连接。

        同步完成首次连接；失败返回 False 不抛——与 VmClient.connect 一致的软失败
        语义（视觉/语音连不上都不影响启动），后续命令锁内惰性重连。
        """
        try:
            await self._open()
            return True
        except ConnectionError:
            return False

    # ─── 探活（复用业务连接：GETPOSE → POSE 回执，只读无运动副作用） ───

    def _probe_command(self) -> str:
        return "GETPOSE"

    def _probe_ok(self, resp: str) -> bool:
        return resp.startswith("POSE")

    # ─── 底层收发 ───

    async def _send_command(self, cmd: str) -> str:
        """发送命令（自动追加 LF），等待响应行。shield/锁/惰性重连/代次校验由基类 _send_locked 提供。"""
        return await self._send_locked(cmd)

    def _parse_response(self, line: str) -> str:
        """剥离行尾 CR/LF（AUBO 响应 LF 终止，_transact_line 返回含分隔符的行）。"""
        return line.rstrip("\r\n")

    async def _send_and_expect_ok(self, cmd: str) -> bool:
        """发送命令，期望返回 OK。ERROR,* 或异常响应抛 RobotCommandError。"""
        resp = await self._send_command(cmd)
        if resp == "OK":
            return True
        raise RobotCommandError(f"AUBO 执行失败: {cmd!r} → {resp!r}")

    async def _send_motion(self, args: str, speed_gear: SpeedGear | str) -> bool:
        """运动命令统一出口：参数串 + 末尾挡位字段（规范化后），期望 OK。"""
        gear = normalize_speed_gear(speed_gear)
        return await self._send_and_expect_ok(f"{args},{gear}")

    # ─── 绝对运动（笛卡尔位姿输入，机器人侧 IK 逆解） ───

    @logged("robot", level="debug")
    async def movej(self, pose: RobotPose, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """关节插值运动到笛卡尔位姿（Lua 侧 get_target_pose 逆解后 move_joint）。"""
        return await self._send_motion(f"MOVEJ,{pose.to_command_args()}", speed_gear)

    @logged("robot", level="debug")
    async def movel(self, pose: RobotPose, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """直线插值运动到笛卡尔位姿（Lua 侧 get_target_pose 逆解后 move_line）。"""
        return await self._send_motion(f"MOVEL,{pose.to_command_args()}", speed_gear)

    # ─── 相对运动 ───

    @logged("robot", level="debug")
    async def move_rel(self, dx: float, dy: float, dz: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """相对当前位置平移（米）。"""
        return await self._send_motion(f"MOVE_REL,{dx},{dy},{dz}", speed_gear)

    @logged("robot", level="debug")
    async def rotate_rel(
        self, droll: float, dpitch: float, dyaw: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM
    ) -> bool:
        """相对当前姿态旋转（弧度）。"""
        return await self._send_motion(f"ROTATE_REL,{droll},{dpitch},{dyaw}", speed_gear)

    @logged("robot", level="debug")
    async def descend(self, distance: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """从当前位置直线下降 N 米。"""
        return await self._send_motion(f"DESCEND,{distance}", speed_gear)

    @logged("robot", level="debug")
    async def ascend(self, distance: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """从当前位置直线上升 N 米。"""
        return await self._send_motion(f"ASCEND,{distance}", speed_gear)

    # ─── I/O 控制 ───

    @logged("robot", level="debug")
    async def grip(self) -> bool:
        """吸盘吸取。"""
        return await self._send_and_expect_ok("GRIP")

    @logged("robot", level="debug")
    async def release(self) -> bool:
        """吸盘释放：连发两次 RELEASE 兜底（issue #207），间隔 ~0.3s，各自独立等 OK。

        双发原因：吸盘控制链路全程"盲发"——Lua 侧 set_robot_io_status 写 IO 后
        sleep 0.5s 直接回 OK，无回读校验，指令层 OK ≠ 物理层已释放（2026-08-02 实测：
        指令层回 OK 但吸盘物理保持吸附约 5 分钟，同轮前 4 次释放均成功，属间歇性
        丢包/未执行）。连发两次防中间环节偶发丢失/未生效，重复释放幂等无害。
        Lua 侧写 IO 后回读校验的硬化是后续另一张票，本方法不改 Lua。

        语义（与既有单发调用方兼容）：两次均 best-effort——第一次失败
        （RobotCommandError/ConnectionError）仍补发第二次；任一次指令层 OK 即返回
        True（第二次失败不推翻第一次已确认的状态）；两次都失败才抛异常，抛第二次的
        异常，类型与单发一致（RobotCommandError 或 ConnectionError）。
        """
        first_exc: RobotCommandError | ConnectionError | None = None
        try:
            await self._send_and_expect_ok("RELEASE")
        except (RobotCommandError, ConnectionError) as exc:
            first_exc = exc  # 第一次失败不早退：间隔后仍补发第二次
        await asyncio.sleep(_RELEASE_DOUBLE_SEND_INTERVAL_S)
        if first_exc is None:
            try:
                await self._send_and_expect_ok("RELEASE")
            except (RobotCommandError, ConnectionError):
                pass  # 第二次兜底失败：第一次已指令层确认，维持返回 True
            return True
        # 第一次已失败：第二次是最后确认机会，失败原样上抛（异常类型与单发一致）
        return await self._send_and_expect_ok("RELEASE")

    @logged("robot", level="debug")
    async def light_on(self) -> bool:
        """开启光源。"""
        return await self._send_and_expect_ok("LIGHT_ON")

    @logged("robot", level="debug")
    async def light_off(self) -> bool:
        """关闭光源。"""
        return await self._send_and_expect_ok("LIGHT_OFF")

    # ─── 查询 ───

    @logged("robot", level="debug")
    async def get_pose(self) -> RobotPose:
        """获取当前末端位姿。ERROR 响应抛 RobotCommandError（与命令方法一致，不静默）。"""
        resp = await self._send_command("GETPOSE")
        if resp.startswith("ERROR"):
            raise RobotCommandError(f"AUBO 查询失败: GETPOSE → {resp!r}")
        return RobotPose.from_command_string(resp)

    @logged("robot", level="debug")
    async def get_motion_profiles(self) -> dict[str, MotionProfileParameters]:
        """读取 Lua 固定的五档四参数；异常或不完整响应立即报错。"""
        resp = await self._send_command("GET_MOTION_PROFILES")
        fields = resp.split(",")
        if len(fields) != 1 + len(_MOTION_PROFILE_ORDER) * 5 or fields[0] != "MOTION_PROFILES":
            raise RobotCommandError(f"运动档案响应无效: {resp!r}")

        profiles: dict[str, MotionProfileParameters] = {}
        try:
            for index, expected_name in enumerate(_MOTION_PROFILE_ORDER):
                offset = 1 + index * 5
                name = fields[offset]
                values = tuple(float(value) for value in fields[offset + 1 : offset + 5])
                if name != expected_name or not all(isfinite(value) and value > 0 for value in values):
                    raise ValueError
                profiles[name] = MotionProfileParameters(*values)
        except (TypeError, ValueError) as exc:
            raise RobotCommandError(f"运动档案响应无效: {resp!r}") from exc
        return profiles

    # ─── 热更新 ───

    async def apply_config(self, *, host: str, port: int) -> bool:
        """热更新连接参数。断开当前连接即可，下条命令在锁内惰性重连新地址。

        换地址时清除连接冷却：新地址不背旧地址的离线冷却，允许立即重连。
        """
        if (host, port) == (self._host, self._port):
            return True
        self._host, self._port = host, port
        self._clear_cooldown()
        await self._close()
        return True
