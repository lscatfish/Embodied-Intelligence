# SPDX-License-Identifier: Apache-2.0
"""统一运动控制 hub 单测（issue #667 期 4a 起步、4c 终态）。

L1 服务对象测试：`MotionControlHub` 是无 I/O 的纯状态机，直接 import 生产类，
无替身。锁四组语义：激活互斥/幂等/释放权属/require 入口闸；4c 终态新增
僵持/断线自动释放（会话模块 liveness 回调 + debug 心跳租约 + 启动宽限）。
时间行程经构造注入 `now` 可控（不真等超时）。
"""

from __future__ import annotations

import pytest

from embodied_agent.robot.motion_hub import (
    MOTION_MODULE_IDS,
    MotionBusyError,
    MotionControlHub,
)


class FakeClock:
    """可控单调时钟行程（秒）。"""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _hub(*, grace: float = 30.0, lease: float = 10.0, clock: FakeClock | None = None) -> MotionControlHub:
    clock = clock or FakeClock()
    return MotionControlHub(stale_grace_seconds=grace, debug_lease_seconds=lease, now=clock)


class TestActivate:
    """activate：互斥 + 幂等 + 词表校验 + force 接管。"""

    def test_activate_is_idempotent_for_same_module(self):
        hub = MotionControlHub()
        hub.activate("debug")
        hub.activate("debug")
        assert hub.active == "debug"

    def test_activate_conflict_raises_with_active_id(self):
        hub = MotionControlHub()
        hub.activate("homography")
        with pytest.raises(MotionBusyError) as exc_info:
            hub.activate("debug")
        assert exc_info.value.active_id == "homography"
        assert "homography" in str(exc_info.value)  # 报文含当前激活者 ID

    def test_activate_unknown_module_rejected(self):
        hub = MotionControlHub()
        with pytest.raises(ValueError, match="未注册的运动模块"):
            hub.activate("nonexistent")

    def test_force_takeover_preempts_active_module(self):
        hub = MotionControlHub()
        hub.activate("homography")
        hub.activate("debug", force=True)
        assert hub.active == "debug"

    def test_module_vocabulary_contains_all_known_modules(self):
        # issue #735：新增 tool（杯尖偏心工具标定，jog 白名单成员）；homography 保留
        # 模块 ID（会话仍可激活占锁），仅退出 jog 白名单；
        # placement 随手动六自由度校正机制整套退役（issue #594）
        assert set(MOTION_MODULE_IDS) == {
            "debug",
            "homography",
            "verticality",
            "tool",
            "compensation",
            "agent",
        }


class TestDeactivate:
    """deactivate：仅持有者释放。"""

    def test_deactivate_by_holder_clears_active(self):
        hub = MotionControlHub()
        hub.activate("debug")
        hub.deactivate("debug")
        assert hub.active is None

    def test_deactivate_by_non_holder_is_noop(self):
        hub = MotionControlHub()
        hub.activate("homography")
        hub.deactivate("debug")
        assert hub.active == "homography"

    def test_deactivate_unknown_module_rejected(self):
        hub = MotionControlHub()
        hub.activate("debug")
        hub.deactivate("debug")  # 词表内模块持有者释放
        assert hub.active is None
        with pytest.raises(ValueError, match="未注册的运动模块"):
            MotionControlHub().deactivate("nonexistent")


class TestRequire:
    """require：运动端点入口闸。"""

    def test_require_passes_for_holder(self):
        hub = MotionControlHub()
        hub.activate("debug")
        hub.require("debug")  # 不抛即通过

    def test_require_when_idle_reports_no_active(self):
        hub = MotionControlHub()
        with pytest.raises(MotionBusyError) as exc_info:
            hub.require("debug")
        assert exc_info.value.active_id is None
        assert str(exc_info.value) == "运动控制尚未激活任何模块"

    def test_require_when_other_module_active_reports_holder(self):
        hub = MotionControlHub()
        hub.activate("homography")
        with pytest.raises(MotionBusyError) as exc_info:
            hub.require("debug")
        assert exc_info.value.active_id == "homography"


class TestDebugLeaseAutoRelease:
    """debug 心跳租约（4c 断线自动释放）：页面轮询活性即心跳，超时判死。"""

    def test_lease_expiry_releases_on_next_entry(self):
        clock = FakeClock()
        hub = _hub(clock=clock)
        hub.activate("debug")
        assert hub.reconcile() is None  # 宽限 + 租约内：不释放
        clock.advance(11.0)  # 超过租约（10s），未续心跳 = 页面已不在场
        assert hub.reconcile() == "debug"
        assert hub.active is None

    def test_heartbeat_renews_lease(self):
        clock = FakeClock()
        hub = _hub(clock=clock)
        hub.activate("debug")
        clock.advance(6.0)
        hub.heartbeat("debug")  # 页面轮询一拍（250ms 级，此处任意间隔 < 租约）
        clock.advance(6.0)  # 距最近心跳 6s < 租约 10s
        assert hub.reconcile() is None
        assert hub.active == "debug"

    def test_lease_expiry_unblocks_other_module_activate(self):
        clock = FakeClock()
        hub = _hub(clock=clock)
        hub.activate("debug")
        clock.advance(31.0)  # 超宽限且超租约
        hub.activate("homography")  # 冲突路径先校正：debug 判死自动释放
        assert hub.active == "homography"

    def test_heartbeat_only_defined_for_debug(self):
        hub = MotionControlHub()
        with pytest.raises(ValueError, match="仅对 debug"):
            hub.heartbeat("homography")


