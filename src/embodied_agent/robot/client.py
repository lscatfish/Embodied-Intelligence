"""AUBO 机械臂 TCP 控制客户端（asyncio 原生）。

支持两种连接模式（由 mode 参数选择）：
- "server"（默认）：PC 作为 TCP 服务端监听，AUBO Lua 脚本作为客户端主动连接。
  对应 Lua 脚本 command_server.aubo（tcp.client，手册 10.3 节）。
  accept 循环：Lua 断线后自动回到监听状态等待重连，无需重启 serve。
- "client"：PC 作为 TCP 客户端主动连接作为服务端的 AUBO。
  对应 Lua 脚本 command_server_listen.aubo（tcp.server，手册 10.2 节）。
  此模式下 host 为机械臂的 IP（即 config.robot_host）。

并发模型：
- 命令一问一答，由 asyncio.Lock 串行化（含 STOP，对应"命令间隙停止"语义）。
- 命令 I/O 用 asyncio.shield 保护：调用方协程被取消时，底层收发仍会完成，
  保证 socket 流不会因中途取消而错位（Lua 的响应总能被正确消费）。
"""

from __future__ import annotations

import asyncio

from embodied_agent.logging_utils import logged
from embodied_agent.robot.pose import RobotPose


class RobotClient:
    """AUBO 机械臂 TCP 控制客户端（全异步）。

    每个方法 = 一个原子命令，发送后等待响应。
    """

    def __init__(self, host: str = "0.0.0.0", port: int = 8888, timeout: float = 30.0,
                 mode: str = "server", logger=None):
        if mode not in ("server", "client"):
            raise ValueError(f"mode 必须是 'server' 或 'client'，收到 {mode!r}")
        self._host = host
        self._port = port
        self._timeout = timeout
        self._mode = mode
        self._server: asyncio.AbstractServer | None = None
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._cmd_lock = asyncio.Lock()
        self._logger = logger  # AgentLogger | None（None 时 @logged 零开销透传）

    # ─── 连接管理 ───

    async def establish(self) -> None:
        """根据 mode 建立连接。server 模式启动 accept 循环（常驻，断线自动重等）。

        此方法立即返回：server 模式下 accept 在后台任务中进行，
        is_connected 在 Lua 连入后变 True；client 模式则同步完成首次连接。
        """
        if self._mode == "server":
            if self._server is None:
                self._server = await asyncio.start_server(self._on_lua_connected, self._host, self._port)
        else:
            await self._connect_to_robot()

    async def _on_lua_connected(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """server 模式：Lua 连入回调。新连接替换旧连接。"""
        await self._close_conn()
        self._reader = reader
        self._writer = writer

    async def _connect_to_robot(self) -> None:
        """client 模式：主动连接机械臂。失败抛 ConnectionError。"""
        if self._writer is not None:
            return
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port), timeout=self._timeout
            )
        except (OSError, asyncio.TimeoutError) as exc:
            raise ConnectionError(f"无法连接 AUBO {self._host}:{self._port}: {exc}") from exc

    async def disconnect(self) -> None:
        """断开连接并关闭服务端。"""
        await self._close_conn()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    async def _close_conn(self) -> None:
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except (OSError, ConnectionError):
                pass
        self._reader = None
        self._writer = None

    @property
    def is_connected(self) -> bool:
        """AUBO 是否已连接。"""
        return self._writer is not None

    # ─── 底层收发 ───

    async def _send_command(self, cmd: str) -> str:
        """发送命令（自动追加 LF），等待响应行。串行化 + shield 保护流一致性。"""
        if self._writer is None or self._reader is None:
            raise ConnectionError("AUBO 未连接")
        async with self._cmd_lock:
            try:
                return await asyncio.shield(self._transact(cmd))
            except (OSError, ConnectionError, asyncio.TimeoutError) as exc:
                await self._close_conn()
                raise ConnectionError(f"AUBO 通信失败: {exc}") from exc

    async def _transact(self, cmd: str) -> str:
        """实际收发：写一行，读一行（带超时）。"""
        assert self._writer is not None and self._reader is not None
        self._writer.write((cmd + "\n").encode("ascii"))
        await self._writer.drain()
        line = await asyncio.wait_for(self._reader.readline(), timeout=self._timeout)
        if not line:
            raise ConnectionError("AUBO 断开连接")
        return line.decode("ascii", errors="replace").rstrip("\r\n")

    async def _send_and_expect_ok(self, cmd: str) -> bool:
        """发送命令，期望返回 OK。"""
        resp = await self._send_command(cmd)
        return resp == "OK"

    # ─── 绝对运动 ───

    @logged("robot", level="debug")
    async def move_joint(self, x: float, y: float, z: float, qw: float, qx: float, qy: float, qz: float) -> bool:
        """关节运动到绝对位姿。"""
        return await self._send_and_expect_ok(f"MOVEJ,{x},{y},{z},{qw},{qx},{qy},{qz}")

    @logged("robot", level="debug")
    async def move_line(self, x: float, y: float, z: float, qw: float, qx: float, qy: float, qz: float) -> bool:
        """直线运动到绝对位姿。"""
        return await self._send_and_expect_ok(f"MOVEL,{x},{y},{z},{qw},{qx},{qy},{qz}")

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
        """获取当前末端位姿。"""
        resp = await self._send_command("GETPOSE")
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
