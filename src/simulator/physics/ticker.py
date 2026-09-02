# SPDX-License-Identifier: Apache-2.0
"""常驻后台 tick 薄驱动 PhysicsTicker（issue #444 票 02，03 票定稿墙钟对齐）。

与 PhysicsWorld 的纯同步 step() 原语二选一并写进包文档：本模块提供后台线程驱动，
按固定 Hz 周期调用 world.step()，使世界连续演进。默认不启动（构造后处于停止态），
由 SimWorld 的 runner（run_sim）在启动时 start。纯 Python、无 I/O、无 asyncio。

墙钟对齐（accumulator 累积余数方案）：tick 循环按实际墙钟流逝累积仿真时长，
每个周期推进 floor(累积时长 / timestep) 个内部步长并保留余数——平均仿真速率恒等于
请求 Hz，不再受「round(1/(hz*dt)) 取整」退化（如 hz=200/dt=0.002 时 round(2.5)=2
导致 80% 速率）。单次累积上限 MAX_ACCUMULATED（秒）：主线程被长暂停后丢弃超额
余数，避免长时间卡顿追赶（不为对齐墙钟牺牲响应性）。

on_step 钩子（issue #508）：世界层可在每个步进周期后挂持续语义（泵开期间持续吸附
判定），在每个周期实际 step 之后回调。**回调异常处理**：on_step 抛出的异常在 `_run`
内捕获、经日志记录（含当时 Hz）后继续 tick——后台 daemon 线程静默死亡（物理冻结但
服务照常响应，世界「半死不活」）比记录后继续更不可接受；这是单点捕获 + 落日志 +
线程存活，不做多层兜底（若需彻底停摆，调用方可改传不抛异常的 on_step 自行把控）。

线程安全：PhysicsTicker 与 PhysicsWorld 并发调用的串行化由 PhysicsWorld 内部一把锁
承担（step 与 set_pose/weld 互斥，见 world/world.py 类 docstring）；本类 start/stop 线程安全
（stop 幂等）。
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

from simulator.physics.world import PhysicsWorld

logger = logging.getLogger(__name__)

# stop() 等待后台线程退出的超时（秒）；daemon 线程即使超时也不阻塞进程退出
STOP_JOIN_TIMEOUT = 2.0
# 单次循环可累积的最大仿真时长（秒）：超过则丢弃超额余数（防墙钟大幅落后时卡顿追赶）
MAX_ACCUMULATED = 0.1


class PhysicsTicker:
    """后台固定 Hz 步进驱动：start(hz)/stop() 内部起线程，默认不启动。

    - start(hz)：起一个 daemon 线程，按 hz 周期调用 world.step()；tick 循环用
      accumulator 累积余数对齐墙钟——平均仿真速率恒等于请求 Hz。
    - stop()：请求停止并 join（默认 2s 超时），幂等。
    - running：当前是否在跑。
    - on_step：可选构造参数，每个步进周期（world.step 之后）回调——供世界层挂
      持续语义（issue #508 泵开持续吸附判定）；缺省 None 时零开销。回调异常在
      `_run` 内捕获并记日志（含当时 Hz）后继续 tick（详见模块 docstring 取舍）。
    """

    def __init__(self, world: PhysicsWorld, *, on_step: Callable[[], None] | None = None) -> None:
        self._world = world
        self._on_step = on_step
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, hz: float) -> None:
        """以 hz（次/秒，>0）启动后台步进；已在运行抛 RuntimeError。"""
        if hz <= 0:
            raise ValueError(f"tick 频率必须为正数: {hz}")
        if self.running:
            raise RuntimeError("tick 已在运行，不能重复 start")
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, args=(float(hz),), name="physics-ticker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """请求停止并等待线程退出（幂等；未启动时无操作）。"""
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=STOP_JOIN_TIMEOUT)
        self._thread = None

    def _run(self, hz: float) -> None:
        interval = 1.0 / hz
        accumulator = 0.0
        last = time.monotonic()
        while not self._stop_event.is_set():
            now = time.monotonic()
            accumulator += now - last
            last = now
            if accumulator > MAX_ACCUMULATED:
                # 主线程被长暂停（调试/阻塞）后丢弃超额余数，避免无限追赶
                accumulator = MAX_ACCUMULATED
            steps = int(accumulator / self._world.timestep)
            if steps > 0:
                self._world.step(steps)
                accumulator -= steps * self._world.timestep
                if self._on_step is not None:
                    try:
                        self._on_step()
                    except Exception:
                        # 单点捕获 + 落日志 + 线程存活：后台 daemon 线程静默死亡
                        # （物理冻结但服务照常响应）比记录后继续更不可接受；
                        # 不扩散、不做多层兜底（取舍见模块 docstring）
                        logger.exception("后台 tick on_step 回调异常（hz=%g），已记录并继续", hz)
            self._stop_event.wait(interval)
