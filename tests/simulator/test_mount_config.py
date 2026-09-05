# SPDX-License-Identifier: Apache-2.0
"""仿真器安装参数文件（simulator.yaml）加载测试（ADR 0018 / issue #444 票 06）。

外部行为：文件缺失 → 内置默认（相机 dx=0.10 占位）；部分字段 → 缺省字段回落默认；
完整文件 → 全量生效；未知键/非法 YAML → 报错不兜底。`collision` 节（运动碰撞钳制
超限阈值，票 06）与工具头安装参数同文件加载、同白名单校验。
"""

import pytest
import yaml
from render_testkit import webgl_available

from simulator.config.mount import (
    DEFAULT_LIGHTING,
    DEFAULT_LIGHTING_ACTIVE,
    DEFAULT_MATERIALS,
    DEFAULT_OPTIX_PROFILE,
    DEFAULT_PT_SAMPLES,
    DEFAULT_RENDER_BACKEND,
    DEFAULT_RENDER_ENGINE,
    DEFAULT_TRAY_LINE_WIDTH_M,
    OPTIX_PROFILES,
    CollisionLimits,
    RenderConfig,
    ToolheadMount,
    WebGLRenderConfig,
    load_camera_distortion,
    load_collision_limits,
    load_lighting_config,
    load_materials,
    load_render_config,
    load_toolhead_mount,
    load_tray_print_line_width,
    migrate_legacy_knobs,
    save_camera_distortion,
    save_render_optix_profile,
    save_toolhead_mount,
    save_tray_print_line_width,
)
from simulator.render.camera import NO_DISTORTION
from simulator.store.profile_store import DEFAULT_PROFILE_NAME, ProfileStore, default_profile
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
        "  rz: 1.5708\n"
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
        camera_rz=1.5708,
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
    """default_world(mount=...)：相机六参数进 ToolHead，吸盘三参数进弹簧模型。"""
    import math

    from simulator.world.layout import default_world

    mount = ToolheadMount(
        camera_dx=0.08,
        camera_dy=-0.02,
        camera_dz=0.05,
        camera_rx=0.01,
        camera_ry=-0.03,
        camera_rz=1.5708,
        suction_mount_drop=0.02,
        suction_tilt_sx=0.005,
        suction_tilt_sy=-0.004,
        suction_rest_length=0.07,
    )
    world = default_world(mount=mount)
    toolhead = world.toolhead
    assert (toolhead.camera_dx, toolhead.camera_dy, toolhead.camera_dz) == (0.08, -0.02, 0.05)
    assert (toolhead.camera_rx, toolhead.camera_ry, toolhead.camera_rz) == (0.01, -0.03, 1.5708)
    assert toolhead.spring.mount_drop == pytest.approx(0.02)
    assert toolhead.spring.rest_length == pytest.approx(0.07)
    # 轴向量按倾角解算（Z-Y-X 序 yaw=0 作用于 (0,0,1)）：x = sin(sy)·cos(sx)
    axis = toolhead.spring.axis_local()
    assert axis[0] == pytest.approx(math.sin(-0.004) * math.cos(0.005), abs=1e-12)
    assert axis[1] == pytest.approx(-math.sin(0.005), abs=1e-12)


def test_default_world_default_mount_uses_placeholder_camera_dx() -> None:
    from simulator.world.layout import default_world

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


def test_save_toolhead_mount_roundtrip_preserves_distortion_keys(tmp_path) -> None:
    """save_toolhead_mount 写回保留 camera 节畸变键（round-trip，mount.py 承诺）。

    yaml 含安装六键（含 rz，issue #533）+ 畸变 k1/k3：load_toolhead_mount 正常加载
    （不报未知键）→ save_toolhead_mount 写回后重新读文件，k1/k3 原值保留且未被改写，
    rz 随安装键写回——面板调参不含畸变，写回只动安装六键，round-trip 天然保留畸变键。
    """
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "camera:\n  dx: 0.08\n  dy: -0.02\n  dz: 0.05\n  rx: 0.01\n  ry: -0.03\n  rz: 1.5708\n  k1: -0.1\n  k3: 0.05\n",
        encoding="utf-8",
    )
    mount = load_toolhead_mount(path)
    assert mount == ToolheadMount(
        camera_dx=0.08, camera_dy=-0.02, camera_dz=0.05, camera_rx=0.01, camera_ry=-0.03, camera_rz=1.5708
    )
    save_toolhead_mount(mount, path)
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert saved["camera"]["rz"] == pytest.approx(1.5708)
    assert saved["camera"]["k1"] == pytest.approx(-0.1)
    assert saved["camera"]["k3"] == pytest.approx(0.05)


# ---------- 畸变系数写回（save_camera_distortion，#795 面板畸变调参「保存」） ----------


