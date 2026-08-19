"""旋转步进动画执行器（issue #553 / spec #561，面板观感服务对象）。

把一次 yaw 步进（±5°/±45°，SimWorld.rotate_yaw 的原子语义）拆成若干小步、按
墙钟逐小步**真实推进**世界——中间帧即真实世界状态（面板 10Hz 轮询逐帧拾取，
agent 中途拍照可见自洽的半程位姿）；骑板方块钢体随动经 `SimWorld.apply_yaw_delta`
→ `set_tray_pose` 唯一实现每小步维持（issue #553 备注：每小步保持随动不变量）。
动画结束后做一次既有沉降（不逐小步沉降），终态与原子 rotate_yaw 等价。

节奏（spec #561）：恒角速度 + 最短时长下限（构造参数可调）——5° 触下限快转、
45° 按 90°/s 转 0.5s。

并发与打断（打断续转）：新 `rotate` 请求先经共享停止事件打断在途动画（在途者
在当前小步后的等待点立即退出），动画锁保证其退出后才启动新动画——新动画从
**当前真实 yaw** 续转，不回零、不先补完旧目标。场景级写入端点（拖拽提交/随机/
重置/载入布局/重物化等改写托盘位姿或引擎场景者）先 `stop_and_wait` 再执行。
吸取/释放与动画共存：`apply_yaw_delta` 每小步重新收集骑板方块，持有中方块本就
不随动；若动画目标方块中途被吸住，下一小步按既有约束抛错（明确报错，不隔空拧动）。

模式沿用 motion/motion_executor 的「停止事件 + 墙钟步进 + 串行锁」先例；SimWorld
保持纯同步（不进 asyncio），动画推进住本模块（web 层观感服务，世界层无 I/O 无
asyncio 的包纪律不变）。呈现走既有 REST 10Hz 轮询（app.py 通信定案不变，不上
Socket.IO）。
"""

from __future__ import annotations

import asyncio
import math

from simulator.world.world import RELEASE_SETTLE_STEPS, SimWorld

# 旋转步进动画节奏（spec #561）：恒角速度 + 最短时长下限，集中一处便于调节
YAW_ANIM_SPEED_DPS = 90.0  # 恒角速度（度/秒）：45° 转 0.5s、5° 触发下限快转
YAW_ANIM_MIN_DURATION = 0.15  # 单次动画最短时长（秒）：小步干脆不拖沓
# 小步推进频率（Hz）：≥ 2× 面板轮询 10Hz，保证每个轮询帧都拿到新鲜中间态
YAW_ANIM_STEP_HZ = 30.0


class YawAnimator:
    """yaw 步进动画执行器：分步推进 + 打断续转的单一实现（deep module）。

    `speed_dps` / `min_duration` / `step_hz` 为节奏构造参数（默认见模块常量）；
    世界由调用方注入（面板 app 工厂构造，与 world 共享同一实例）。
    """

    def __init__(
        self,
        world: SimWorld,
        *,
        speed_dps: float = YAW_ANIM_SPEED_DPS,
        min_duration: float = YAW_ANIM_MIN_DURATION,
        step_hz: float = YAW_ANIM_STEP_HZ,
    ) -> None:
        if speed_dps <= 0:
            raise ValueError(f"speed_dps 必须为正: {speed_dps}")
        if min_duration < 0:
            raise ValueError(f"min_duration 不能为负: {min_duration}")
        if step_hz <= 0:
            raise ValueError(f"step_hz 必须为正: {step_hz}")
        self._world = world
        self._speed_dps = speed_dps
        self._min_duration = min_duration
        self._step_hz = step_hz
        # 动画串行化锁与停止事件：在途动画独占推进，新请求/场景写入经停止事件打断
        self._anim_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()

    @property
    def busy(self) -> bool:
        """动画锁占用中（在途动画正在写世界）为 True。"""
        return self._anim_lock.locked()

    async def rotate(self, target: str, delta_deg: float) -> bool:
        """分步动画执行一次 yaw 步进；返回是否完整走完（False = 被更新的请求打断）。

        校验（档位/目标）在任何小步施加前完成，失败零触碰世界状态、异常原样抛给
        调用方。被新请求打断时世界停在当前小步（真实半程位姿），由打断方续写。
        """
        self._stop_event.set()  # 打断在途动画（无在途时幂等；进锁后清除）
        async with self._anim_lock:
            self._stop_event.clear()
            self._world.validate_yaw_rotation(target, delta_deg)
            duration = max(abs(delta_deg) / self._speed_dps, self._min_duration)
            steps = max(1, math.ceil(duration * self._step_hz))
            step_wall = duration / steps
            for i in range(1, steps + 1):
                if self._stop_event.is_set():
                    return False
                if i > 1 and step_wall > 0:
                    # 用事件等待代替 sleep：打断立即唤醒，不用等满一个步进
                    try:
                        await asyncio.wait_for(self._stop_event.wait(), timeout=step_wall)
                    except TimeoutError:
                        pass
                    else:
                        return False
                # 逐小步增量施加（增量 = 目标角 × i/steps − 已施加之和，末步精确归位）
                self._world.apply_yaw_delta(target, delta_deg * i / steps - delta_deg * (i - 1) / steps)
            # 结束后一次沉降（与原子 rotate_yaw 等价；任务卡非物理实体不沉降）
            if not target.startswith("card:"):
                self._world.step(RELEASE_SETTLE_STEPS)
            return True

    def stop(self) -> None:
        """请求打断在途动画（不等待退出）；动画外调用幂等（下一次 rotate 开始时清除）。"""
        self._stop_event.set()

    async def stop_and_wait(self) -> None:
        """打断在途动画并等其退出：场景级写入端点（拖拽提交/随机/重置/载入布局/重物化）
        写世界前的统一前置——避免与动画小步交错改写托盘位姿/引擎场景。"""
        self._stop_event.set()
        async with self._anim_lock:
            pass
