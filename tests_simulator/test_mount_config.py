"""仿真器安装参数文件（simulator.yaml）加载测试（ADR 0018 / issue #444 票 06）。

外部行为：文件缺失 → 内置默认（相机 dx=0.10 占位）；部分字段 → 缺省字段回落默认；
完整文件 → 全量生效；未知键/非法 YAML → 报错不兜底。`collision` 节（运动碰撞钳制
超限阈值，票 06）与工具头安装参数同文件加载、同白名单校验。
"""

import pytest

from simulator.config.mount import (
    CollisionLimits,
    ToolheadMount,
    load_camera_distortion,
    load_collision_limits,
    load_toolhead_mount,
)
from simulator.render.camera import NO_DISTORTION
from simulator.world.entities import CAMERA_DX_DEFAULT
from simulator.world.errors import SimulatorError
from simulator.world.spring import SUCTION_REST_LENGTH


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


# ---------- 运动碰撞钳制超限阈值（collision 节，issue #444 票 06） ----------


def test_collision_limits_missing_file_returns_defaults(tmp_path) -> None:
    limits = load_collision_limits(tmp_path / "simulator.yaml")
    assert limits == CollisionLimits()
    assert limits.max_penetration == pytest.approx(CollisionLimits().max_penetration)
    assert limits.max_contact_force == pytest.approx(CollisionLimits().max_contact_force)


def test_collision_limits_partial_file_falls_back(tmp_path) -> None:
    path = tmp_path / "simulator.yaml"
    path.write_text("collision:\n  max_penetration: 0.003\n", encoding="utf-8")
    limits = load_collision_limits(path)
    assert limits.max_penetration == pytest.approx(0.003)
    assert limits.max_contact_force == pytest.approx(CollisionLimits().max_contact_force)


def test_collision_limits_unknown_key_raises(tmp_path) -> None:
    path = tmp_path / "simulator.yaml"
    path.write_text("collision:\n  bogus: 1.0\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="bogus"):
        load_collision_limits(path)


def test_collision_limits_negative_rejected(tmp_path) -> None:
    path = tmp_path / "simulator.yaml"
    path.write_text("collision:\n  max_penetration: -1.0\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="非负"):
        load_collision_limits(path)


def test_collision_limits_bool_rejected(tmp_path) -> None:
    path = tmp_path / "simulator.yaml"
    path.write_text("collision:\n  max_penetration: true\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="max_penetration"):
        load_collision_limits(path)


def test_toolhead_mount_tolerates_collision_section(tmp_path) -> None:
    """工具头安装加载容忍 collision 节存在（同一文件、同一顶层白名单）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "collision:\n  max_penetration: 0.003\n  max_contact_force: 30.0\ncamera:\n  dx: 0.08\n",
        encoding="utf-8",
    )
    assert load_toolhead_mount(path) == ToolheadMount(camera_dx=0.08)
    assert load_collision_limits(path).max_contact_force == pytest.approx(30.0)


# ---------- 镜头畸变系数（camera 节 k1/k2/p1/p2/k3，issue #504） ----------


def test_camera_distortion_loaded(tmp_path) -> None:
    """camera 节含安装键 + 部分畸变键：畸变缺省回落 0，安装五键照常加载（不报未知键）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dx: 0.08\n  k1: -0.1\n  k3: 0.05\n", encoding="utf-8")
    assert load_camera_distortion(path) == (-0.1, 0.0, 0.0, 0.0, 0.05)
    assert load_toolhead_mount(path) == ToolheadMount(camera_dx=0.08)


def test_camera_distortion_defaults(tmp_path) -> None:
    """无 camera 节 / 文件缺失：返回 NO_DISTORTION 全 0。"""
    assert load_camera_distortion(tmp_path / "simulator.yaml") == NO_DISTORTION
    no_camera = tmp_path / "no_camera.yaml"
    no_camera.write_text("collision:\n  max_penetration: 0.005\n", encoding="utf-8")
    assert load_camera_distortion(no_camera) == NO_DISTORTION


def test_camera_distortion_rejects_invalid(tmp_path) -> None:
    """非法畸变键：bool 非数值 → SimulatorError；未知键（k4）→ SimulatorError（含未知键信息）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  k1: true\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="k1"):
        load_camera_distortion(path)
    path2 = tmp_path / "simulator.yaml"
    path2.write_text("camera:\n  k1: -0.1\n  k4: 0.0\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="k4"):
        load_camera_distortion(path2)
