"""仿真器安装参数文件（simulator.yaml）加载测试（ADR 0018）。

外部行为：文件缺失 → 内置默认（相机 dx=0.10 占位）；部分字段 → 缺省字段回落默认；
完整文件 → 全量生效；未知键/非法 YAML → 报错不兜底。
"""

import pytest

from simulator.errors import SimulatorError
from simulator.mount import CAMERA_DX_DEFAULT, ToolheadMount, load_toolhead_mount
from simulator.spring import SUCTION_REST_LENGTH


def test_missing_file_returns_builtin_defaults(tmp_path) -> None:
    mount = load_toolhead_mount(tmp_path / "simulator.yaml")
    assert mount == ToolheadMount()
    # 占位默认：相机 dx=0.10（待真机实测替换），吸盘静止长度 0.06
    assert mount.camera_dx == pytest.approx(CAMERA_DX_DEFAULT)
    assert mount.suction_rest_length == pytest.approx(SUCTION_REST_LENGTH)


def test_partial_file_falls_back_to_defaults(tmp_path) -> None:
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dy: 0.03\n", encoding="utf-8")
    mount = load_toolhead_mount(path)
    assert mount.camera_dy == pytest.approx(0.03)
    assert mount.camera_dx == pytest.approx(CAMERA_DX_DEFAULT)
    assert mount.camera_dz == pytest.approx(0.0)
    assert mount.suction_tilt_sx == pytest.approx(0.0)


def test_full_file_applies_all_fields(tmp_path) -> None:
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "camera:\n"
        "  dx: 0.08\n"
        "  dy: -0.02\n"
        "  dz: 0.05\n"
        "  rx: 0.01\n"
        "  ry: -0.03\n"
        "suction:\n"
        "  mount_drop: 0.02\n"
        "  tilt_sx: 0.005\n"
        "  tilt_sy: -0.004\n"
        "  rest_length: 0.07\n",
        encoding="utf-8",
    )
    mount = load_toolhead_mount(path)
    assert mount == ToolheadMount(
        camera_dx=0.08,
        camera_dy=-0.02,
        camera_dz=0.05,
        camera_rx=0.01,
        camera_ry=-0.03,
        suction_mount_drop=0.02,
        suction_tilt_sx=0.005,
        suction_tilt_sy=-0.004,
        suction_rest_length=0.07,
    )


def test_unknown_key_raises(tmp_path) -> None:
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dx: 0.1\n  bogus: 1.0\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="bogus"):
        load_toolhead_mount(path)


def test_bool_value_rejected(tmp_path) -> None:
    """YAML 布尔值（`dx: true`）不是数值——bool 是 int 子类，必须显式拒绝。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dx: true\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="dx"):
        load_toolhead_mount(path)


def test_malformed_yaml_raises(tmp_path) -> None:
    path = tmp_path / "simulator.yaml"
    path.write_text("camera: [unclosed\n", encoding="utf-8")
    with pytest.raises(SimulatorError):
        load_toolhead_mount(path)


# ---------- 接线：default_world 应用安装参数 ----------


def test_default_world_applies_mount() -> None:
    """default_world(mount=...)：相机五参数进 ToolHead，吸盘三参数进弹簧模型。"""
    import math

    from simulator import default_world

    mount = ToolheadMount(
        camera_dx=0.08,
        camera_dy=-0.02,
        camera_dz=0.05,
        camera_rx=0.01,
        camera_ry=-0.03,
        suction_mount_drop=0.02,
        suction_tilt_sx=0.005,
        suction_tilt_sy=-0.004,
        suction_rest_length=0.07,
    )
    world = default_world(mount=mount)
    toolhead = world.toolhead
    assert (toolhead.camera_dx, toolhead.camera_dy, toolhead.camera_dz) == (0.08, -0.02, 0.05)
    assert (toolhead.camera_rx, toolhead.camera_ry) == (0.01, -0.03)
    assert toolhead.spring.mount_drop == pytest.approx(0.02)
    assert toolhead.spring.rest_length == pytest.approx(0.07)
    # 轴向量按倾角解算（Z-Y-X 序 yaw=0 作用于 (0,0,1)）：x = sin(sy)·cos(sx)
    axis = toolhead.spring.axis_local()
    assert axis[0] == pytest.approx(math.sin(-0.004) * math.cos(0.005), abs=1e-12)
    assert axis[1] == pytest.approx(-math.sin(0.005), abs=1e-12)


def test_default_world_default_mount_uses_placeholder_camera_dx() -> None:
    from simulator import default_world

    world = default_world()
    assert world.toolhead.camera_dx == pytest.approx(CAMERA_DX_DEFAULT)
