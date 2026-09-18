# SPDX-License-Identifier: Apache-2.0
"""robot_tcp_server_hold.aubo 契约测试：真空保持阀 T_DI/O_00 与主路 T_DI/O_01 并行驱动。"""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = PROJECT_ROOT / "src/embodied_agent/robot/lua/robot_tcp_server_hold.aubo"


def load_script() -> str:
    return SCRIPT_PATH.read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    start_index = text.index(start)
    end_index = text.index(end, start_index)
    return text[start_index:end_index]


def test_hold_valve_parameters_defined_alongside_main_suction():
    text = load_script()

    assert 'SUCTION_IO_NAME = "T_DI/O_01"' in text
    assert 'SUCTION_HOLD_IO_NAME = "T_DI/O_00"' in text
    assert "SUCTION_HOLD_IO_TYPE = RobotIOType.RobotToolDO" in text
    assert "SUCTION_HOLD_GRIP_LEVEL = 0" in text
    assert "SUCTION_HOLD_RELEASE_LEVEL = 1" in text


def test_grip_drives_main_and_hold_valve_low_before_ok():
    text = load_script()
    grip = section(text, 'elseif (command == "GRIP")', 'elseif (command == "RELEASE")')

    assert "SUCTION_GRIP_LEVEL" in grip
    assert "SUCTION_HOLD_GRIP_LEVEL" in grip
    assert grip.index("SUCTION_HOLD_GRIP_LEVEL") < grip.index("sleep(SUCTION_GRIP_DELAY)")
    assert grip.index("sleep(SUCTION_GRIP_DELAY)") < grip.index('send_message("OK")')


def test_release_drives_main_and_hold_valve_high_before_ok():
    text = load_script()
    release = section(text, 'elseif (command == "RELEASE")', 'elseif (command == "GETPOSE")')

    assert "SUCTION_RELEASE_LEVEL" in release
    assert "SUCTION_HOLD_RELEASE_LEVEL" in release
    assert release.index("SUCTION_HOLD_RELEASE_LEVEL") < release.index("sleep(SUCTION_RELEASE_DELAY)")
    assert release.index("sleep(SUCTION_RELEASE_DELAY)") < release.index('send_message("OK")')
