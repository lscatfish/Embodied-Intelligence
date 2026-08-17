"""常驻后台 tick 薄驱动 PhysicsTicker（issue #444 票 02）。

与 PhysicsWorld 的纯同步 step() 原语二选一并写进包文档：本模块提供后台线程驱动，
按固定 Hz 周期调用 world.step()，使世界连续演进。默认不启动（构造后处于停止态），
03 票接管世界连续演进时再 start。纯 Python、无 I/O、无 asyncio。

线程安全：PhysicsTicker 与 PhysicsWorld 的结构变更（add_*/weld 新对）并发调用属
未定义行为；start/stop 本身线程安全（stop 幂等）。
"""

from __future__ import annotations

import threading
import time

from simulator.physics.world import PhysicsWorld

# stop() 等待后台线程退出的超时（秒）；daemon 线程即使超时也不阻塞进程退出
STOP_JOIN_TIMEOUT = 2.0


class PhysicsTicker:
    """后台固定 Hz 步进驱动：start(hz)/stop() 内部起线程，默认不启动。

    - start(hz)：起一个 daemon 线程，按 hz 周期调用 world.step()；每次 tick 推进
      max(1, round(1/(hz*dt))) 个内部步长，使仿真时间近似对齐墙钟。
    - stop()：请求停止并 join（默认 2s 超时），幂等。
    - running：当前是否在跑。
    """

    def __init__(self, world: PhysicsWorld) -> None:
        self._world = world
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
        steps_per_tick = max(1, round(interval / self._world.timestep))
        while not self._stop_event.is_set():
            tick_start = time.monotonic()
            for _ in range(steps_per_tick):
                self._world.step()
            elapsed = time.monotonic() - tick_start
            self._stop_event.wait(max(0.0, interval - elapsed))