class TestSessionLivenessAutoRelease:
    """会话模块僵持释放（4c）：判死唯一判据 = 持有者 liveness probe。"""

    def test_dead_session_holder_released_after_grace(self):
        clock = FakeClock()
        hub = _hub(clock=clock)
        hub.activate("verticality")
        hub.register_liveness("verticality", lambda: False)  # 无活跃会话（僵持）
        assert hub.reconcile() is None  # 宽限期内（启动窗口）不释放
        clock.advance(31.0)  # 过宽限
        assert hub.reconcile() == "verticality"
        assert hub.active is None

    def test_dead_holder_unblocks_other_module_activate(self):
        clock = FakeClock()
        hub = _hub(clock=clock)
        hub.activate("verticality")
        hub.register_liveness("verticality", lambda: False)
        clock.advance(31.0)
        hub.activate("verticality")  # 冲突路径先校正 → 僵持者被释放
        assert hub.active == "verticality"

    def test_active_session_is_never_released(self):
        clock = FakeClock()
        hub = _hub(clock=clock)
        active = {"alive": True}
        hub.activate("verticality")
        hub.register_liveness("verticality", lambda: active["alive"])
        clock.advance(3600.0)  # 活跃会话持有一小时
        assert hub.reconcile() is None  # probe True：绝不释放
        with pytest.raises(MotionBusyError):  # 他方 activate 仍被拒
            hub.activate("debug")

    def test_unregistered_probe_keeps_holder(self):
        # 未注册 liveness 的模块（如组合根未接线形态）不判死——宁占勿误放
        clock = FakeClock()
        hub = _hub(clock=clock)
        hub.activate("compensation")
        clock.advance(3600.0)
        assert hub.reconcile() is None
        assert hub.active == "compensation"

    def test_register_liveness_rejects_unknown_module(self):
        hub = MotionControlHub()
        with pytest.raises(ValueError, match="未注册的运动模块"):
            hub.register_liveness("nonexistent", lambda: True)

    def test_holder_without_probe_lease_does_not_apply(self):
        # debug 租约只对 debug 模块生效：会话模块无心跳依赖（后台跑也算活跃）
        clock = FakeClock()
        hub = _hub(clock=clock)
        hub.activate("homography")
        hub.register_liveness("homography", lambda: True)
        clock.advance(3600.0)  # 远超 debug 租约时长
        assert hub.reconcile() is None


class TestLatch:
    """闩锁（工包 F，issue #1815）：ERROR 停留的占用保持，仅 unlatch 解除。"""

    def test_latch_holds_agent_and_cannot_be_deactivated(self):
        """闩住 agent 后常规 deactivate 无效（收尾回调不得绕闩释放）。"""
        hub = MotionControlHub()
        hub.activate("agent")
        hub.latch("agent", reason="持块异常")

        hub.deactivate("agent")

        assert hub.active == "agent"
        assert hub.latched == "agent"

    def test_latch_blocks_activate_even_with_force(self):
        """force 强制接管不可绕闩：debug/新任务在闩在场均被拒。"""
        hub = MotionControlHub()
        hub.activate("agent")
        hub.latch("agent", reason="持块异常")

        with pytest.raises(MotionBusyError) as exc_info:
            hub.activate("debug", force=True)

        assert exc_info.value.active_id == "agent"
        assert "闩锁" in str(exc_info.value)
        assert hub.active == "agent"

    def test_latch_survives_dead_liveness_reconcile(self):
        """闩锁占用不判死：liveness 报死 + 宽限过尽也不自动释放。"""
        clock = FakeClock()
        hub = _hub(grace=30.0, clock=clock)
        hub.activate("agent")
        hub.register_liveness("agent", lambda: False)
        hub.latch("agent", reason="持块异常")

        clock.advance(60.0)  # 远超宽限
        assert hub.reconcile() is None
        assert hub.active == "agent"

    def test_unlatch_releases_and_unblocks(self):
        """unlatch（显式复位成功）释放占用，后续模块可正常激活。"""
        hub = MotionControlHub()
        hub.activate("agent")
        hub.latch("agent", reason="持块异常")

        hub.unlatch("agent")

        assert hub.active is None
        assert hub.latched is None
        hub.activate("debug")  # 不再拒绝

    def test_unlatch_by_other_module_is_noop(self):
        """非闩模块的 unlatch 不影响闩（解锁权属显式复位链路）。"""
        hub = MotionControlHub()
        hub.activate("agent")
        hub.latch("agent", reason="持块异常")

        hub.unlatch("debug")

        assert hub.latched == "agent"
        assert hub.active == "agent"

    def test_latch_is_idempotent_and_renews_reason(self):
        """重复 latch 幂等（刷新原因），闩状态不丢。"""
        hub = MotionControlHub()
        hub.activate("agent")
        hub.latch("agent", reason="第一次")
        hub.latch("agent", reason="第二次")

        assert hub.latched == "agent"