def test_save_camera_distortion_roundtrip_preserves_comments_and_other_keys(tmp_path) -> None:
    """畸变保存写回（#795）：五键按 OpenCV 次序落 yaml，注释/安装键/其他节原样保留
    （ruamel round-trip），写回后 load_camera_distortion 读回同值。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "# 顶注释\ncamera:\n  dx: 0.08  # 安装键行内注释\n  k1: 0.0\nsuction:\n  rest_length: 0.06\n",
        encoding="utf-8",
    )
    save_camera_distortion((-0.2, 0.05, 0.001, -0.002, 0.01), path)
    text = path.read_text(encoding="utf-8")
    assert "顶注释" in text and "行内注释" in text
    saved = yaml.safe_load(text)
    # 五键全量写回（缺省的 k2/p1/p2/k3 补齐），次序由 load 对拍
    assert load_camera_distortion(path) == (-0.2, 0.05, 0.001, -0.002, 0.01)
    assert saved["camera"]["dx"] == pytest.approx(0.08)  # 安装键不动（mount 保存的职责）
    assert saved["suction"]["rest_length"] == pytest.approx(0.06)  # 其他节不动


def test_save_camera_distortion_creates_missing_file(tmp_path) -> None:
    """文件缺失 → 新建（只含 camera 节五畸变键），读回同值。"""
    path = tmp_path / "sub" / "simulator.yaml"
    save_camera_distortion((0.1, 0.0, 0.0, 0.0, 0.0), path)
    assert load_camera_distortion(path) == (0.1, 0.0, 0.0, 0.0, 0.0)


def test_save_camera_distortion_rejects_wrong_length(tmp_path) -> None:
    """系数非 5 个 → ValueError（校验单一来源 = camera.validate_distortion，与
    VirtualCamera 构造同口径，不静默截断/补零）。"""
    with pytest.raises(ValueError, match="5"):
        save_camera_distortion((0.1, 0.2), tmp_path / "simulator.yaml")


# ---------- 托盘框线线宽（tray_print 节，#1350 面板可调 + 显式保存） ----------


def test_tray_line_width_missing_file_returns_default(tmp_path) -> None:
    """文件缺失/节缺省/键缺省 → 内置默认 0.2mm（DEFAULT_TRAY_LINE_WIDTH_M）。"""
    assert load_tray_print_line_width(tmp_path / "simulator.yaml") == DEFAULT_TRAY_LINE_WIDTH_M
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dx: 0.08\n", encoding="utf-8")
    assert load_tray_print_line_width(path) == DEFAULT_TRAY_LINE_WIDTH_M  # 节缺省
    path.write_text("tray_print:\n", encoding="utf-8")
    assert load_tray_print_line_width(path) == DEFAULT_TRAY_LINE_WIDTH_M  # 键缺省


def test_tray_line_width_roundtrip(tmp_path) -> None:
    """保存写回 tray_print 节（保留注释/其他节）→ load 读回同值。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("# 顶注释\ncamera:\n  dx: 0.08  # 行内注释\n", encoding="utf-8")
    save_tray_print_line_width(0.0003, path)
    text = path.read_text(encoding="utf-8")
    assert "顶注释" in text and "行内注释" in text
    assert yaml.safe_load(text)["camera"]["dx"] == pytest.approx(0.08)  # 其他节不动
    assert load_tray_print_line_width(path) == pytest.approx(0.0003)


def test_tray_line_width_out_of_range_rejected(tmp_path) -> None:
    """越界（0.1~0.6mm 外）/ 非数值：load 与 save 同源校验（validate_tray_line_width）
    抛 SimulatorError——不出现「能写进文件却读不回来」的值。"""
    path = tmp_path / "simulator.yaml"
    for bad in (0.00005, 0.001, "thin"):
        with pytest.raises(SimulatorError, match="tray_print.ring_line_width"):
            save_tray_print_line_width(bad, path)
        path.write_text(yaml.safe_dump({"tray_print": {"ring_line_width": bad}}), encoding="utf-8")
        with pytest.raises(SimulatorError, match="tray_print.ring_line_width"):
            load_tray_print_line_width(path)


def test_tray_print_unknown_key_rejected(tmp_path) -> None:
    """tray_print 节未知键 → SimulatorError（节子键白名单，各节 loader 同口径）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("tray_print:\n  ring_line_width: 0.0002\n  ink_color: black\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="tray_print"):
        load_tray_print_line_width(path)


# ---------- 光照定义（lighting 节，#923 / ADR 0025） ----------
#
# 语义：`lighting` 节是环境光/腕部光/阴影/PT 光参数唯一真相源（原 JS 常量表退役）；
# presets 空表/缺失取内置默认（非空全量替换、逐键完整校验）；active 必须能在最终
# 预设表内解析（未知 id 启动即抛错——Python 持有完整预设表）。


def test_lighting_config_missing_file_returns_defaults(tmp_path) -> None:
    """文件缺失 → 内置默认定义（原 JS 常量表原值搬迁）+ active default。"""
    config = load_lighting_config(tmp_path / "simulator.yaml")
    assert config.active == DEFAULT_LIGHTING_ACTIVE
    assert config.definition == DEFAULT_LIGHTING
    assert set(config.definition.presets) == {"default", "dim", "ambient_only"}


def test_lighting_config_empty_section_returns_defaults(tmp_path) -> None:
    """有 lighting 节但子键全缺省 → 内置默认定义。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("lighting:\n", encoding="utf-8")
    assert load_lighting_config(path) == load_lighting_config(tmp_path / "none.yaml")


