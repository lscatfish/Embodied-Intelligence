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
    DEFAULT_LIGHTING_PRESET,
    DEFAULT_MATERIALS,
    DEFAULT_PT_SAMPLES,
    DEFAULT_RENDER_ENGINE,
    CollisionLimits,
    RenderConfig,
    ToolheadMount,
    load_camera_distortion,
    load_collision_limits,
    load_lighting_preset,
    load_materials,
    load_render_config,
    load_toolhead_mount,
    save_camera_distortion,
    save_toolhead_mount,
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


# ---------- 环境光档预设（lighting 节，#795 双光源模型） ----------
#
# 语义：preset 表唯一数据源在 JS 侧 lights.js（LIGHTING_PRESETS），Python 只做
# 「非空字符串」级别校验（不复制清单）；非空字符串（即使当前不在预设表）一律
# 放行——合法性由 JS 在出图时校验（未知 id 在下次出图时抛 SimulatorError）。


def test_lighting_preset_missing_file_returns_default(tmp_path) -> None:
    """文件缺失 → 内置默认 default（标准顶光）。"""
    assert load_lighting_preset(tmp_path / "simulator.yaml") == DEFAULT_LIGHTING_PRESET


def test_lighting_preset_section_missing_returns_default(tmp_path) -> None:
    """有文件但无 lighting 节 → 默认 default。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dx: 0.08\n", encoding="utf-8")
    assert load_lighting_preset(path) == DEFAULT_LIGHTING_PRESET


def test_lighting_preset_key_missing_returns_default(tmp_path) -> None:
    """有 lighting 节但无 preset 键 → 默认 default。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("lighting:\n", encoding="utf-8")
    assert load_lighting_preset(path) == DEFAULT_LIGHTING_PRESET


def test_lighting_preset_loaded(tmp_path) -> None:
    """lighting.preset 合法非空字符串 → 原样返回（如 dim 压暗档）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("lighting:\n  preset: dim\n", encoding="utf-8")
    assert load_lighting_preset(path) == "dim"


def test_lighting_preset_tolerates_other_sections(tmp_path) -> None:
    """lighting 与 camera/collision 同文件加载互不干扰（同一顶层白名单）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text(
        "lighting:\n  preset: ambient_only\ncamera:\n  dx: 0.08\ncollision:\n  max_penetration: 0.003\n",
        encoding="utf-8",
    )
    assert load_lighting_preset(path) == "ambient_only"
    assert load_toolhead_mount(path) == ToolheadMount(camera_dx=0.08)


def test_lighting_preset_rejects_non_string(tmp_path) -> None:
    """preset 非字符串（数字/bool）→ SimulatorError（bool 是 int 子类，显式拒绝）。"""
    for bad in ("preset: 123", "preset: true"):
        path = tmp_path / "simulator.yaml"
        path.write_text(f"lighting:\n  {bad}\n", encoding="utf-8")
        with pytest.raises(SimulatorError, match="preset"):
            load_lighting_preset(path)


def test_lighting_preset_rejects_empty_string(tmp_path) -> None:
    """preset 空串/纯空白 → SimulatorError（不静默回落默认）。"""
    for bad in ('preset: ""', "preset: '   '"):
        path = tmp_path / "simulator.yaml"
        path.write_text(f"lighting:\n  {bad}\n", encoding="utf-8")
        with pytest.raises(SimulatorError, match="preset"):
            load_lighting_preset(path)


def test_lighting_preset_unknown_key_raises(tmp_path) -> None:
    """lighting 节存在未知键 → SimulatorError（白名单校验，与其余节同纪律）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("lighting:\n  preset: dim\n  bogus: 1.0\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="bogus"):
        load_lighting_preset(path)


def test_lighting_preset_section_not_mapping_raises(tmp_path) -> None:
    """lighting 节不是键值映射（标量/列表）→ SimulatorError。"""
    for bad in ("lighting: dim", "lighting:\n  - a\n  - b\n"):
        path = tmp_path / "simulator.yaml"
        path.write_text(bad, encoding="utf-8")
        with pytest.raises(SimulatorError, match="lighting"):
            load_lighting_preset(path)


def test_lighting_preset_allows_unknown_preset_value(tmp_path) -> None:
    """未知但非空字符串的预设 id 放行（Python 不复制清单，合法性由 JS 出图时校验）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("lighting:\n  preset: morning\n", encoding="utf-8")
    assert load_lighting_preset(path) == "morning"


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
        "materials:\n  table: white_paper\nlighting:\n  preset: dim\ncamera:\n  dx: 0.08\n",
        encoding="utf-8",
    )
    assert load_materials(path)["table"] == "white_paper"
    assert load_lighting_preset(path) == "dim"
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


# ---------- 出图渲染配置（render 节，拟真渲染 2026-08-24） ----------


def test_render_config_missing_file_returns_default(tmp_path) -> None:
    """文件缺失 → 内置默认（pathtrace 引擎 + 默认采样数）。"""
    config = load_render_config(tmp_path / "simulator.yaml")
    assert config.engine == DEFAULT_RENDER_ENGINE == "pathtrace"
    assert config.pt_samples == DEFAULT_PT_SAMPLES


def test_render_config_section_missing_returns_default(tmp_path) -> None:
    """有文件但无 render 节 → 默认。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("camera:\n  dx: 0.1\n", encoding="utf-8")
    assert load_render_config(path) == RenderConfig()


def test_render_config_reads_engine_and_samples(tmp_path) -> None:
    """合法节 → 逐字段读出。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  engine: raster\n  pt_samples: 32\n", encoding="utf-8")
    assert load_render_config(path) == RenderConfig(engine="raster", pt_samples=32)


def test_render_config_rejects_unknown_engine(tmp_path) -> None:
    """引擎不在白名单（RENDER_ENGINES 服务端单一来源）→ SimulatorError。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  engine: raycast\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="render.engine"):
        load_render_config(path)


def test_render_config_rejects_bad_samples(tmp_path) -> None:
    """采样数非正整数（零/负/浮点/bool/字符串）→ SimulatorError。"""
    path = tmp_path / "simulator.yaml"
    for bad in ("0", "-4", "1.5", "true", "many"):
        path.write_text(f"render:\n  pt_samples: {bad}\n", encoding="utf-8")
        with pytest.raises(SimulatorError, match="render.pt_samples"):
            load_render_config(path)


def test_render_config_rejects_unknown_key(tmp_path) -> None:
    """未知键 → SimulatorError（节白名单，不静默回落）。"""
    path = tmp_path / "simulator.yaml"
    path.write_text("render:\n  quality: high\n", encoding="utf-8")
    with pytest.raises(SimulatorError, match="render"):
        load_render_config(path)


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
    "webgl_gpu"
)  # 真 GPU 出图同组串行（#891 补编组）：多 headless 浏览器并发抢独显互相拖超时，同 render/webgl/ 同款编组
@pytest.mark.webgl_gpu  # GPU 串行组标记（#902）：解锁 `-m "not webgl_gpu"` 快速通道
@pytest.mark.asyncio
async def test_run_sim_panel_frame_uses_preview_resolution(tmp_path) -> None:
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

    from simulator.runner import SimEndpoints, run_sim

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
            on_started=started.append,
        )
    )
    try:
        for _ in range(250):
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
