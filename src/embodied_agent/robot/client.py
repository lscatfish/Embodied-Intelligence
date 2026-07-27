"""AUBO 机械臂 TCP 控制客户端（asyncio 原生）。

支持连接模式（机器人做 TCP 服务端）：
- "client"（默认，现役）：PC 作为 TCP 客户端主动连接机械臂。
  对应 Lua 脚本 robot_tcp_server.aubo（tcp.server，手册 10.2 节），
  脚本带断线重等循环：PC 断开后自动等待重连，无需重启脚本。
  此模式下 host 为机械臂的 IP（即 config.robot_host）。
- "server"（备用，无对应现役 Lua 脚本）：PC 作为 TCP 服务端监听，
  等 Lua 以 tcp.client 主动连入（手册 10.3 节）。

并发模型：
- 命令一问一答，由 asyncio.Lock 串行化（含 STOP，对应"命令间隙停止"语义）。
- 命令 I/O 用 asyncio.shield 保护：调用方协程被取消时，底层收发仍会完成，
  保证 socket 流不会因中途取消而错位（Lua 的响应总能被正确消费）。
- Lua 返回 ERROR,* 时抛 RobotCommandError（IK 失败/参数错误/未知命令），
  不做静默 False——执行失败必须显式上浮，禁止带病继续抓放序列。
"""

from __future__ import annotations

import asyncio

from embodied_agent.logging_utils import logged
from embodied_agent.robot.pose import RobotPose

# 探活独立短连接超时（秒）：必须远短于业务超时（30s），状态条轮询才不会卡住业务
_PROBE_TIMEOUT_S = 2.0


class RobotCommandError(RuntimeError):
    """Lua 返回 ERROR,* 或异常响应（IK 失败/参数错误/未知命令）。"""


class RobotClient:
    """AUBO 机械臂 TCP 控制客户端（全异步）。

    每个方法 = 一个原子命令，发送后等待响应。
    """

    def __init__(
        self, host: str = "0.0.0.0", port: int = 8888, timeout: float = 30.0, mode: str = "client", logger=None
    ):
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

    async def establish(self) -> bool:
        """根据 mode 建立连接，返回是否已连接。

        server 模式：启动 accept 循环即返回 True（后台常驻，Lua 断线自动重等，
        is_connected 在 Lua 连入后变 True）。
        client 模式：同步完成首次连接；失败返回 False 不抛——与 VmClient.connect
        一致的软失败语义（视觉/语音连不上都不影响启动），后续命令锁内惰性重连。
        """
        if self._mode == "server":
            if self._server is None:
                self._server = await asyncio.start_server(self._on_lua_connected, self._host, self._port)
            return True
        try:
            await self._connect_to_robot()
            return True
        except ConnectionError:
            return False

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

    async def apply_config(self, *, host: str, port: int) -> bool:
        """热更新连接参数。返回是否已应用（server 模式涉及 accept 循环，需重启，返回 False）。

        client 模式：断开当前连接即可，下条命令在锁内惰性重连新地址。
        """
        if self._mode == "server":
            return False
        if (host, port) == (self._host, self._port):
            return True
        self._host, self._port = host, port
        await self._close_conn()
        return True

    async def probe(self) -> bool:
        """探活：GETPOSE 真实收发往返（只读查询，无运动副作用）。

        client 模式走**独立短连接**（2s 超时，不占用业务命令锁）：状态条
        高频轮询场景下，若复用业务连接，机器人离线时探活会在锁内等满 30s
        业务超时，把所有业务命令堵死（前端周期性卡死的根因）。独立连接
        同时验证了"服务端能接受新连接"，是比复用连接更严格的探活。
        server 模式无对端可连，退化为在已建立的 Lua 连接上往返。
        """
        if self._mode == "server":
            try:
                await self.get_pose()
                return True
            except (ConnectionError, RobotCommandError):
                return False
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self._host, self._port), timeout=_PROBE_TIMEOUT_S
            )
        except (OSError, asyncio.TimeoutError):
            return False
        try:
            writer.write(b"GETPOSE\n")
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), timeout=_PROBE_TIMEOUT_S)
            return line.decode("ascii", errors="replace").startswith("POSE")
        except (OSError, asyncio.TimeoutError):
            return False
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, ConnectionError):
                pass

    # ─── 底层收发 ───

    async def _send_command(self, cmd: str) -> str:
        """发送命令（自动追加 LF），等待响应行。

        并发模型：
        - asyncio.Lock 串行化一问一答（含 STOP，"命令间隙停止"语义）。
        - client 模式的惰性重连在锁内进行：并发命令不会双重连接。
        - shield 保证取消时底层收发完成；锁持有到事务真正结束才释放，
          后续命令（如 STOP）永远看到一致的 socket 流，不会并发 readline。
        """
        async with self._cmd_lock:
            if (self._writer is None or self._reader is None) and self._mode == "client":
                await self._connect_to_robot()  # 锁内惰性重连（失败抛 ConnectionError）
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
            await self._close_conn()

    async def _transact(self, cmd: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> str:
        """实际收发：写一行，读一行（带超时）。连接对象局部捕获，不受 accept 换连影响。"""
        # 记录本事务使用的 writer，供 _close_conn_if_current 做代次校验
        asyncio.current_task()._conn_writer = writer  # type: ignore[attr-defined]
        writer.write((cmd + "\n").encode("ascii"))
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=self._timeout)
        if not line:
            raise ConnectionError("AUBO 断开连接")
        return line.decode("ascii", errors="replace").rstrip("\r\n")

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