def test_lighting_config_empty_presets_table_uses_builtin(tmp_path) -> None:
    """presets 空映射 → 内置默认预设表（换表 = 删键，不是空表）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("lighting:\n  presets: {}\n", encoding="utf-8")
    assert load_lighting_config(path).definition.presets == DEFAULT_LIGHTING.presets


def test_lighting_config_full_replacement_of_presets(tmp_path) -> None:
    """presets 非空 → 全量替换（不与内置表合并），active 引用新表内档位成功。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "lighting:\n"
        "  active: night\n"
        "  presets:\n"
        "    night:\n"
        '      ambient: { color: "0x101418", intensity: 0.05 }\n'
        '      sun: { color: "0xffffff", intensity: 0.0, position: [0.9, -0.9, 1.5], target: [-0.2, 0.0, 0.0], cast_shadow: false }\n',
        encoding="utf-8",
    )
    config = load_lighting_config(path)
    assert set(config.definition.presets) == {"night"}  # 全量替换（内置三档不在表内）
    assert config.active == "night"
    assert config.definition.presets["night"].ambient.intensity == pytest.approx(0.05)


def test_lighting_config_active_unknown_preset_raises(tmp_path) -> None:
    """active 引用的预设不在表内 → SimulatorError（预设引用校验，#923：不再放行等
    JS 出图报错）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("lighting:\n  active: morning\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="morning"):
        load_lighting_config(path)


def test_lighting_config_active_non_string_or_empty_raises(tmp_path) -> None:
    """active 非字符串/空串/纯空白 → SimulatorError（不静默回落默认）。"""
    for bad in ("active: 123", "active: true", 'active: ""', "active: '   '"):
        path = tmp_path / "simulator.yaml"
        path.write_text(f"lighting:\n  {bad}\n", encoding="utf-8")
        with pytest.raises(SimulatorError, match="active"):
            load_lighting_config(path)


def test_lighting_config_unknown_key_raises(tmp_path) -> None:
    """lighting 节存在未知子键 → SimulatorError（白名单 active/presets/wrist/shadow/pathtrace）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("lighting:\n  preset: dim\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="preset"):
        load_lighting_config(path)


def test_lighting_config_section_not_mapping_raises(tmp_path) -> None:
    """lighting 节不是键值映射（标量/列表）→ SimulatorError。"""
    for bad in ("lighting: dim", "lighting:\n  - a\n  - b\n"):
        path = tmp_path / "simulator.yaml"
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(SimulatorError, match="lighting"):
            load_lighting_config(path)


def test_lighting_config_preset_validation(tmp_path) -> None:
    """预设逐键完整校验：颜色格式 / 数值类型（bool 拒绝）/ 3 元向量 / cast_shadow
    bool / 缺键——坏档案当场抛错（不静默回落）。"""
    cases = [
        # 颜色非 "0xRRGGBB" 字符串
        'presets:\n  p1:\n    ambient: { color: "red", intensity: 0.5 }\n'
        '    sun: { color: "0xffffff", intensity: 1.0, position: [0, 0, 1], target: [0, 0, 0], cast_shadow: true }\n',
        # intensity bool（bool 是 int 子类，显式拒绝）
        'presets:\n  p1:\n    ambient: { color: "0xffffff", intensity: true }\n'
        '    sun: { color: "0xffffff", intensity: 1.0, position: [0, 0, 1], target: [0, 0, 0], cast_shadow: true }\n',
        # position 非 3 元
        'presets:\n  p1:\n    ambient: { color: "0xffffff", intensity: 0.5 }\n'
        '    sun: { color: "0xffffff", intensity: 1.0, position: [0, 1], target: [0, 0, 0], cast_shadow: true }\n',
        # cast_shadow 非 bool
        'presets:\n  p1:\n    ambient: { color: "0xffffff", intensity: 0.5 }\n'
        '    sun: { color: "0xffffff", intensity: 1.0, position: [0, 0, 1], target: [0, 0, 0], cast_shadow: 1 }\n',
        # 缺 sun 键
        'presets:\n  p1:\n    ambient: { color: "0xffffff", intensity: 0.5 }\n',
    ]
    for case in cases:
        path = tmp_path / "simulator.yaml"
        path.write_text(f"lighting:\n{case}", encoding="utf-8")
        with pytest.raises(SimulatorError):
            load_lighting_config(path)


def test_lighting_config_wrist_shadow_pathtrace_validation(tmp_path) -> None:
    """wrist/shadow/pathtrace 子节：出现即全量校验（未知键/类型错/bool 伪装整数拒绝）。"""
    bad_cases = [
        'wrist: { color: "0xfff2e0", intensity: 0.8, angle: 0.6, penumbra: 0.4, distance: 0.0, decay: 2.0, cast_shadow: true, shadow: { map_size: 1024, near: 0.05, far: 2.0, bias: -0.0003, normal_bias: 0.005 }, bogus: 1 }',
        "shadow: { map_size: 2048, bound: 0.9, near: 0.2, far: 3.5, bias: -0.0003, normal_bias: 0.005, bogus: 1 }",
        "pathtrace: { key_light_size: 0.5, env_intensity_scale: 0.65, key_intensity_scale: 6.5, bogus: 1 }",
        "shadow: { map_size: true, bound: 0.9, near: 0.2, far: 3.5, bias: -0.0003, normal_bias: 0.005 }",
    ]
    for case in bad_cases:
        path = tmp_path / "simulator.yaml"
        path.write_text(f"lighting:\n  {case}\n", encoding="utf-8")
        with pytest.raises(SimulatorError):
            load_lighting_config(path)


def test_lighting_config_custom_wrist_shadow_pathtrace(tmp_path) -> None:
    """wrist/shadow/pathtrace 自定义值全量读出（缺省键省略取内置默认的定义其余部分）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "lighting:\n"
        "  shadow: { map_size: 1024, bound: 1.2, near: 0.1, far: 4.0, bias: -0.0005, normal_bias: 0.01 }\n"
        "  pathtrace: { key_light_size: 0.8, env_intensity_scale: 0.5, key_intensity_scale: 5.0 }\n",
        encoding="utf-8",
    )
    config = load_lighting_config(path)
    assert config.definition.shadow.map_size == 1024
    assert config.definition.shadow.bound == pytest.approx(1.2)
    assert config.definition.pathtrace.key_light_size == pytest.approx(0.8)
    # 未自定义的 wrist 取内置默认
    assert config.definition.wrist == DEFAULT_LIGHTING.wrist


def test_lighting_config_tolerates_other_sections(tmp_path) -> None:
    """lighting 与 camera/collision 同文件加载互不干扰（同一顶层白名单）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "lighting:\n  active: ambient_only\ncamera:\n  dx: 0.08\ncollision:\n  max_penetration: 0.003\n",
        encoding="utf-8",
    )
    assert load_lighting_config(path).active == "ambient_only"
    assert load_toolhead_mount(path) == ToolheadMount(camera_dx=0.08)


