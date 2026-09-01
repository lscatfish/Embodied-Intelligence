# SPDX-License-Identifier: Apache-2.0
"""连接生命周期值对象：TcpLineClient 连接状态的唯一存放处（纯状态，无 I/O）。

原散落在客户端上的 7+ 个字段（冷却时间戳 / 单飞标志 / 在途建连任务 / 连接代次 /
终止关闭标志 / 连续通信失败计数 / 显式状态机）收敛为本值对象（issue #776）：
状态迁移全部经命名方法，调用方不再直接拆装字段；快速失败判定（blocked_reason）
与探活捷径（probe_shortcut）为纯谓词，决策与 I/O 分离。

只读面：state / closed / cooldown_active / in_progress / comm_failures。
状态机与冷却语义（含「过期后时间戳保留作半开标记」）见 tcp_line_client.py 模块 docstring。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable


class ConnectionLifecycle:
    """连接生命周期状态值对象：冷却 / 单飞 / 代次 / 显式状态机 / 连续通信失败计数。"""

    def __init__(self, *, cooldown_s: float, clock: Callable[[], float] = time.monotonic):
        self._cooldown_s = cooldown_s
        self._clock = clock  # 可拨时钟（测试注入推进时间越过冷却）
        # 连接冷却状态：最近一次 connect 失败时刻（clock）+ 真连进行中标志 + 在途建连任务
        self._connect_failed_at: float | None = None
        self._connect_in_progress = False
        self._connect_task: asyncio.Task[tuple[asyncio.StreamReader, asyncio.StreamWriter]] | None = None
        self._connection_generation = 0
        # 终止关闭标志：close() 是进程关停用的终止关闭；disconnect() 仍是允许后续重连的瞬时断开
        self._closed = False
        # 连续通信失败计数：成功清零；探活据此识破"能重连但命令全失败"的假在线
        self._consecutive_comm_failures = 0
        # 显式连接状态（issue #322 状态机）：disconnected/connecting/ready/cooldown/half_open/closing
        self._state = "disconnected"

    # ─── 只读面 ───

    @property
    def state(self) -> str:
        """当前连接状态：disconnected/connecting/ready/cooldown/half_open/closing。"""
        return self._state

    @property
    def closed(self) -> bool:
        """是否已终止关闭（close() 后禁止任何重建连）。"""
        return self._closed

    @property
    def cooldown_active(self) -> bool:
        """离线冷却是否生效中（期内快速失败；过期后时间戳仍保留作半开探测标记）。"""
        if self._connect_failed_at is None:
            return False
        return self._cooldown_s - (self._clock() - self._connect_failed_at) > 0

    @property
    def in_progress(self) -> bool:
        """是否有一次真连进行中（单飞：并发进入者共享该结论、快速失败）。"""
        return self._connect_in_progress

    @property
    def comm_failures(self) -> int:
        """连续通信失败计数：成功清零；探活据此识破假在线。"""
        return self._consecutive_comm_failures

    # ─── 判定（纯谓词，决策与 I/O 分离） ───

    def blocked_reason(self, *, has_connection: bool) -> str | None:
        """快速失败判定（锁外预检/锁内复检共用）：连接中或冷却中返回原因文案，否则 None。"""
        if self._closed:
            return "客户端已关闭"
        if has_connection:
            return None
        if self._connect_in_progress:
            return "连接进行中"
        failed_at = self._connect_failed_at
        if failed_at is not None:
            remaining = self._cooldown_s - (self._clock() - failed_at)
            if remaining > 0:
                return f"离线冷却中（{remaining:.0f}s 后重试）"
        return None

    def probe_shortcut(self, *, command_busy: bool, is_connected: bool, offline_failures: int) -> bool | None:
        """探活捷径判定（纯谓词）：返回 True/False 直接定案，None 表示需真发探活命令。

        业务命令持锁期间不抢锁、不探活：持锁按连接实况（writer 是否存在）区分——
        writer 在 = 连接正被业务使用 = 在线；writer 不在 = 占用方卡在重连 = 离线。
        重连风暴例外：连续通信失败达阈值后压过持锁捷径直接判离线（防假绿灯）。
        空闲不参与冻结——照常真实探活（None），设备恢复后首轮成功即清零计数自愈（#1036）。
        """
        if command_busy:
            if self._consecutive_comm_failures >= offline_failures:
                return False
            return is_connected
        return None

    # ─── 建连迁移 ───

    def begin_connect(self, task: asyncio.Task[tuple[asyncio.StreamReader, asyncio.StreamWriter]]) -> int:
        """登记一次真连：冷却时间戳在 = 冷却过期后的半开探测；返回代次快照供完成后校验作废。"""
        self._state = "half_open" if self._connect_failed_at is not None else "connecting"
        self._connect_in_progress = True
        self._connect_task = task
        return self._connection_generation

    def end_connect(self, task: asyncio.Task[tuple[asyncio.StreamReader, asyncio.StreamWriter]]) -> None:
        """真连收尾（成败/取消各路径共用）：摘除在途任务登记、释单飞标志。"""
        if self._connect_task is task:
            self._connect_task = None
        self._connect_in_progress = False

    def connect_voided(self, generation: int) -> bool:
        """本次建连是否已作废：终止关闭或期间发生过断连（代次已推进）。"""
        return self._closed or generation != self._connection_generation

    def connect_succeeded(self) -> None:
        """连接成功：清冷却，转就绪。"""
        self._connect_failed_at = None
        self._state = "ready"

    def connect_failed(self) -> None:
        """建连失败/被截断：记时间戳进冷却（期内 open/send_command 快速失败）。"""
        self._connect_failed_at = self._clock()
        self._state = "cooldown"

    # ─── 断开 / 关闭迁移 ───

    def invalidate_connection(self) -> asyncio.Task[tuple[asyncio.StreamReader, asyncio.StreamWriter]] | None:
        """代次 +1 使在途建连作废，返回待取消的建连任务（取消与等待由调用方执行）。"""
        self._connection_generation += 1
        return self._connect_task

    def settle_after_close(self) -> None:
        """断开收尾落状态：终止关闭不归位（由 close() 收尾）；冷却激活时的断开落 cooldown。"""
        if not self._closed:
            self._state = "cooldown" if self._connect_failed_at is not None else "disconnected"

    def reset_cooldown(self) -> None:
        """清除连接冷却（apply_config 换地址 / 手动断开后允许立即重连）。"""
        self._connect_failed_at = None

    def mark_disconnected(self) -> None:
        """手动断开落 disconnected（瞬时断开，允许后续重连）。"""
        self._state = "disconnected"

    def mark_closing(self) -> None:
        """进入终止关闭：禁止排队或后续命令重新建连。"""
        self._closed = True
        self._state = "closing"

    def mark_closed(self) -> None:
        """终止关闭收尾：归位 disconnected（closed 标志保持，blocked_reason 仍拦截）。"""
        self._state = "disconnected"

    # ─── 通信失败计数 ───

    def start_cooldown(self) -> None:
        """事务通信失败打开冷却（不动状态机，状态由随后的断连收尾落 cooldown）。"""
        self._connect_failed_at = self._clock()

    def note_comm_failure(self) -> None:
        """记一次连续通信失败（探活达阈值后无视持锁捷径判离线）。"""
        self._consecutive_comm_failures += 1

    def note_comm_success(self) -> None:
        """任一事务成功清零连续失败计数，探活持锁捷径恢复原语义。"""
        self._consecutive_comm_failures = 0
