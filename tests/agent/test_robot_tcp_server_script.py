from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = PROJECT_ROOT / "src/embodied_agent/robot/lua/robot_tcp_server.aubo"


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

    assert "execute_blocking_motion(joint, move_fn)" in absolute
    assert "execute_blocking_motion(joint, move_line)" in relative
    assert "execute_blocking_motion(joint, move_line)" in rotate

    for command_section in (absolute, relative, rotate):
        assert command_section.index("execute_blocking_motion") < command_section.index('send_message("OK")')
        assert 'send_message("ERROR,MOTION_TIMEOUT")' in command_section


def test_home_command_and_startup_capture_removed():
    """issue #238：HOME 命令与启动捕获块已整体移除（死码清理）。"""
    text = load_script()

    assert 'elseif (command == "HOME")' not in text
    assert "home_joint" not in text
    assert "startup_waypoint" not in text
    assert "HOME 位置在脚本启动时记录" not in text
    assert "HOME" not in text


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

    assert "首次调试必须使用低速" in config


def test_motion_profile_uses_named_parameters():
    text = load_script()

    assert "set_joint_maxvelc(JOINT_MAX_VELOCITY)" in text
    assert "set_joint_maxacc(JOINT_MAX_ACCELERATION)" in text
    assert "set_end_maxvelc(END_MAX_VELOCITY)" in text
    assert "set_end_maxacc(END_MAX_ACCELERATION)" in text


def test_five_motion_profiles_set_velocity_and_acceleration():
    text = load_script()

    for definition in (
        "VERY_SLOW = {joint_velocity = 0.05, joint_acceleration = 0.075, end_velocity = 0.025, end_acceleration = 0.05}",
        "SLOW = {joint_velocity = 0.10, joint_acceleration = 0.15, end_velocity = 0.05, end_acceleration = 0.10}",
        "MEDIUM = {joint_velocity = 0.20, joint_acceleration = 0.30, end_velocity = 0.10, end_acceleration = 0.20}",
        "FAST = {joint_velocity = 0.40, joint_acceleration = 0.60, end_velocity = 0.20, end_acceleration = 0.40}",
        "VERY_FAST = {joint_velocity = 0.80, joint_acceleration = 1.20, end_velocity = 0.40, end_acceleration = 0.80}",
    ):
        assert definition in text

    apply_section = section(text, "function apply_motion_profile", "function format_motion_profiles")
    assert "set_joint_maxvelc" in apply_section
    assert "set_end_maxvelc" in apply_section
    assert "set_joint_maxacc" in apply_section
    assert "set_end_maxacc" in apply_section


def test_motion_profiles_query_returns_five_four_parameter_profiles():
    text = load_script()
    format_section = section(text, "function format_motion_profiles", "function parse_pose_fields")

    assert 'local fields = {"MOTION_PROFILES"}' in format_section
    assert "MOTION_PROFILE_ORDER" in format_section
    for field in ("joint_velocity", "joint_acceleration", "end_velocity", "end_acceleration"):
        assert field in format_section
    assert 'GET_MOTION_PROFILES = 1' in text
    assert 'elseif (command == "GET_MOTION_PROFILES")' in text


def test_motion_commands_accept_optional_gear_and_reject_bad_gear():
    text = load_script()

    assert "MOTION_GEAR_FIELD_INDEX" in text
    assert 'DEFAULT_SPEED_GEAR = "MEDIUM"' in text
    assert 'return false, "BAD_SPEED_GEAR"' in text
    assert 'send_message("ERROR,BAD_SPEED_GEAR")' in text

    dispatch = section(text, 'print("CMD dispatch: "', 'elseif (command == "GRIP")')
    assert dispatch.index("apply_motion_profile") < dispatch.index('if (command == "MOVEJ")')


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
    ):
        assert definition in gear_fields