def test_lighting_definition_payload_shape() -> None:
    """LightingDefinition.payload：snake_case 键与 yaml 一致（JS 消费契约）。"""
    payload = DEFAULT_LIGHTING.payload()
    assert set(payload) == {"presets", "wrist", "shadow", "pathtrace"}
    assert payload["presets"]["default"]["sun"]["cast_shadow"] is True
    assert payload["wrist"]["shadow"]["map_size"] == 1024
    assert payload["shadow"]["bound"] == pytest.approx(0.9)
    assert payload["pathtrace"]["env_intensity_scale"] == pytest.approx(0.65)


# ---------- 表面材质激活名（materials 节，issue #742 / #752 PR-3） ----------
#
# 语义：档案参数唯一数据源在仓库根 simulator_materials/*.json，Python 只存
# {surface: 档案名}——值只做「非空字符串」级别校验（镜像 load_lighting_preset
# 口径），档案是否存在/合法由 JS 侧 scene/materials.js 应用时校验；surface
# 白名单（table/tray_board）服务端单一来源在本模块（未知 surface 报错）。


def test_materials_missing_file_returns_defaults(tmp_path) -> None:
    """文件缺失 / 无 materials 节 / 节内无任何键 → 内置默认（table=painted_steel、
    tray_board=tray_default）。"""
    assert load_materials(tmp_path / "simulator.yaml") == DEFAULT_MATERIALS
    no_section = tmp_path / "no_section.yaml"
    no_section.write_text("camera:\n  dx: 0.08\n", encoding="utf-8")
    assert load_materials(no_section) == DEFAULT_MATERIALS
    empty_section = tmp_path / "empty.yaml"
    empty_section.write_text("materials:\n", encoding="utf-8")
    assert load_materials(empty_section) == DEFAULT_MATERIALS


def test_materials_loaded(tmp_path) -> None:
    """合法 materials 节 → 原样返回（surface → 档案名）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("materials:\n  table: white_paper\n  tray_board: tray_default\n", encoding="utf-8")
    assert load_materials(path) == {"table": "white_paper", "tray_board": "tray_default"}


def test_materials_partial_falls_back_to_default_per_surface(tmp_path) -> None:
    """部分 surface 指定 → 未指定的 surface 回落内置默认（部分指定语义，与安装参数同款）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("materials:\n  table: reflective\n", encoding="utf-8")
    assert load_materials(path) == {"table": "reflective", "tray_board": "tray_default"}


