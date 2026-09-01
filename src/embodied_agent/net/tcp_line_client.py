# SPDX-License-Identifier: Apache-2.0
"""行分隔 TCP 客户端基类：连接 / 锁内惰性重连 / send_command 一问一答（shield+代次校验）/ 模板探活。

子类提供协议差异：分隔符（DELIMITER）、探活命令与成功判定（probe_command/probe_ok）、
parse_response 响应后处理。VmClient（CRLF）与 RobotClient（LF）共用本基类的 send_command
收发模板（业务命令与探活共用同一 shield+代次校验路径）。

探活复用业务连接（同一把命令锁、同一条 socket），不开独立短连接——
VM/AUBO 是单客户端服务端，业务连接占着槽位时独立连接拿不到响应，会假离线
（首页状态条红、标定页拍照却成功的根因）。探活整体 _PROBE_TIMEOUT_S 封顶，
离线时锁内惰性建连也被截断，不会等满业务超时堵死业务命令。

连接冷却（防离线雪崩）：
- connect 失败/被截断或事务通信失败后进入 _CONNECT_COOLDOWN_S 冷却期，期内 open 与 send_command
  直接快速失败、不再真连：Windows 上 TCP connect 到不可达 IP 要等内核 21s 超时
  （wait_for 封顶对 IOCP connect 不生效），若无冷却，每个排队请求各真连一次，
  阻塞时长 = 21s×队长的雪崩（250ms 位姿轮询下曾积压到 9 分钟+，#148）。
- 锁外预检 + 锁内复检：并发请求共享"离线/连接中"结论，任意时刻最多一次真连（单飞）。
- 冷却清除：connect 成功 / disconnect() / apply_config 换地址（新地址不背旧冷却）。

显式状态机（issue #322，`state` 属性只读暴露）：

    DISCONNECTED → CONNECTING → READY
                              ↘ 通信失败
                                COOLDOWN →(过期后首次真连)→ HALF_OPEN → READY/COOLDOWN
    任意状态收到终止关闭 → CLOSING → DISCONNECTED

- 冷却过期后的首次真连即半开探测：单飞保证任意时刻只有一次真连，
  其余请求快速失败（"连接进行中"），成功后清冷却转 READY，失败重回 COOLDOWN。
- deadline 全链路：send_command 以命令超时计算统一截止时间，覆盖
  排队等锁、锁内建连、写入、读取完整链路——锁长期被占时排队请求按自身超时
  快速失败，不会无限积压；排队超时不计入通信失败（通道可能只是忙）。

公开契约（子类扩展钩子）：DELIMITER / probe_command / probe_ok / parse_response；
可调参数经构造注入（clock / probe_timeout_s / cooldown_s / probe_offline_failures）。

连接生命周期状态（冷却/单飞/代次/状态机/连续失败计数）收敛于 ConnectionLifecycle
值对象（connection_lifecycle.py，issue #776）：迁移经命名方法，判定走纯谓词。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable

from embodied_agent.net.connection_lifecycle import ConnectionLifecycle

# 探活整体封顶（秒，含锁内惰性建连）：远短于业务超时，状态条轮询才不会卡住业务
_PROBE_TIMEOUT_S = 2.0
# connect 失败后的冷却期（秒）：期内不再真连、快速失败；硬件恢复最多晚一个冷却期被发现
_CONNECT_COOLDOWN_S = 5.0
# 连续通信失败达到该次数后，探活无视"锁被占用"捷径直接判离线（防重连风暴假绿灯）
_PROBE_OFFLINE_FAILURES = 2


class TcpLineClient:
    """行分隔 TCP 客户端基类（全异步，一问一答串行）。"""

    DELIMITER: bytes = b"\n"  # 子类覆盖（VM 为 b"\r\n"）
    _PROBE_TIMEOUT_S: float = _PROBE_TIMEOUT_S
    _CONNECT_COOLDOWN_S: float = _CONNECT_COOLDOWN_S
    _PROBE_OFFLINE_FAILURES: int = _PROBE_OFFLINE_FAILURES

    def __init__(
        self,
        host: str,
        port: int,
        timeout: float = 5.0,
        logger=None,
        *,
        clock: Callable[[], float] = time.monotonic,
        probe_timeout_s: float | None = None,
        cooldown_s: float | None = None,
        probe_offline_failures: int | None = None,
    ):
        self._host = host
        self._port = port
        self._timeout = timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._cmd_lock = asyncio.Lock()
        self._logger = logger  # AgentLogger | None（None 时 @logged 零开销透传）
        # 可拨时钟（测试注入推进时间越过冷却）；三个调参挂点可选覆盖（None 用类属性默认）
        self._clock = clock
        if probe_timeout_s is not None:
            self._PROBE_TIMEOUT_S = probe_timeout_s
        if cooldown_s is not None:
            self._CONNECT_COOLDOWN_S = cooldown_s
        if probe_offline_failures is not None:
            self._PROBE_OFFLINE_FAILURES = probe_offline_failures
        # 连接生命周期状态唯一存放处（issue #776 值对象化）：冷却/单飞/代次/状态机/连续失败计数
        self._lifecycle = ConnectionLifecycle(cooldown_s=self._CONNECT_COOLDOWN_S, clock=self._clock)

    @property
    def state(self) -> str:
        """当前连接状态（只读）：disconnected/connecting/ready/cooldown/half_open/closing。"""
        return self._lifecycle.state

    @property
    def host(self) -> str:
        """目标主机（只读）。"""
        return self._host

    @property
    def port(self) -> int:
        """目标端口（只读）。"""
        return self._port

    @property
    def timeout(self) -> float:
        """命令超时（只读，秒）。"""
        return self._timeout

    @property
    def command_busy(self) -> bool:
        """命令锁是否被占用（一问一答串行中）。业务命令持锁期间探活走快速捷径。"""
        return self._cmd_lock.locked()

    @property
    def consecutive_comm_failures(self) -> int:
        """连续通信失败计数（只读）：成功清零；探活据此识破假在线。"""
        return self._lifecycle.comm_failures

    # ─── 连接生命周期（共性） ───

    async def open(self, *, timeout: float | None = None) -> None:
        """主动建立连接。失败抛 ConnectionError（软失败语义由调用方决定）。

        冷却/单飞：connect 失败（含探活 2s 截断导致的取消，本次尝试作废等价失败）
        记录时间戳，冷却期内直接快速失败；连接进行中的并发进入者也快速失败。
        timeout 覆盖本次建连（deadline 链路传入剩余时间；None 用默认 _timeout）。

        取消语义（issue #1037）：被取消时按取消来源分流——
        - 自取消（探活 2s 封顶 / 上层真实取消 / 终止关闭）：维持 #148 语义，作废进冷却；
        - 他方失效（disconnect/apply_config/探活收尾的 _close() 取消本建连）：不落冷却，
          转 ConnectionError 软失败——取消方意图是"重置并允许立即重连"，且避免
          CancelledError 逃逸业务调用方被误判为「任务被停止」（issue #1037 链1/链2）。
        """
        reason = self.connect_blocked_reason()
        if reason is not None:
            raise ConnectionError(f"无法连接 {self._host}:{self._port}: {reason}")
        if self._writer is not None:
            return
        connect_task = asyncio.create_task(asyncio.open_connection(self._host, self._port))
        generation = self._lifecycle.begin_connect(connect_task)
        try:
            connect_timeout = self._timeout if timeout is None else timeout
            reader, writer = await asyncio.wait_for(connect_task, timeout=max(connect_timeout, 0))
            if self._lifecycle.connect_voided(generation):
                writer.close()
                try:
                    await writer.wait_closed()
                except (OSError, ConnectionError):
                    pass
                raise ConnectionError("连接已取消")
            self._reader, self._writer = reader, writer
        except (OSError, asyncio.TimeoutError) as exc:
            self._reader = None
            self._writer = None
            self._lifecycle.connect_failed()
            raise ConnectionError(f"无法连接 {self._host}:{self._port}: {exc}") from exc
        except asyncio.CancelledError:
            if self._lifecycle.closed:
                # 终止关闭（close()）：主动打断挂起建连是设计行为，CancelledError 照常上浮
                raise
            if self._lifecycle.connect_voided(generation):
                # 他方失效（disconnect/apply_config/探活收尾的 _close() 取消本建连）：
                # 取消方意图是"重置并允许立即重连"，本尝试作废但不落冷却、
                # 转 ConnectionError 软失败，避免 CancelledError 逃逸业务调用方（#1037）
                self._reader = None
                self._writer = None
                raise ConnectionError(f"无法连接 {self._host}:{self._port}: 连接已取消") from None
            # 自取消（探活 2s 封顶截断 / 上层真实取消）：尝试作废进冷却——否则
            # 看门狗每轮都真连一次，锁长期被探活建连占用，业务命令拿不到锁（#148）
            self._reader = None
            self._writer = None
            self._lifecycle.connect_failed()
            raise
        finally:
            self._lifecycle.end_connect(connect_task)
        self._lifecycle.connect_succeeded()

    def connect_blocked_reason(self) -> str | None:
        """快速失败判定（锁外预检/锁内复检共用）：连接中或冷却中返回原因文案，否则 None。"""
        return self._lifecycle.blocked_reason(has_connection=self._writer is not None)

    def reset_cooldown(self) -> None:
        """清除连接冷却（apply_config 换地址 / 手动断开后允许立即重连）。"""
        self._lifecycle.reset_cooldown()

    async def disconnect(self) -> None:
        """断开连接并清冷却（手动断开不背离线冷却，允许立即重连）。"""
        await self._close()
        self._lifecycle.reset_cooldown()
        self._lifecycle.mark_disconnected()

    async def close(self) -> None:
        """终止关闭：主动打断挂起事务，且禁止排队或后续命令重新建连。"""
        self._lifecycle.mark_closing()
        await self._close()
        self._lifecycle.mark_closed()

    async def _close(self) -> None:
        connect_task = self._lifecycle.invalidate_connection()
        if connect_task is not None and not connect_task.done():
            connect_task.cancel()
            await asyncio.gather(connect_task, return_exceptions=True)
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except (OSError, ConnectionError):
                pass
        self._reader = None
        self._writer = None
        self._lifecycle.settle_after_close()

    @property
    def is_connected(self) -> bool:
        """当前是否已连接。"""
        return self._writer is not None

    # ─── 一问一答（共性） ───

    async def _transact_line(self, command: str, *, timeout: float | None = None, deadline: float | None = None) -> str:
        """写一行（追加 DELIMITER）+ 带超时读一行。EOF 抛 ConnectionError。

        deadline（monotonic 截止时间，issue #322）优先于 timeout：写入、drain 与
        读取整体包在同一个 wait_for 里按剩余时间封顶，慢写/半开连接不再只卡在 readline。

        不含锁与惰性重连——由 send_command 持锁并先确保连接后，经 _do_transact 调用。
        """
        assert self._writer is not None and self._reader is not None

        async def _write_and_read() -> bytes:
            assert self._writer is not None and self._reader is not None
            self._writer.write(command.encode("ascii") + self.DELIMITER)
            await self._writer.drain()
            return await self._reader.readline()

        remaining = (deadline - self._clock()) if deadline is not None else (timeout or self._timeout)
        line = await asyncio.wait_for(_write_and_read(), timeout=max(remaining, 0))
        if not line:
            raise ConnectionError("对端断开连接")
        return line.decode("ascii", errors="replace")

    # ─── 模板探活（复用业务连接） ───

    async def probe(self) -> bool:
        """探活：在业务连接上发探活命令、读一行、子类判定成功。整体 2s 封顶，失败返回 False。

        复用业务连接与命令锁（锁内惰性重连），不开独立连接——单客户端服务端
        （VM/AUBO）下独立连接拿不到响应会假离线。探活是廉价只读往返，任何收发
        失败（超时/EOF/重置）即判定业务连接可疑并断开（下次命令锁内惰性重连）——
        Windows 上半开常表现为 readline 超时而非 EOF，不断开会让 is_connected 假在线。

        业务命令持锁期间不抢锁、不探活：探活若等锁会被 2s 封顶超时、进而 _close()
        断连打断正在进行的运动（#95 任务流程退出、#91 调试 jog 中断）。但"持锁"有
        两种语义，按连接实况（writer 是否存在）区分：writer 在 = 业务命令正用既有
        连接（运动/拍照等可能远超 2s），判在线，既不干扰业务也不误判离线；writer
        不在 = 占用方正卡在 open() 重连里 = 连接已断，判离线——否则调试页 250ms
        轮询在机械臂断电时近乎持续卡重连持锁，状态条会常亮假绿灯（实际从未连通）。

        重连风暴例外：对端"TCP 能连上但连上即断、不响应命令"（臂上 Lua 停摆）时，
        高频轮询同样持续持锁且 writer 常在（刚重连上），上面的捷径会常亮假绿。
        故连续通信失败达到阈值后仅压过持锁捷径判离线；空闲探活不冻结（#1036）——
        照常真实收发，冷却过期后首轮真连成功即清零计数，设备恢复后一轮内自愈
        （08-gui.md「一次成功立即恢复」）；任一事务成功即清零恢复原语义。

        捷径判定为 ConnectionLifecycle.probe_shortcut 纯谓词（决策与 I/O 分离，#776）；
        返回 None 才走真实探活收发。
        """
        verdict = self._lifecycle.probe_shortcut(
            command_busy=self._cmd_lock.locked(),
            is_connected=self.is_connected,
            offline_failures=self._PROBE_OFFLINE_FAILURES,
        )
        if verdict is not None:
            return verdict
        try:
            resp = await asyncio.wait_for(self._probe_transact(), timeout=self._PROBE_TIMEOUT_S)
        except (OSError, asyncio.TimeoutError, ConnectionError):
            await self._close()
            return False
        return self.probe_ok(resp)

    async def _probe_transact(self) -> str:
        """探活收发：走 send_command（自带 shield + 锁内惰性重连），整体由 probe() 封顶 2s。

        复用业务连接与命令锁；离线时锁内惰性重连失败抛 ConnectionError -> 基类返回 False。
        """
        return await self.send_command(self.probe_command(), timeout=self._PROBE_TIMEOUT_S)

    # ─── 一问一答（锁内惰性重连 + shield + 代次校验） ───

    async def send_command(self, cmd: str, *, timeout: float | None = None) -> str:
        """发送命令 + 读响应（锁内惰性重连 + shield + 代次校验 + deadline 全链路）。

        并发模型：
        - asyncio.Lock 串行化一问一答；惰性重连在锁内进行，并发命令不会双重连接。
        - shield 保证取消时底层收发完成；锁持有到事务真正结束才释放，
          后续命令永远看到一致的 socket 流，不会并发 readline。
        - 代次校验：取消/异常关连时仅关 task 所用连接，避免误关重连后的新连接。
        - 锁外预检：连接中/冷却中的请求不等锁直接报错——否则一次 21s 真连期间
          高频轮询请求在锁外排队，形成 21s×队长的积压雪崩。
        - deadline 全链路（issue #322）：以命令超时计算统一截止时间，覆盖排队等锁、
          锁内建连、写入、读取。排队超时抛「命令排队超时」——通道可能只是忙，
          不计入连续通信失败、不打开冷却断路器。
        """
        reason = self.connect_blocked_reason()
        if reason is not None:
            # 冷却/连接中 = 最近已有连接失败：同样计入连续失败，探活口径与实况一致
            self._lifecycle.note_comm_failure()
            raise ConnectionError(f"无法连接 {self._host}:{self._port}: {reason}")
        deadline = self._clock() + (timeout if timeout is not None else self._timeout)
        try:
            await asyncio.wait_for(self._cmd_lock.acquire(), timeout=max(deadline - self._clock(), 0))
        except asyncio.TimeoutError:
            raise ConnectionError(f"{self._host}:{self._port} 命令排队超时（deadline 内未取得命令锁）") from None
        try:
            if self._writer is None or self._reader is None:
                # 锁内惰性重连（失败抛 ConnectionError）；建连也受 deadline 剩余时间封顶
                await self.open(timeout=max(deadline - self._clock(), 0))
            if self._writer is None or self._reader is None:
                raise ConnectionError(f"{self._host}:{self._port} 未连接")
            # 本事务所用连接在锁内已确定，显式携带供取消/失败路径代次校验（issue #776）
            writer = self._writer
            task = asyncio.create_task(self._do_transact(cmd, deadline))
            try:
                result = await asyncio.shield(task)
            except asyncio.CancelledError:
                # 外层被取消：锁继续持有，等 shield 内事务把响应读完（流保持一致）
                try:
                    await asyncio.shield(task)
                except (OSError, ConnectionError, asyncio.TimeoutError, ValueError):
                    pass
                except asyncio.CancelledError:
                    # 二次取消：放弃等待，关闭连接让孤儿 readline 退出
                    await self._close_conn_if_current(writer)
                raise
            except (OSError, ConnectionError, asyncio.TimeoutError, ValueError) as exc:
                # TCP 握手成功不代表协议服务可用。对端连上即断、半开超时等事务级
                # 失败同样打开冷却，使已经排队的请求在取得锁后由 open 快速失败，
                # 避免每个请求逐个重连并再次等待完整通信超时。
                self._lifecycle.start_cooldown()
                await self._close_conn_if_current(writer)
                self._lifecycle.note_comm_failure()
                raise ConnectionError(f"{self._host}:{self._port} 通信失败: {exc}") from exc
            self._lifecycle.note_comm_success()
            return result
        finally:
            self._cmd_lock.release()

    async def _do_transact(self, cmd: str, deadline: float | None) -> str:
        """实际收发：调 _transact_line，再 parse_response。

        连接对象在锁内已确定（重连只发生在 send_command 入口），self._writer 即本事务所用连接；
        连接归属由 send_command 显式携带（writer 局部变量）做代次校验，不再挂 task 属性。
        """
        line = await self._transact_line(cmd, deadline=deadline)
        return self.parse_response(line)

    def parse_response(self, line: str) -> str:
        """响应后处理钩子。基类原样返回；子类可覆盖（如 RobotClient 剥离行尾分隔符）。"""
        return line

    async def _close_conn_if_current(self, writer: asyncio.StreamWriter) -> None:
        """仅当当前连接仍是该事务所用连接时才关闭（避免误关重连后的新连接）。"""
        if self._writer is writer:
            await self._close()

    # ─── 子类钩子（子类扩展契约） ───

    def probe_command(self) -> str:
        raise NotImplementedError

    def probe_ok(self, resp: str) -> bool:
        raise NotImplementedError
