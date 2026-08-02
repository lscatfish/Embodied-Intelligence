from embodied_agent.robot.operation_gate import RobotOperationBusyError, RobotOperationGate


def test_operation_gate_excludes_other_owner_and_allows_same_session() -> None:
    gate = RobotOperationGate()

    gate.acquire("placement")
    gate.acquire("placement")

    assert gate.owner == "placement"
    assert gate.busy_for("agent") is True
    try:
        gate.acquire("agent")
    except RobotOperationBusyError as exc:
        assert exc.owner == "placement"
    else:
        raise AssertionError("另一个 owner 不应获得机械臂租约")

    gate.release("placement")
    gate.acquire("agent")
    assert gate.owner == "agent"