def test_materials_tolerates_other_sections(tmp_path) -> None:
    """materials 与 lighting/camera 同文件加载互不干扰（同一顶层白名单）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "materials:\n  table: white_paper\nlighting:\n  active: dim\ncamera:\n  dx: 0.08\n",
        encoding="utf-8",
    )
    assert load_materials(path)["table"] == "white_paper"
    assert load_lighting_config(path).active == "dim"
    assert load_toolhead_mount(path) == ToolheadMount(camera_dx=0.08)


def test_materials_unknown_surface_raises(tmp_path) -> None:
    """materials 节键不在 surface 白名单（table/tray_board）→ SimulatorError。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("materials:\n  slot: painted_steel\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="slot"):
        load_materials(path)


def test_materials_rejects_non_string_value(tmp_path) -> None:
    """值非字符串（数字/bool）→ SimulatorError（bool 是 int 子类，显式拒绝）。"""
    for bad in ("table: 123", "table: true"):
        path = tmp_path / "simulator.yaml"
        path.write_text(f"materials:\n  {bad}\n", encoding="utf-8")
        with pytest.raises(SimulatorError, match="table"):
            load_materials(path)


def test_materials_rejects_empty_string_value(tmp_path) -> None:
    """值空串/纯空白 → SimulatorError（不静默回落默认）。"""
    for bad in ('table: ""', "table: '   '"):
        path = tmp_path / "simulator.yaml"
        path.write_text(f"materials:\n  {bad}\n", encoding="utf-8")
        with pytest.raises(SimulatorError, match="table"):
            load_materials(path)


def test_materials_section_not_mapping_raises(tmp_path) -> None:
    """materials 节不是键值映射（标量/列表）→ SimulatorError。"""
    for bad in ("materials: painted_steel", "materials:\n  - table\n"):
        path = tmp_path / "simulator.yaml"
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(SimulatorError, match="materials"):
            load_materials(path)


def test_materials_allows_unknown_profile_name(tmp_path) -> None:
    """未知但非空字符串的档案名放行（镜像 lighting 口径：档案合法性由 JS 应用时校验）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("materials:\n  table: custom_material\n", encoding="utf-8")
    assert load_materials(path)["table"] == "custom_material"


# ---------- 渲染后端配置（render 节，#923 / ADR 0025 新 schema） ----------


def test_render_config_missing_file_returns_default(tmp_path) -> None:
    """文件缺失 → 内置默认（auto 后端 + pathtrace 引擎 + 默认采样数 + full_resolution 档）。

    缺省 backend=auto 自 #961 最终 commit 起（四档统一性能闸全绿；真实任务一
    三连读卡人工闸后补，失败回滚）；缺省 OptiX 档 = full_resolution（auto 首选
    默认档）。
    """
    config = load_render_config(tmp_path / "simulator.yaml")
    assert config == RenderConfig()
    assert config.backend == DEFAULT_RENDER_BACKEND == "auto"
    assert config.webgl.engine == DEFAULT_RENDER_ENGINE == "pathtrace"
    assert config.webgl.pt_samples == DEFAULT_PT_SAMPLES
    assert config.optix_profile == DEFAULT_OPTIX_PROFILE == "full_resolution"


def test_render_config_section_missing_returns_default(tmp_path) -> None:
    """有文件但无 render 节 → 默认。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dx: 0.1\n", encoding="utf-8")
    assert load_render_config(path) == RenderConfig()


def test_render_config_reads_nested_schema(tmp_path) -> None:
    """合法嵌套节 → 逐字段读出（backend/webgl.engine/webgl.pt_samples/optix.profile）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "render:\n"
        "  backend: webgl\n"
        "  webgl:\n"
        "    engine: raster\n"
        "    pt_samples: 32\n"
        "  optix:\n"
        "    profile: balanced\n",
        encoding="utf-8",
    )
    assert load_render_config(path) == RenderConfig(
        backend="webgl",
        webgl=WebGLRenderConfig(engine="raster", pt_samples=32),
        optix_profile="balanced",
    )


def test_render_config_partial_nested_falls_back(tmp_path) -> None:
    """嵌套节部分键缺省 → 缺省键回落默认（只写 backend 时 webgl/optix 全默认）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  backend: webgl\n", encoding="utf-8")
    config = load_render_config(path)
    assert config.webgl == WebGLRenderConfig()
    assert config.optix_profile == DEFAULT_OPTIX_PROFILE


def test_render_config_rejects_legacy_top_level_keys(tmp_path) -> None:
    """旧 schema（v1.0.0 不兼容删除，ADR 0025）：顶层 `engine` / `pt_samples` 键
    出现即拒绝（含新旧混合键）——不写迁移 shim、不警告降级。"""
    for content in (
        "render:\n  engine: pathtrace\n",
        "render:\n  pt_samples: 16\n",
        "render:\n  backend: webgl\n  engine: pathtrace\n",
    ):
        path = tmp_path / "simulator.yaml"
        path.write_text(content, encoding="utf-8")
        with pytest.raises(SimulatorError):
            load_render_config(path)


def test_render_config_rejects_unknown_backend(tmp_path) -> None:
    """backend 不在白名单（auto/optix/webgl，ADR 0025）→ SimulatorError。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  backend: vulkan\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="render.backend"):
        load_render_config(path)


def test_render_config_rejects_unknown_engine(tmp_path) -> None:
    """webgl.engine 不在白名单（raster/pathtrace）→ SimulatorError。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  webgl:\n    engine: raycast\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="render.webgl.engine"):
        load_render_config(path)


