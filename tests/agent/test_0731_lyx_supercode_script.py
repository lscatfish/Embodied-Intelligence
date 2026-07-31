from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = PROJECT_ROOT / "src/embodied_agent/robot/lua/0731LYX_SuperCode.aubo"


def load_script() -> str:
    return SCRIPT_PATH.read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    start_index = text.index(start)
    end_index = text.index(end, start_index)
    return text[start_index:end_index]


def test_motion_commands_use_arrival_confirmation_before_ok():
    text = load_script()

    assert "MOTION_ARRIVAL_TOLERANCE = 0.01" in text
    assert "MOTION_ARRIVAL_POLL_INTERVAL = 0.05" in text
    assert "MOTION_ARRIVAL_TIMEOUT = 25.0" in text
    assert "function joint_angle_error(actual, target)" in text
    assert "function is_joint_target_reached(target_joint)" in text
    assert "function execute_blocking_motion(target_joint, move_fn)" in text
    assert "move_fn(target_joint, true)" in text
    assert 'send_message("ERROR,MOTION_TIMEOUT")' in text

    absolute = section(text, "function execute_absolute_move", "function execute_relative_move")
    relative = section(text, "function execute_relative_move", 'print("TCP server script started")')
    rotate = section(text, 'elseif (command == "ROTATE_REL")', 'elseif (command == "DESCEND")')
    home = section(text, 'elseif (command == "HOME")', 'elseif (command == "GRIP")')

    assert "execute_blocking_motion(joint, move_fn)" in absolute
    assert "execute_blocking_motion(joint, move_line)" in relative
    assert "execute_blocking_motion(joint, move_line)" in rotate
    assert "execute_blocking_motion(home_joint, move_joint)" in home

    for command_section in (absolute, relative, rotate, home):
        assert command_section.index("execute_blocking_motion") < command_section.index('send_message("OK")')
        assert 'send_message("ERROR,MOTION_TIMEOUT")' in command_section


def test_suction_uses_verified_tool_output_and_stabilization_delay():
    text = load_script()
    grip = section(text, 'elseif (command == "GRIP")', 'elseif (command == "RELEASE")')
    release = section(text, 'elseif (command == "RELEASE")', 'elseif (command == "GETPOSE")')

    assert 'SUCTION_IO_NAME = "T_DI/O_01"' in text
    assert "SUCTION_GRIP_LEVEL = 1" in text
    assert "SUCTION_RELEASE_LEVEL = 0" in text
    assert "SUCTION_GRIP_DELAY = 0.5" in text
    assert "SUCTION_RELEASE_DELAY = 0.5" in text

    assert "SUCTION_GRIP_LEVEL" in grip
    assert "sleep(SUCTION_GRIP_DELAY)" in grip
    assert grip.index("sleep(SUCTION_GRIP_DELAY)") < grip.index('send_message("OK")')

    assert "SUCTION_RELEASE_LEVEL" in release
    assert "sleep(SUCTION_RELEASE_DELAY)" in release
    assert release.index("sleep(SUCTION_RELEASE_DELAY)") < release.index('send_message("OK")')


def test_stop_failure_does_not_report_ok():
    text = load_script()
    stop = section(text, 'elseif (command == "STOP")', 'print("CMD error: UNKNOWN_CMD: "')
    success_branch = section(stop, "if (stop_ok) then", "else")
    failure_branch = section(stop, "\n                    else\n", 'print("STOP complete")')

    assert 'send_message("OK")' in success_branch
    assert 'send_message("ERROR,STOP_FAILED")' not in success_branch
    assert 'send_message("ERROR,STOP_FAILED")' in failure_branch
    assert 'send_message("OK")' not in failure_branch


def test_adjustable_parameters_are_grouped_before_functions():
    text = load_script()
    config = text[: text.index("function string.split")]

    expected_parameters = (
        "LISTEN_PORT",
        "PC_IP",
        "MOTION_ARRIVAL_TOLERANCE",
        "MOTION_ARRIVAL_POLL_INTERVAL",
        "MOTION_ARRIVAL_TIMEOUT",
        "SUCTION_IO_NAME",
        "SUCTION_GRIP_LEVEL",
        "SUCTION_RELEASE_LEVEL",
        "SUCTION_GRIP_DELAY",
        "SUCTION_RELEASE_DELAY",
        "LIGHT_IO_NAME",
        "JOINT_MAX_VELOCITY",
        "JOINT_MAX_ACCELERATION",
        "END_MAX_VELOCITY",
        "END_MAX_ACCELERATION",
    )

    assert "-- 用户可调参数区" in config
    for parameter in expected_parameters:
        assert parameter in config

    assert "HOME 位置在脚本启动时记录" in config
    assert "首次调试必须使用低速" in config


def test_motion_profile_uses_named_parameters():
    text = load_script()

    assert "set_joint_maxvelc(JOINT_MAX_VELOCITY)" in text
    assert "set_joint_maxacc(JOINT_MAX_ACCELERATION)" in text
    assert "set_end_maxvelc(END_MAX_VELOCITY)" in text
    assert "set_end_maxacc(END_MAX_ACCELERATION)" in text


def test_five_speed_gears_scale_velocity_only():
    text = load_script()

    for definition in (
        "VERY_SLOW = 0.25",
        "SLOW = 0.50",
        "MEDIUM = 1.00",
        "FAST = 1.50",
        "VERY_FAST = 2.00",
    ):
        assert definition in text

    apply_section = section(text, "function apply_speed_gear", "function parse_pose_fields")
    assert "set_joint_maxvelc" in apply_section
    assert "set_end_maxvelc" in apply_section
    assert "set_joint_maxacc" not in apply_section
    assert "set_end_maxacc" not in apply_section


def test_motion_commands_accept_optional_gear_and_reject_bad_gear():
    text = load_script()

    assert "MOTION_GEAR_FIELD_INDEX" in text
    assert 'DEFAULT_SPEED_GEAR = "MEDIUM"' in text
    assert 'return false, "BAD_SPEED_GEAR"' in text
    assert 'send_message("ERROR,BAD_SPEED_GEAR")' in text

    dispatch = section(text, 'print("CMD dispatch: "', 'elseif (command == "GRIP")')
    assert dispatch.index("apply_speed_gear") < dispatch.index('if (command == "MOVEJ")')


def test_all_motion_commands_have_optional_gear_field_indexes():
    text = load_script()
    gear_fields = section(text, "MOTION_GEAR_FIELD_INDEX = {", "NUMERIC_FIELD_START = {")

    for definition in (
        "MOVEJ = 9",
        "MOVEL = 9",
        "MOVE_REL = 5",
        "ROTATE_REL = 5",
        "DESCEND = 3",
        "ASCEND = 3",
        "HOME = 2",
    ):
        assert definition in gear_fields
