"""AUBO 机械臂 TCP 控制客户端（asyncio 原生）。

连接模式：机器人做 TCP 服务端，PC 作为客户端主动连接机械臂。
对应 Lua 脚本 robot_tcp_server.aubo（tcp.server，手册 10.2 节），脚本带断线重等
循环：PC 断开后自动等待重连，无需重启脚本。host 为机械臂 IP（config.robot_host）。

并发模型：
- 命令一问一答，由 asyncio.Lock 串行化（含 STOP，对应"命令间隙停止"语义）。
- 命令 I/O 用 asyncio.shield 保护：调用方协程被取消时，底层收发仍会完成，
  保证 socket 流不会因中途取消而错位（Lua 的响应总能被正确消费）。
- Lua 返回 ERROR,* 时抛 RobotCommandError（IK 失败/参数错误/未知命令），
  不做静默 False——执行失败必须显式上浮，禁止带病继续抓放序列。

继承 TcpLineClient 复用连接/锁/transact/探活；LF 分隔，探活发 GETPOSE 拿 POSE 回执。
"""

from __future__ import annotations

import asyncio

from embodied_agent.logging_utils import logged
from embodied_agent.net.tcp_line_client import TcpLineClient
from embodied_agent.robot.pose import RobotPose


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

    async def _probe_transact(self) -> str:
        """探活走 _send_command（带 shield 与代次校验），整体由基类 probe 封顶 2s。

        复用业务连接与命令锁；离线时锁内惰性重连失败抛 ConnectionError → 基类返回 False。
        """
        return await self._send_command(self._probe_command())

    # ─── 底层收发 ───

    async def _send_command(self, cmd: str) -> str:
        """发送命令（自动追加 LF），等待响应行。

        并发模型：
        - asyncio.Lock 串行化一问一答（含 STOP，"命令间隙停止"语义）。
        - 惰性重连在锁内进行：并发命令不会双重连接。
        - shield 保证取消时底层收发完成；锁持有到事务真正结束才释放，
          后续命令（如 STOP）永远看到一致的 socket 流，不会并发 readline。
        """
        async with self._cmd_lock:
            if self._writer is None or self._reader is None:
                await self._open()  # 锁内惰性重连（失败抛 ConnectionError）
            if self._writer is None or self._reader is None:
                raise ConnectionError("AUBO 未连接")
            task = asyncio.create_task(self._transact(cmd, self._reader, self._writer))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                # 外层被取消：锁继续持有，等 shield 内的事务把响应读完（流保持一致）
                try:
                    await asyncio.shield(task)
                except (OSError, ConnectionError, asyncio.TimeoutError, ValueError):
                    pass
                except asyncio.CancelledError:
                    # 二次取消：放弃等待，关闭连接让孤儿 readline 退出
                    await self._close_conn_if_current(task)
                raise
            except (OSError, ConnectionError, asyncio.TimeoutError, ValueError) as exc:
                await self._close_conn_if_current(task)
                raise ConnectionError(f"AUBO 通信失败: {exc}") from exc

    async def _close_conn_if_current(self, task: asyncio.Task) -> None:
        """仅当当前连接仍是 task 所用连接时才关闭（避免误关重连后的新连接）。"""
        writer = getattr(task, "_conn_writer", None)
        if writer is not None and self._writer is writer:
            await self._close()

    async def _transact(self, cmd: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> str:
        """实际收发：连接对象局部捕获，不受重连影响；记录 writer 供代次校验。"""
        asyncio.current_task()._conn_writer = writer  # type: ignore[attr-defined]
        line = await self._transact_line(cmd)
        return line.rstrip("\r\n")

    async def _send_and_expect_ok(self, cmd: str) -> bool:
        """发送命令，期望返回 OK。ERROR,* 或异常响应抛 RobotCommandError。"""
        resp = await self._send_command(cmd)
        if resp == "OK":
            return True
        raise RobotCommandError(f"AUBO 执行失败: {cmd!r} → {resp!r}")

    # ─── 绝对运动（笛卡尔位姿输入，机器人侧 IK 逆解） ───

    @logged("robot", level="debug")
    async def movej(self, pose: RobotPose) -> bool:
        """关节插值运动到笛卡尔位姿（Lua 侧 get_target_pose 逆解后 move_joint）。"""
        return await self._send_and_expect_ok(f"MOVEJ,{pose.to_command_args()}")

    @logged("robot", level="debug")
    async def movel(self, pose: RobotPose) -> bool:
        """直线插值运动到笛卡尔位姿（Lua 侧 get_target_pose 逆解后 move_line）。"""
        return await self._send_and_expect_ok(f"MOVEL,{pose.to_command_args()}")

    # ─── 相对运动 ───

    @logged("robot", level="debug")
    async def move_rel(self, dx: float, dy: float, dz: float) -> bool:
        """相对当前位置平移（米）。"""
        return await self._send_and_expect_ok(f"MOVE_REL,{dx},{dy},{dz}")

    @logged("robot", level="debug")
    async def rotate_rel(self, droll: float, dpitch: float, dyaw: float) -> bool:
        """相对当前姿态旋转（弧度）。"""
        return await self._send_and_expect_ok(f"ROTATE_REL,{droll},{dpitch},{dyaw}")

    @logged("robot", level="debug")
    async def descend(self, distance: float) -> bool:
        """从当前位置直线下降 N 米。"""
        return await self._send_and_expect_ok(f"DESCEND,{distance}")

    @logged("robot", level="debug")
    async def ascend(self, distance: float) -> bool:
        """从当前位置直线上升 N 米。"""
        return await self._send_and_expect_ok(f"ASCEND,{distance}")

    # ─── 快捷运动 ───

    @logged("robot", level="debug")
    async def go_home(self) -> bool:
        """关节运动回原点（拍照位）。"""
        return await self._send_and_expect_ok("HOME")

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

    @logged("robot", level="debug")
    async def stop(self) -> bool:
        """急停。与其他命令同锁串行：当前命令结束后立即执行（命令间隙停止）。"""
        return await self._send_and_expect_ok("STOP")

    # ─── 热更新 ───

    async def apply_config(self, *, host: str, port: int) -> bool:
        """热更新连接参数。断开当前连接即可，下条命令在锁内惰性重连新地址。"""
        if (host, port) == (self._host, self._port):
            return True
        self._host, self._port = host, port
        await self._close()
        return True
