"""统一运动控制 hub 单测（issue #667 期 4a）。

L1 服务对象测试：`MotionControlHub` 是无 I/O 的纯状态机，直接 import 生产类，
无替身。锁四组语义：激活互斥/幂等/释放权属/require 入口闸；兼容面
（acquire/release/busy_for/owner）与 `RobotOperationGate` 语义逐位等价——
共存方式 A 依赖这一点让 7 个会话调用点零改动。
"""

from __future__ import annotations

import pytest

from embodied_agent.robot.motion_hub import (
    MOTION_MODULE_IDS,
    MotionBusyError,
    MotionControlHub,
)
from embodied_agent.robot.operation_gate import RobotOperationBusyError, RobotOperationGate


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
        assert "尚未激活" in str(exc_info.value)
        # owner 与 message 语义一致（不覆写 args）：owner 即激活态描述
        assert exc_info.value.owner == "未激活"
        assert str(exc_info.value) == "运动控制尚未激活任何模块"

    def test_require_when_other_module_active_reports_holder(self):
        hub = MotionControlHub()
        hub.activate("homography")
        with pytest.raises(MotionBusyError) as exc_info:
            hub.require("debug")
        assert exc_info.value.active_id == "homography"

    def test_module_vocabulary_contains_all_known_modules(self):
        assert set(MOTION_MODULE_IDS) == {
            "debug",
            "homography",
            "plane",
            "placement",
            "verticality",
            "compensation",
            "agent",
        }


class TestMotionBusyErrorCompatibility:
    """MotionBusyError 与既有 except 点的兼容形态。"""

    def test_is_subclass_of_robot_operation_busy_error(self):
        # 会话服务/gui 路由本期零改动：except RobotOperationBusyError 必须仍能捕获
        assert issubclass(MotionBusyError, RobotOperationBusyError)

    def test_exposes_owner_attribute_like_gate_error(self):
        hub = MotionControlHub()
        hub.activate("placement")
        try:
            hub.require("agent")
        except RobotOperationBusyError as exc:  # 既有捕获形态
            assert exc.owner == "placement"


class TestGateCompatSurface:
    """兼容面（共存方式 A）：acquire/release/busy_for/owner 与 gate 语义逐位等价。"""

    def test_acquire_same_owner_idempotent_like_gate(self):
        hub = MotionControlHub()
        gate = RobotOperationGate()
        hub.acquire("placement")
        hub.acquire("placement")
        gate.acquire("placement")
        gate.acquire("placement")
        assert hub.owner == gate.owner == "placement"

    def test_acquire_conflict_raises_same_as_gate(self):
        hub = MotionControlHub()
        hub.acquire("placement")
        with pytest.raises(MotionBusyError) as hub_exc:
            hub.acquire("agent")
        assert hub_exc.value.active_id == "placement"

    def test_acquire_accepts_unregistered_owner_like_gate(self):
        # gate 语义：owner 为任意字符串（历史 debug:{task_id} 请求级租约）；
        # 兼容面不校验词表，只有 activate 走词表校验
        hub = MotionControlHub()
        hub.acquire("debug:140234")
        assert hub.owner == "debug:140234"

    def test_release_by_non_holder_is_noop_like_gate(self):
        hub = MotionControlHub()
        hub.acquire("placement")
        hub.release("agent")
        assert hub.owner == "placement"
        hub.release("placement")
        assert hub.owner is None

    def test_busy_for_matches_gate_semantics(self):
        hub = MotionControlHub()
        gate = RobotOperationGate()
        hub.acquire("placement")
        gate.acquire("placement")
        assert hub.busy_for("placement") == gate.busy_for("placement") is False
        assert hub.busy_for("agent") == gate.busy_for("agent") is True

    def test_compat_surface_writes_shared_state_with_activate(self):
        # 兼容面与新语义写同一份状态：会话 acquire 后 /motion/active 立即可见
        hub = MotionControlHub()
        hub.acquire("homography")
        assert hub.active == "homography"
        hub.deactivate("homography")
        assert hub.active is None
