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

from embodied_agent.logging_utils import logged
from embodied_agent.net.tcp_line_client import TcpLineClient
from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.speed import SpeedGear, normalize_speed_gear


class RobotCommandError(RuntimeError):
    """Lua 返回 ERROR,* 或异常响应（IK 失败/参数错误/未知命令）。"""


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

    # ─── 绝对运动（笛卡尔位姿输入，机器人侧 IK 逆解） ───

    @logged("robot", level="debug")
    async def movej(self, pose: RobotPose, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """关节插值运动到笛卡尔位姿（Lua 侧 get_target_pose 逆解后 move_joint）。"""
        gear = normalize_speed_gear(speed_gear)
        return await self._send_and_expect_ok(f"MOVEJ,{pose.to_command_args()},{gear}")

    @logged("robot", level="debug")
    async def movel(self, pose: RobotPose, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """直线插值运动到笛卡尔位姿（Lua 侧 get_target_pose 逆解后 move_line）。"""
        gear = normalize_speed_gear(speed_gear)
        return await self._send_and_expect_ok(f"MOVEL,{pose.to_command_args()},{gear}")

    # ─── 相对运动 ───

    @logged("robot", level="debug")
    async def move_rel(
        self, dx: float, dy: float, dz: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM
    ) -> bool:
        """相对当前位置平移（米）。"""
        gear = normalize_speed_gear(speed_gear)
        return await self._send_and_expect_ok(f"MOVE_REL,{dx},{dy},{dz},{gear}")

    @logged("robot", level="debug")
    async def rotate_rel(
        self, droll: float, dpitch: float, dyaw: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM
    ) -> bool:
        """相对当前姿态旋转（弧度）。"""
        gear = normalize_speed_gear(speed_gear)
        return await self._send_and_expect_ok(f"ROTATE_REL,{droll},{dpitch},{dyaw},{gear}")

    @logged("robot", level="debug")
    async def descend(self, distance: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """从当前位置直线下降 N 米。"""
        gear = normalize_speed_gear(speed_gear)
        return await self._send_and_expect_ok(f"DESCEND,{distance},{gear}")

    @logged("robot", level="debug")
    async def ascend(self, distance: float, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """从当前位置直线上升 N 米。"""
        gear = normalize_speed_gear(speed_gear)
        return await self._send_and_expect_ok(f"ASCEND,{distance},{gear}")

    # ─── 快捷运动 ───

    @logged("robot", level="debug")
    async def go_home(self, speed_gear: SpeedGear | str = SpeedGear.MEDIUM) -> bool:
        """关节运动回原点（拍照位）。"""
        gear = normalize_speed_gear(speed_gear)
        return await self._send_and_expect_ok(f"HOME,{gear}")

    # ─── I/O 控制 ───

    @logged("robot", level="debug")
    async def grip(self) -> bool:
        """吸盘吸取。"""
        return await self._send_and_expect_ok("GRIP")

    @logged("robot", level="debug")
    async def release(self) -> bool:
        """吸盘释放。"""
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

    # ─── 控制 ───

    @logged("robot", level="debug")
    async def set_speed(self, speed: float) -> bool:
        """设置末端速度 (m/s)。"""
        return await self._send_and_expect_ok(f"SPEED,{speed}")

    # ─── 热更新 ───

    async def apply_config(self, *, host: str, port: int) -> bool:
        """热更新连接参数。断开当前连接即可，下条命令在锁内惰性重连新地址。"""
        if (host, port) == (self._host, self._port):
            return True
        self._host, self._port = host, port
        await self._close()
        return True