def test_render_config_rejects_bad_samples(tmp_path) -> None:
    """采样数非正整数（零/负/浮点/bool/字符串）→ SimulatorError。"""
    path = tmp_path / "simulator.yaml"
    for bad in ("0", "-4", "1.5", "true", "many"):
        path.write_text(f"render:\n  webgl:\n    pt_samples: {bad}\n", encoding="utf-8")
        with pytest.raises(SimulatorError, match="pt_samples"):
            load_render_config(path)


def test_render_config_rejects_unknown_optix_profile(tmp_path) -> None:
    """optix.profile 不在四档命名白名单（performance/balanced/quality/
    full_resolution，#961 档名定稿）→ SimulatorError。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  optix:\n    profile: ultra\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="optix.profile"):
        load_render_config(path)


def test_render_config_rejects_legacy_reference_profile(tmp_path) -> None:
    """旧名 reference 直接删除不保留别名（#961 / ADR 0025 决策 7）：明确报未知档
    引导迁移，不静默回落。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  optix:\n    profile: reference\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="optix.profile.*full_resolution"):
        load_render_config(path)


def test_render_config_rejects_unknown_key(tmp_path) -> None:
    """未知键 → SimulatorError（节白名单 backend/webgl/optix，不静默回落）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  quality: high\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="render"):
        load_render_config(path)


# ---------- OptiX 档位保存写回（#961 面板「保存」路径） ----------


def test_save_render_optix_profile_roundtrip_preserves_rest(tmp_path) -> None:
    """写回只动 render.optix.profile 一个键：backend/webgl、注释与其他节原样保留。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "# 顶层注释\n"
        "camera:\n"
        "  dx: 0.1  # 行内注释\n"
        "render:\n"
        "  backend: optix\n"
        "  webgl:\n"
        "    engine: raster\n"
        "    pt_samples: 8\n"
        "  optix:\n"
        "    profile: quality\n",
        encoding="utf-8",
    )
    save_render_optix_profile("balanced", path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["render"]["optix"]["profile"] == "balanced"  # 只写目标键
    assert data["render"]["backend"] == "optix"  # render 下其他键不动
    assert data["render"]["webgl"] == {"engine": "raster", "pt_samples": 8}
    assert data["camera"]["dx"] == 0.1  # 其他节不动
    text = path.read_text(encoding="utf-8")
    assert "# 顶层注释" in text and "# 行内注释" in text  # round-trip 保留注释
    assert load_render_config(path).optix_profile == "balanced"  # 写回的值读得回来


def test_save_render_optix_profile_creates_missing_sections(tmp_path) -> None:
    """文件缺失/无 render 节 → 新建节结构只写 profile 键（缺省语义交给 load）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dx: 0.1\n", encoding="utf-8")
    save_render_optix_profile("performance", path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["render"] == {"optix": {"profile": "performance"}}
    assert data["camera"] == {"dx": 0.1}


def test_save_render_optix_profile_rejects_unknown_profile(tmp_path) -> None:
    """保存前白名单校验（与 load 同源）：未知档（含旧名 reference）拒绝写盘——
    不出现「能写进文件却读不回来」的值。"""
    path = tmp_path / "simulator.yaml"
    with pytest.raises(SimulatorError, match="render.optix.profile"):
        save_render_optix_profile("ultra", path)
    with pytest.raises(SimulatorError, match="render.optix.profile"):
        save_render_optix_profile("reference", path)
    assert not path.exists()  # 校验失败不落盘


def test_optix_profiles_mirror_native_registry() -> None:
    """跨包对拍（#961）：OPTIX_PROFILES 与 native 唯一事实源
    simulator_optix.profiles.PROFILES 名集一致（含次序）——mount 表是无 optix
    extra 环境的 schema 白名单镜像，两表静默漂移会使 load 放行 native 不认识的
    档名。未装 optix extra 的环境跳过（镜像表自身合法性由本文件其余测试锁）。"""
    simulator_optix = pytest.importorskip(
        "simulator_optix", reason="跨包对拍需 optix extra wheel（未装环境跳过，见 tests/AGENTS.md）"
    )
    assert OPTIX_PROFILES == tuple(profile.name for profile in simulator_optix.profiles.PROFILES)
    assert DEFAULT_OPTIX_PROFILE in OPTIX_PROFILES


# ---------- 接线：面板帧预览分辨率（issue #642 / #752） ----------
#
# 注：原「run_sim 渲染器接入非零畸变」接线测试随 WebGL 渲染统一删除（issue #752）
# ——WebGL 路径首版不支持非零畸变（VirtualCamera.distortion != NO_DISTORTION 时
# WebGLRenderer 构造抛 SimulatorError），该语义由 tests/simulator/render/webgl/ 的
# test_webgl_renderer_rejects_nonzero_distortion 锁定。


@pytest.mark.skipif(
    not webgl_available(),
    reason="需 playwright + 系统 Edge（无浏览器/GPU 环境跳过，见 tests/AGENTS.md）",
)
@pytest.mark.xdist_group(
    "render_gpu"
)  # 真 GPU 出图同组串行（#891 补编组；#926 统一 render_gpu 组）：多 headless 浏览器/OptiX 并发抢独显互相拖超时
@pytest.mark.webgl_gpu  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
@pytest.mark.asyncio
async def test_run_sim_panel_frame_uses_preview_resolution(tmp_path, monkeypatch) -> None:
    """面板帧走预览分辨率（issue #642）：run_sim 三件套下 /api/frame.jpeg 为
    768×512（WebGL 预览渲染器），CAPTURE 侧仍为全分辨率 3072×2048（runner 传给
    vision_server 的渲染器不变，分辨率由 WebGLRenderer 语义测试锁定）。

    WebGL 渲染（issue #752）：panel_renderer 为 WebGLRenderer（768×512 相机），
    frame.jpeg 经 headless Edge 出图——需浏览器/GPU，skipif 守卫（无浏览器环境跳过，
    在 tests/AGENTS.md 登记）。"""
    import asyncio

    import cv2
    import httpx
    import numpy as np

    import simulator.runner as runner_module
    from simulator.runner import SimEndpoints, run_sim

    # 旧旋钮迁移（issue #1412）在 runner 启动段读/写 simulator.yaml——重定向到
    # tmp 路径（不存在 → 迁移零 I/O），不得触碰真实仓库 simulator.yaml
    monkeypatch.setattr(runner_module, "MOUNT_CONFIG_PATH", tmp_path / "simulator.yaml")
    started: list[SimEndpoints] = []
    task = asyncio.create_task(
        run_sim(
            host="127.0.0.1",
            robot_port=0,
            vision_port=0,
            panel_port=0,
            seed=42,
            image_dir=tmp_path / "images",
            time_scale=100.0,
            layout_root=tmp_path / "layouts",
            profile_root=tmp_path / "profiles",  # 测试隔离（issue #1410）：不写真实 data/sim_profiles/
            on_started=started.append,
        )
    )
    try:
        for _ in range(9000):  # ADR 0025 prepare（pathtrace 首帧着色器编译）可达分钟级
            if started:
                break
            await asyncio.sleep(0.02)
        assert started, "仿真三件套未在超时内就绪"
        endpoints = started[0]
        async with httpx.AsyncClient(trust_env=False) as http:
            frame = (await http.get(f"{endpoints.panel_url}/api/frame.jpeg")).content
        image = cv2.imdecode(np.frombuffer(frame, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert image is not None and image.shape == (512, 768, 3)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


# ---------- 旧旋钮键搬迁（issue #1412：simulator.yaml → 激活渲染档案） ----------
#
# 语义：profile 系统合入后 camera.k1..k3 / tray_print.ring_line_width 的持久化面
# 迁移到激活渲染档案；migrate_legacy_knobs 把旧键值写入激活档案（指针缺失自动补
# default）并从 yaml 删除旧键（ruamel round-trip 保留注释/其余键），返回迁移键
# 清单。冲突优先 = 旧键值覆盖激活档案对应节（用户显式调过）。迁移函数与本节用例
# 为过渡期临时搬迁：profile 系统合入后第二个版本删除本函数与其测试（少兼容约定）。


def test_migrate_legacy_knobs_moves_values_and_cleans_yaml(tmp_path) -> None:
    """含全套旧键的 yaml → 迁移后激活档案（自动补 default）拿到旧键值、yaml 旧键
    被删除（安装键/注释/tray_print 空节保留策略 = 整体删除），返回被迁移键清单。"""
    yaml_path = tmp_path / "simulator.yaml"
    yaml_path.write_text(
        "# 顶注释\n"
        "camera:\n"
        "  dx: 0.08  # 安装键注释保留\n"
        "  k1: -0.2\n"
        "  k2: 0.05\n"
        "  p1: 0.001\n"
        "  p2: -0.002\n"
        "  k3: 0.01\n"
        "tray_print:\n"
        "  ring_line_width: 0.00035\n",
        encoding="utf-8",
    )
    store = ProfileStore(tmp_path / "sim_profiles")
    migrated = migrate_legacy_knobs(yaml_path, store)
    assert migrated == [
        "camera.k1",
        "camera.k2",
        "camera.p1",
        "camera.p2",
        "camera.k3",
        "tray_print.ring_line_width",
    ]
    profile = store.load_data(DEFAULT_PROFILE_NAME)
    assert profile.camera["distortion"] == {
        "k1": pytest.approx(-0.2),
        "k2": pytest.approx(0.05),
        "p1": pytest.approx(0.001),
        "p2": pytest.approx(-0.002),
        "k3": pytest.approx(0.01),
    }
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)
    assert store.read_active() == DEFAULT_PROFILE_NAME
    text = yaml_path.read_text(encoding="utf-8")
    assert "k1" not in text and "ring_line_width" not in text
    assert "顶注释" in text and "安装键注释保留" in text  # round-trip 保留注释
    assert "dx: 0.08" in text  # 安装键保留
    assert "tray_print" not in text  # 剥空节整体删除
    # 迁移后 yaml 不残留旧键：load 各 loader 正常（缺省回落）
    assert load_camera_distortion(yaml_path) == (0.0, 0.0, 0.0, 0.0, 0.0)
    assert load_tray_print_line_width(yaml_path) == DEFAULT_TRAY_LINE_WIDTH_M


def test_migrate_legacy_knobs_idempotent_and_noop_without_legacy_keys(tmp_path) -> None:
    """部分旧键（仅 k1）→ 只迁 yaml 里存在的键（档案补齐五键，缺省键落默认）；
    二次调用幂等（返回 []、文件字节不变）；无旧键 → 返回 [] 且档案目录不被创建
    （零 I/O）。"""
    yaml_path = tmp_path / "simulator.yaml"
    yaml_path.write_text("camera:\n  dx: 0.08\n  k1: -0.2\n", encoding="utf-8")
    store = ProfileStore(tmp_path / "sim_profiles")
    first = migrate_legacy_knobs(yaml_path, store)
    assert first == ["camera.k1"]  # 只报 yaml 里实际存在的旧键
    assert store.load_active().camera["distortion"] == {
        "k1": pytest.approx(-0.2),
        "k2": 0.0,
        "p1": 0.0,
        "p2": 0.0,
        "k3": 0.0,
    }
    before = yaml_path.read_text(encoding="utf-8")
    assert migrate_legacy_knobs(yaml_path, store) == []
    assert yaml_path.read_text(encoding="utf-8") == before
    noop_path = tmp_path / "no_legacy.yaml"
    noop_path.write_text("camera:\n  dx: 0.08\n", encoding="utf-8")
    empty_store = ProfileStore(tmp_path / "empty_profiles")
    assert migrate_legacy_knobs(noop_path, empty_store) == []
    assert not empty_store.root.exists()


def test_migrate_legacy_knobs_overrides_active_profile_sections(tmp_path) -> None:
    """冲突优先：激活档案已有定制值 → 旧键值覆盖对应节（旧键是用户显式调过的值）；
    未迁移的节（只迁线宽时畸变节）保留档案原值。"""
    from dataclasses import replace

    yaml_path = tmp_path / "simulator.yaml"
    yaml_path.write_text("tray_print:\n  ring_line_width: 0.00035\n", encoding="utf-8")
    store = ProfileStore(tmp_path / "sim_profiles")
    custom = replace(
        default_profile(),
        camera={
            "focal": {},
            "distortion": {"k1": 0.12, "k2": -0.03, "p1": 0.0, "p2": 0.0, "k3": 0.05},
            "exposure": {},
        },
        tray_print={"ring_line_width": 0.0001},
        materials={"table": "white_paper", "tray_board": "tray_default"},
    )
    store.save(DEFAULT_PROFILE_NAME, custom)
    store.write_active(DEFAULT_PROFILE_NAME)
    assert migrate_legacy_knobs(yaml_path, store) == ["tray_print.ring_line_width"]
    profile = store.load_active()
    assert profile.tray_print["ring_line_width"] == pytest.approx(0.00035)  # 旧键覆盖
    assert profile.camera["distortion"] == dict(custom.camera["distortion"])  # 未迁移节保留
    assert dict(profile.materials) == {"table": "white_paper", "tray_board": "tray_default"}
    assert "ring_line_width" not in yaml_path.read_text(encoding="utf-8")


def test_migrate_legacy_knobs_writes_active_named_profile(tmp_path) -> None:
    """激活指针指向非 default 具名档案 → 旧键值写入该档案（default 档案不被动）。"""
    yaml_path = tmp_path / "simulator.yaml"
    yaml_path.write_text("camera:\n  k1: -0.2\n  k2: 0.05\n  k3: 0.01\n", encoding="utf-8")
    store = ProfileStore(tmp_path / "sim_profiles")
    store.save("比赛档", default_profile())
    store.write_active("比赛档")
    assert migrate_legacy_knobs(yaml_path, store) == [
        "camera.k1",
        "camera.k2",
        "camera.k3",
    ]  # 只报 yaml 里实际存在的旧键（p1/p2 不在文件里）
    assert store.load_data("比赛档").camera["distortion"]["k1"] == pytest.approx(-0.2)
    assert store.read_active() == "比赛档"
    assert "k1" not in yaml_path.read_text(encoding="utf-8")


def test_migrate_legacy_knobs_invalid_value_raises(tmp_path) -> None:
    """旧键值非法（bool 非数值）→ SimulatorError（不搬坏值进档案，yaml 不被改动）。"""
    yaml_path = tmp_path / "simulator.yaml"
    yaml_path.write_text("camera:\n  k1: true\n", encoding="utf-8")
    store = ProfileStore(tmp_path / "sim_profiles")
    with pytest.raises(SimulatorError, match="k1"):
        migrate_legacy_knobs(yaml_path, store)
    assert "k1" in yaml_path.read_text(encoding="utf-8")  # yaml 原样（不半清半留）
    assert not store.root.exists()
