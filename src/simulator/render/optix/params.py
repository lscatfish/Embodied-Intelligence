# SPDX-License-Identifier: Apache-2.0
"""OptiX adapter 的快照→native 描述纯值转换（#925 / ADR 0025）。

两个纯函数是 snapshot 与 `simulator_optix.desc` 值对象之间的**唯一**映射点
（renderer 与测试都只调它们，禁止复制位姿/材质组装）：

- `static_scene_desc_from_snapshot(snapshot)`：不随帧改变的部分——网格基元
  （单位立方体/单位面片/单位棱柱）+ 材质目录（snapshot 激活表面材质 + 九色/
  方块侧面/卡纸/工具头固定色 + 托盘打印纹墨色）；
- `frame_desc_from_snapshot(snapshot)`：逐帧部分——实例摆位（台面/托盘/槽色
  块/槽位同心方环打印纹细条/方块本体+彩色贴面/任务卡/工具头）、相机
  （CameraFrame eye/u/v/w 直映射）、光照语义映射（见下）。

摆位数学与 WebGL 出图页（web/static/scene/）逐项对齐：同一 pose3d（基系 3D
位姿）、同一局部系补偿（槽色块 R(−yaw)、贴纸局部 +Z 抬 0.1mm、吸盘轴对齐
四元数）、同一安装几何消费（toolhead.suction）。两引擎同源摆放，画面差异只
应来自着色模型（画质对拍归 PR-D）。

光照语义映射（光栅/PT 参数 → OptiX 面积光/环境渐变/腕部点光，换算系数取
snapshot.lighting.pathtrace——与 WebGL PT 引擎同一套物理映射系数）：

- 主光（preset.sun）→ 矩形面积光：中心 = sun.position、边长 =
  pathtrace.key_light_size、面法线朝向 target（照射方向对齐，非 P0 的水平
  摆放）、emission = linear(sun.color) × intensity × key_intensity_scale
  （default 档白光 ×1.0×6.5 = P0 标定值 6.5）；
- 环境光（preset.ambient）→ miss 渐变：top = linear(ambient.color)
  × intensity × env_intensity_scale、bottom = top × 0.5（地面方向环境光减半，
  对齐 WebGL PT 的 GradientEquirectTexture bottomColor×0.5，#990）；
- 腕部光（lighting.wrist + snapshot.wrist_light）→ 腕部发射体：位置 = 相机
  光心（JS attachWristLight 挂相机盒，CameraFrame.eye 即相机盒中心）、
  emission = linear(wrist.color) × intensity × _WRIST_EMISSION_SCALE（0.0225
  对齐 P0 标定量级 0.018；聚光灯 angle/penumbra/distance/decay 无 native
  对应，忽略，精确对拍归 PR-D）。

色彩空间：材质/光色十六进制一律按 sRGB 解析转线性（three.js THREE.Color 同
口径；native 消费线性值）。方块九色表与 JS `scene/entities.js` 的 COLOR_RGB
单一源对齐（tests/simulator/render/optix/test_params.py 锁两表一致，防跨语言
漂移）。OptiX native 着色 = glTF metallic-roughness PBR（#959：table/tray_board
两 surface 的 metalness/roughness/clearcoat/clearcoat_roughness 经
`_surface_material` 标量直传 native；方块贴纸 block/{color} 自 2026-09 渲染
对齐真机起为半光 PBR——标量 roughness × print_mottle v2 roughness/normal
微表面贴图，与 WebGL 贴纸材质镜像；槽色块 slot/{color} 与其余固定色/打印色
材质走 Lambertian 精确退化组）× 可选 UV 纹理采样（#955 任务卡 sRGB 纹理与
#956 表面程序纹理族 steel/paper、#1417 方块贴纸/槽色块 print_mottle 调制纹理
均经 `texture_descs_from_snapshot` 增量同步，device 侧唯一 srgb_to_linear
转线性后与 diffuse 相乘）；
RenderSnapshot.distortion 不进 native 光线生成（针孔模型），由
optix/renderer.py 在 adapter 侧按 OpenCV 惯例逆变换后处理（#926）。
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np
from simulator_optix.desc import (
    AreaLightDesc,
    CameraDesc,
    FrameDesc,
    InstanceDesc,
    MaterialDesc,
    MeshDesc,
    StaticSceneDesc,
    TextureDesc,
)

from robot_protocol.pose import quaternion_to_rotation_matrix
from simulator.render.textures import (
    BLOCK_PRINT_MOTTLE_NORMAL_TEXTURE_ID,
    BLOCK_PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID,
    BLOCK_PRINT_MOTTLE_TEXTURE_ID,
    SLOT_PRINT_MOTTLE_TEXTURE_ID,
)
from simulator.world.spring import SUCTION_TIP_RADIUS

if TYPE_CHECKING:
    from simulator.render.snapshot import RenderSnapshot

# ---------- 色彩（sRGB 十六进制 → 线性 RGB；与 three.js THREE.Color 同口径） ----------

# 方块九色（顶面贴纸）：值与 web/static/scene/entities.js COLOR_RGB 逐项一致
# （单一源在 JS，Python 表由 test_params.py 锁定同步，防跨语言漂移）。
# 2026-09-27 实机档案对齐：当日九色实机中位 HSV 经光照补偿（S≈0.75/V≈1.05），
# # 与 entities.js COLOR_RGB 逐项一致（test_params.py 锁）
_BLOCK_FACE_SRGB: dict[str, int] = {
    "red": 0x7A190B,
    "orange": 0xA7530A,
    "yellow": 0xB9A021,
    "green": 0x1D3623,
    "blue": 0x162A60,
    "purple": 0x351D3A,
    "cyan": 0x618AA5,
    "pink": 0x724461,
    "brown": 0x4E3027,
}
# 固定色（entities.js 常量同源）：方块白坯侧面 / 法兰盘 / 吸盘（卡面全量走
# 纹理，#955 起 card 固定色退役——无图卡也是 CardTextureService 占位纹理）
_BLOCK_SIDE_SRGB = 0xF0F0F0
_FLANGE_SRGB = 0xCCCCCC
_SUCTION_SRGB = 0x333333

# 托盘槽位同心方环打印纹版式（#1347）：固定规格唯一源在 web/static/scene/textures/
# tray_print.js，本组为镜像（test_params.py 锁两组常量一致，防跨语言漂移）——
# 任务书「每条线间隔为 1mm」；真机打印件实测 20 条、首线中心距色块外缘 0.5mm
# （参照图 tests/embodied_agent/data/pack4_task2/photos/
# 00_20260801113939064.jpg，标尺 9.57px/mm）。线宽自 #1350 起为面板可调运行值
# （snapshot.tray_line_width，默认见 config/mount.py DEFAULT_TRAY_LINE_WIDTH_M），
# 不再是模块常量
_RING_COUNT = 20
_RING_FIRST_OFFSET_M = 0.0005
_RING_SPACING_M = 0.001
# 墨色等效实心灰：JS 透明油墨 rgba(20,20,20,0.7) 叠在纸面（~0.85 sRGB 白）上的
# 混合结果 ≈ 0.31 sRGB（native 实例无半透明，取等效实心色）
_TRAY_PRINT_INK_SRGB = 0x4F4F4F

# 腕部光 emission 标定系数：P0（#914）wrist emission 0.018 量级 ÷ 默认强度 0.8
_WRIST_EMISSION_SCALE = 0.0225

# 贴纸标量 roughness（2026-09 渲染对齐真机）：覆膜半光打印件——与 print_mottle
# v2 roughness 贴图相乘（标量 × 贴图，glTF 语义与 WebGL 同口径）→ 有效 ≈0.70
# 缎面，微表面高光随视角/高度移动。强度上限由九色锁色红线定：0.55 档绿块顶
# S=79 贴检测门 S≥80、0.62 档紫块顶 V=157 出判别中段 (80,155)——双向洗白都
# 来自宽域白光光泽，标量 0.70 收敛宽域光泽、细闪靠贴图微起伏（std 0.15）保留。
# 与 JS scene/entities.js STICKER_ROUGHNESS 跨语言镜像（test_params.py 锁一致）；
# 槽色块是哑光打印件，保持 Lambertian 退化组
_BLOCK_STICKER_ROUGHNESS = 0.88


def _srgb_to_linear(channel: float) -> float:
    """sRGB 分量 [0,1] → 线性（IEC 61966-2-1 官方传递函数）。"""
    if channel <= 0.04045:
        return channel / 12.92
    return ((channel + 0.055) / 1.055) ** 2.4


def _linear_rgb(value: int) -> tuple[float, float, float]:
    """0xRRGGBB（sRGB）→ 线性 RGB 三元组。"""
    return (
        _srgb_to_linear(((value >> 16) & 0xFF) / 255.0),
        _srgb_to_linear(((value >> 8) & 0xFF) / 255.0),
        _srgb_to_linear((value & 0xFF) / 255.0),
    )


def _linear_rgb_from_hex(text: str) -> tuple[float, float, float]:
    """'"0xRRGGBB"' 光照颜色串 → 线性 RGB（空串/格式错按白光外显报错）。"""
    if not (isinstance(text, str) and len(text) == 8 and text.startswith("0x")):
        raise ValueError(f'光照颜色必须是 "0xRRGGBB" 字符串，得到 {text!r}')
    return _linear_rgb(int(text, 16))


# ---------- 网格基元（单位尺寸，实例经 3×4 仿射缩放/旋转/平移摆位） ----------


def _unit_cube() -> MeshDesc:
    """单位立方体（中心在原点，边长 1，12 三角形；winding 外法线 = cross(e1,e2)）。"""
    corners = {
        name: (x - 0.5, y - 0.5, z - 0.5)
        for name, (x, y, z) in {
            "p000": (0, 0, 0),
            "p100": (1, 0, 0),
            "p110": (1, 1, 0),
            "p010": (0, 1, 0),
            "p001": (0, 0, 1),
            "p101": (1, 0, 1),
            "p111": (1, 1, 1),
            "p011": (0, 1, 1),
        }.items()
    }
    faces = (
        ("p000", "p110", "p100"),
        ("p000", "p010", "p110"),
        ("p001", "p101", "p111"),
        ("p001", "p111", "p011"),
        ("p000", "p100", "p101"),
        ("p000", "p101", "p001"),
        ("p010", "p011", "p111"),
        ("p010", "p111", "p110"),
        ("p000", "p001", "p011"),
        ("p000", "p011", "p010"),
        ("p100", "p110", "p111"),
        ("p100", "p111", "p101"),
    )
    # 每个面独立展开 UV：顶/底面使用局部 +X/+Y，侧面使用其局部平面轴。
    face_uv = (
        ((0.0, 0.0), (1.0, 1.0), (1.0, 0.0)),
        ((0.0, 0.0), (0.0, 1.0), (1.0, 1.0)),
        ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0)),
        ((0.0, 0.0), (1.0, 1.0), (0.0, 1.0)),
        ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0)),
        ((0.0, 0.0), (1.0, 1.0), (0.0, 1.0)),
        ((0.0, 0.0), (0.0, 1.0), (1.0, 1.0)),
        ((0.0, 0.0), (1.0, 1.0), (1.0, 0.0)),
        ((0.0, 0.0), (1.0, 1.0), (0.0, 1.0)),
        ((0.0, 0.0), (0.0, 1.0), (1.0, 1.0)),
        ((0.0, 0.0), (1.0, 1.0), (1.0, 0.0)),
        ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0)),
    )
    return MeshDesc(
        "cube",
        tuple(corners[c] for face in faces for c in face),
        texcoords=tuple(uv for face in face_uv for uv in face),
    )


def _unit_quad() -> MeshDesc:
    """单位面片（x/y ∈ [-0.5, 0.5]，z = 0，面朝 +Z，2 三角形；贴纸/台面/卡）。

    UV 与 Three.js PlaneGeometry 同约定（#955）：uv(0,0) = 局部左下 (-0.5,-0.5)、
    uv(1,1) = 局部右上 (0.5,0.5)——图像上缘显示在几何 y+ 方向（native 上传时
    host 侧行序预翻转对齐，方向由 GPU 四象限纹理测试锁定）。
    """
    return MeshDesc(
        "quad",
        (
            (-0.5, -0.5, 0.0),
            (0.5, -0.5, 0.0),
            (0.5, 0.5, 0.0),
            (-0.5, -0.5, 0.0),
            (0.5, 0.5, 0.0),
            (-0.5, 0.5, 0.0),
        ),
        texcoords=(
            (0.0, 0.0),
            (1.0, 0.0),
            (1.0, 1.0),
            (0.0, 0.0),
            (1.0, 1.0),
            (0.0, 1.0),
        ),
    )


def _unit_prism(segments: int = 16) -> MeshDesc:
    """单位棱柱（正 segments 边形近似圆柱：半径 1，轴 = +Z，z ∈ [-0.5, 0.5]）。"""
    vertices: list[tuple[float, float, float]] = []
    for index in range(segments):
        a0 = 2.0 * math.pi * index / segments
        a1 = 2.0 * math.pi * (index + 1) / segments
        c0, s0, c1, s1 = math.cos(a0), math.sin(a0), math.cos(a1), math.sin(a1)
        # 侧面（外法线径向朝外）
        vertices += [
            (c0, s0, -0.5),
            (c1, s1, -0.5),
            (c1, s1, 0.5),
            (c0, s0, -0.5),
            (c1, s1, 0.5),
            (c0, s0, 0.5),
        ]
        # 上底（+Z）/下底（−Z）：扇形三角化
        vertices += [(0.0, 0.0, 0.5), (c0, s0, 0.5), (c1, s1, 0.5)]
        vertices += [(0.0, 0.0, -0.5), (c1, s1, -0.5), (c0, s0, -0.5)]
    return MeshDesc("prism", tuple(vertices))


# ---------- 3×4 仿射变换（行主序 12 元组：R | t；组合语义 a ∘ b = 先 b 后 a） ----------


def _transform(rotation: np.ndarray, translation: tuple[float, float, float] | np.ndarray) -> tuple[float, ...]:
    return (
        float(rotation[0, 0]),
        float(rotation[0, 1]),
        float(rotation[0, 2]),
        float(translation[0]),
        float(rotation[1, 0]),
        float(rotation[1, 1]),
        float(rotation[1, 2]),
        float(translation[1]),
        float(rotation[2, 0]),
        float(rotation[2, 1]),
        float(rotation[2, 2]),
        float(translation[2]),
    )


def _compose(outer: tuple[float, ...], inner: tuple[float, ...]) -> tuple[float, ...]:
    """行交错布局的仿射组合（先 inner 后 outer）；reshape(3,4) 一行 = 3 旋转 + 1 平移。"""
    rows_o = np.array(outer).reshape(3, 4)
    rows_i = np.array(inner).reshape(3, 4)
    return _transform(rows_o[:, :3] @ rows_i[:, :3], rows_o[:, :3] @ rows_i[:, 3] + rows_o[:, 3])


_IDENTITY_3X3 = np.eye(3)


def _translate(tx: float, ty: float, tz: float) -> tuple[float, ...]:
    return _transform(_IDENTITY_3X3, (tx, ty, tz))


def _scale(sx: float, sy: float, sz: float) -> tuple[float, ...]:
    return (sx, 0.0, 0.0, 0.0, 0.0, sy, 0.0, 0.0, 0.0, 0.0, sz, 0.0)


def _rot_z(yaw: float) -> np.ndarray:
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array(((c, -s, 0.0), (s, c, 0.0), (0.0, 0.0, 1.0)))


def _pose_transform(pose: tuple[float, ...]) -> tuple[float, ...]:
    """(x, y, z, qw, qx, qy, qz) 基系位姿 → 3×4（快照 pose3d/法兰位姿统一入口）。"""
    x, y, z, qw, qx, qy, qz = pose
    return _transform(quaternion_to_rotation_matrix(qw, qx, qy, qz), (x, y, z))


def _quat_align_z(axis: tuple[float, float, float]) -> tuple[float, float, float, float]:
    """对齐局部 +Z → axis 的四元数（axis 须单位化；axis ≈ −Z 时绕 +Y 转 π）。

    标准半角公式：q = (cos(θ/2), sin(θ/2)·normalize(cross(Z, axis)))。JS 出图页
    suctionColumn 的 setFromUnitVectors((0,0,1), axis) 同语义（吸盘轴对齐）。
    """
    denom = math.sqrt(2.0 * (1.0 + axis[2]))
    if denom < 1.0e-9:
        return (0.0, 1.0, 0.0, 0.0)
    return (math.sqrt((1.0 + axis[2]) * 0.5), -axis[1] / denom, axis[0] / denom, 0.0)


# ---------- 静态场景（网格 + 材质目录；不随帧改变） ----------


def _surface_material(snapshot: RenderSnapshot, surface: str) -> MaterialDesc:
    """激活表面材质档案 → MaterialDesc（#959：glTF PBR 四参数标量直传，无色彩空间）。

    baseColor 走 sRGB→线性；metalness/roughness/clearcoat/clearcoat_roughness 是
    [0,1] 物理参数（MaterialProfile 已校验），native 侧原值消费。
    """
    profile = snapshot.materials[surface]
    binding = snapshot.surface_texture_bindings.get(surface)
    resources_by_id = {resource.id: resource for resource in snapshot.surface_textures}
    texture_ids = {
        resources_by_id[resource_id].map_type: resource_id for resource_id in (binding.map_ids if binding else ())
    }
    repeat_u = repeat_v = 1.0
    if binding:
        repeat_u, repeat_v = binding.repeat_u, binding.repeat_v
    return MaterialDesc(
        f"{surface}/{profile.name}",
        _linear_rgb(profile.base_color),
        texture_id=texture_ids.get("albedo") if binding else None,
        roughness_texture_id=texture_ids.get("roughness") if binding else None,
        normal_texture_id=texture_ids.get("normal") if binding else None,
        repeat_u=repeat_u,
        repeat_v=repeat_v,
        metalness=profile.metalness,
        roughness=profile.roughness,
        clearcoat=profile.clearcoat,
        clearcoat_roughness=profile.clearcoat_roughness,
    )


def static_scene_desc_from_snapshot(snapshot: RenderSnapshot) -> StaticSceneDesc:
    """快照 → 静态场景描述（网格基元 + 材质目录；prepare 消费，可重复调用）。

    网格固定为三个单位基元（立方体/面片/棱柱），实体几何尺寸全部经实例变换
    缩放实现（与 JS buildEntities 同构——尺寸单一源 = snapshot 实体读数，方块
    边长与高度按块取 block.edge / block.height，#1421/#1422）。
    材质目录 = 激活表面材质（table/tray_board 两 surface：档案 baseColor 走
    sRGB→线性 + PBR 四参数，#959）+ 九色贴纸（block/{color}：#1417 起 diffuse ×
    print_mottle 调制纹理；2026-09 渲染对齐真机起脱离 Lambertian 退化组——
    覆膜半光打印件，标量 roughness 0.55 × v2 roughness/normal 微表面贴图，
    高光随视角/高度移动，与 WebGL entities.js 贴纸材质同参数镜像）+ 九色槽
    色块（slot/{color}：哑光打印件，diffuse × print_mottle albedo，仍取
    Lambertian 精确退化组 m=0/r=1/cc=0——与 card/<slot> 同型，#948 防线不变；
    自渲染对齐起与贴纸拆为两组材质，WebGL 侧本来就是两个材质对象）+ 固定色
    （方块侧面/工具头三件/托盘打印纹墨色，全部取 Lambertian 精确退化组——
    #948 防线：直照路径与 PBR 前逐值一致）；任务卡按实际槽位拆为 card/<slot>
    独立材质（白 diffuse × 纹理，#955——卡面内容全量走 CardTextureSnapshot
    纹理，无图卡也是占位纹理）。
    """
    materials = [
        _surface_material(snapshot, "table"),
        _surface_material(snapshot, "tray_board"),
        *(
            MaterialDesc(
                f"block/{color}",
                _linear_rgb(value),
                texture_id=BLOCK_PRINT_MOTTLE_TEXTURE_ID,
                roughness_texture_id=BLOCK_PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID,
                normal_texture_id=BLOCK_PRINT_MOTTLE_NORMAL_TEXTURE_ID,
                # 贴片 UV 0..1 一瓦盖满：repeat 恒 1.0（30mm 贴片 = 斑驳 20 周期
                # ≈1.5mm 斑块），与 JS material.map 默认 repeat(1,1) 同值——显式
                # 传参而非吃 MaterialDesc 默认，跨端「恒 1.0」意图单侧可见；
                # 本族 tile_size_m 是名义登记值，禁止按表面族口径推 repeat（S-P2-1）
                repeat_u=1.0,
                repeat_v=1.0,
                roughness=_BLOCK_STICKER_ROUGHNESS,
            )
            for color, value in _BLOCK_FACE_SRGB.items()
        ),
        *(
            MaterialDesc(
                f"slot/{color}",
                _linear_rgb(value),
                texture_id=SLOT_PRINT_MOTTLE_TEXTURE_ID,
                # repeat 恒 1.0 语义同贴纸（S-P2-1）；哑光打印件保持 Lambertian 退化组
                # （v1 低幅 albedo——v2 增强斑驳对纸面打印的槽色块过强）
                repeat_u=1.0,
                repeat_v=1.0,
            )
            for color, value in _BLOCK_FACE_SRGB.items()
        ),
        MaterialDesc("block_side", _linear_rgb(_BLOCK_SIDE_SRGB)),
        # 托盘打印纹墨色（#1347 同心方环细条实例用；Lambertian 退化组同其他固定色）
        MaterialDesc("tray_print_ink", _linear_rgb(_TRAY_PRINT_INK_SRGB)),
        # 任务卡材质：白 diffuse 与 sRGB 纹理相乘 = 原样卡面；texture_id 与
        # texture_descs_from_snapshot 的纹理 id 同源（card/<slot>）
        *(
            MaterialDesc(f"card/{card.slot_index}", (1.0, 1.0, 1.0), texture_id=f"card/{card.slot_index}")
            for card in snapshot.world.task_cards
        ),
        MaterialDesc("flange", _linear_rgb(_FLANGE_SRGB)),
        MaterialDesc("suction", _linear_rgb(_SUCTION_SRGB)),
    ]
    return StaticSceneDesc(meshes=(_unit_cube(), _unit_quad(), _unit_prism()), materials=tuple(materials))


def texture_descs_from_snapshot(snapshot: RenderSnapshot) -> tuple[TextureDesc, ...]:
    """快照 → 任务卡与表面程序纹理的 native 纹理描述（唯一转换点）。

    不读取 TaskCard.image（原始编码字节在 RenderState.snapshot 阶段二已清空，
    规范化像素的唯一来源是快照中的 card_textures/surface_textures；纹理 id 与
    静态场景材质绑定同源，并保留表面 map 类型/编码/色彩空间元数据。
    """
    cards = tuple(
        TextureDesc(
            id=f"card/{texture.slot_index}",
            width=texture.width,
            height=texture.height,
            rgb8=texture.rgb8,
            fingerprint=texture.fingerprint,
        )
        for texture in snapshot.card_textures
    )
    surfaces = tuple(
        TextureDesc(
            id=texture.id,
            width=texture.width,
            height=texture.height,
            rgb8=texture.bytes,
            fingerprint=texture.fingerprint,
            map_type=texture.map_type,
            encoding=texture.encoding,
            color_space=texture.color_space,
            channels=texture.channels,
        )
        for texture in snapshot.surface_textures
    )
    return cards + surfaces


# ---------- 逐帧描述（实例摆位 + 相机 + 光照语义映射） ----------


def _tray_print_instances(
    tray_transform: tuple[float, ...],
    local_x: float,
    local_y: float,
    plate_top_z: float,
    slot_patch_half: float,
    line_width_m: float,
) -> list[InstanceDesc]:
    """单个槽位的同心方环打印纹实例（#1347）：JS tray_print.js 版式的几何镜像。

    native 无半透明实例/印花纹理通道，环带用细面片几何直接拼：每环 = 方环带拆
    4 条细面片（上下横条含角部、左右竖条让开角部，并集恰为 [h−w/2, h+w/2] 的
    方环带——与 canvas strokeRect 斜接角同覆盖域）；环中心半宽 h = 槽半宽 +
    首线偏移 + k×线间隔。条中心 z = 板顶 + 0.8mm，与 JS decal 平面同高（槽色块
    +0.5mm 之上，几何上与色块不交叠）。线宽 w = line_width_m（快照运行值，
    #1350 面板可调）。
    """
    z = plate_top_z + 0.0008
    w = line_width_m
    instances: list[InstanceDesc] = []
    for k in range(_RING_COUNT):
        h = slot_patch_half + _RING_FIRST_OFFSET_M + k * _RING_SPACING_M
        for (ox, oy), (sx, sy) in (
            ((0.0, h), (2.0 * h + w, w)),  # 上横条（含两角）
            ((0.0, -h), (2.0 * h + w, w)),  # 下横条（含两角）
            ((-h, 0.0), (w, 2.0 * h - w)),  # 左竖条（让开角部，不与横条叠面）
            ((h, 0.0), (w, 2.0 * h - w)),  # 右竖条
        ):
            transform = _compose(
                tray_transform, _compose(_translate(local_x + ox, local_y + oy, z), _scale(sx, sy, 1.0))
            )
            instances.append(InstanceDesc("quad", "tray_print_ink", transform))
    return instances


def _camera_desc(snapshot: RenderSnapshot) -> CameraDesc:
    """CameraFrame → native 相机（u/v 单位轴 × tan 半角，与 project_camera 同视场）。

    raygen 约定（PR-B device_programs）：direction = w + u·sx + v·sy，sx/sy ∈
    [-1,1] 且屏幕 y 向下 → u = +x_cam（像素列方向）× tan(半水平视场)，
    v = +y_cam（像素行方向）× tan(半垂直视场)。CameraFrame.u/v/w 即相机系三轴
    基向量（PR-A 为 native 预留），这里只补 tan 半角缩放。
    """
    camera = snapshot.camera
    tan_half_h = (camera.width / 2.0) / camera.fx
    tan_half_v = (camera.height / 2.0) / camera.fy
    return CameraDesc(
        eye=camera.eye,
        u=tuple(component * tan_half_h for component in camera.u),  # type: ignore[arg-type]
        v=tuple(component * tan_half_v for component in camera.v),  # type: ignore[arg-type]
        w=camera.w,
    )


def _key_light_desc(snapshot: RenderSnapshot) -> AreaLightDesc:
    """active 预设主光 → 矩形面积光（中心 = sun.position，法线朝 target）。"""
    sun = snapshot.lighting.presets[snapshot.active_lighting].sun
    scale = snapshot.lighting.pathtrace.key_intensity_scale
    size = snapshot.lighting.pathtrace.key_light_size
    position = np.asarray(sun.position, dtype=np.float64)
    target = np.asarray(sun.target, dtype=np.float64)
    direction = target - position
    norm = float(np.linalg.norm(direction))
    if norm < 1.0e-12:
        raise ValueError(f"主光 position/target 重合（{sun.position} vs {sun.target}），照射方向未定义")
    normal = direction / norm  # 面法线朝照射目标（光源→target 方向）；取反会让台面落在发光面背面（#990 主光恒灭）
    # 稳定切向基：优先用世界 Z 叉积（顶光近竖直时回落 X 轴，基不退化）
    reference = np.array((0.0, 0.0, 1.0)) if abs(float(normal[2])) < 0.95 else np.array((1.0, 0.0, 0.0))
    edge_u = np.cross(reference, normal)
    edge_u /= np.linalg.norm(edge_u)
    edge_v = np.cross(normal, edge_u)
    half = size / 2.0
    corner = position - edge_u * half - edge_v * half
    emission_value = sun.intensity * scale
    emission = tuple(channel * emission_value for channel in _linear_rgb_from_hex(sun.color))
    return AreaLightDesc(
        corner=(float(corner[0]), float(corner[1]), float(corner[2])),
        edge_u=(float(edge_u[0] * size), float(edge_u[1] * size), float(edge_u[2] * size)),
        edge_v=(float(edge_v[0] * size), float(edge_v[1] * size), float(edge_v[2] * size)),
        normal=(float(normal[0]), float(normal[1]), float(normal[2])),
        emission=emission,  # type: ignore[arg-type]
    )


def _tool_instances(snapshot: RenderSnapshot) -> list[InstanceDesc]:
    """工具头三件（法兰盘/吸盘柱/吸嘴）——JS toolhead 摆位同构，画在法兰局部系
    （世界 = 法兰位姿 ∘ 局部安装几何，局部 +Z = 工作方向；吸盘安装点/轴向/静止
    长度来自快照 toolhead.suction，JS 同源消费）。

    相机盒不进 OptiX 场景：相机光心即盒中心，WebGL 侧 three.js FrontSide 背面
    剔除使盒体自始不可见（从盒内只见背面），native 路径追踪无背面剔除——剔除
    该实例恰与 WebGL 实际观感一致（native raygen tmin=1mm 挡不住 12.5mm 盒壁）。
    """
    toolhead = snapshot.world.toolhead
    flange = toolhead.flange
    flange_transform = _pose_transform((flange.x, flange.y, flange.z, flange.qw, flange.qx, flange.qy, flange.qz))
    instances = [InstanceDesc("prism", "flange", _compose(flange_transform, _scale(0.025, 0.025, 0.012)))]

    # 吸盘柱/吸嘴：轴向对齐四元数（局部 +Z → suction.axis）+ 各向异性缩放（半径
    # x/y、长度 z），先缩放后旋转再平移到安装几何位置（three.js 同组合序）
    axis = toolhead.suction_axis
    mount = toolhead.suction_mount
    rest = toolhead.suction_rest_length
    align = _transform(quaternion_to_rotation_matrix(*_quat_align_z(axis)), (0.0, 0.0, 0.0))
    column = _compose(
        flange_transform,
        _compose(
            _translate(
                *(mount[i] + axis[i] * (rest / 2.0) for i in range(3)),
            ),
            _compose(align, _scale(0.006, 0.006, rest)),
        ),
    )
    instances.append(InstanceDesc("prism", "suction", column))
    tip = _compose(
        flange_transform,
        _compose(
            _translate(*(mount[i] + axis[i] * rest for i in range(3))),
            _compose(align, _scale(SUCTION_TIP_RADIUS, SUCTION_TIP_RADIUS, 0.006)),
        ),
    )
    instances.append(InstanceDesc("prism", "suction", tip))
    return instances


def frame_desc_from_snapshot(snapshot: RenderSnapshot) -> FrameDesc:
    """快照 → 逐帧渲染描述（实例摆位 + 相机 + 光照；render 消费）。"""
    world = snapshot.world
    geometry = world.geometry
    camera = snapshot.camera
    preset = snapshot.lighting.presets[snapshot.active_lighting]
    table_material = f"table/{snapshot.materials['table'].name}"
    tray_material = f"tray_board/{snapshot.materials['tray_board'].name}"

    instances: list[InstanceDesc] = [
        # 台面：工作台位姿（基系 x/y/yaw），单位面片缩放到 2×table_half_extent
        InstanceDesc(
            "quad",
            table_material,
            _compose(
                _translate(world.workbench[0], world.workbench[1], 0.0),
                _compose(
                    _transform(_rot_z(world.workbench[2]), (0.0, 0.0, 0.0)),
                    _scale(2.0 * geometry.table_half_extent, 2.0 * geometry.table_half_extent, 1.0),
                ),
            ),
        ),
    ]

    # 托盘板 + 槽色块 + 槽位同心方环打印纹（#1347）：pose3d 基系位姿；槽色块与环条
    # 局部坐标 = R(−tray.yaw)·(槽位 − 托盘心)（JS trayLocalPoint 同变换）
    tray = world.tray
    tray_transform = _pose_transform(tray.pose3d)
    instances.append(
        InstanceDesc(
            "cube",
            tray_material,
            _compose(
                tray_transform,
                _scale(2.0 * geometry.plate_half_x, 2.0 * geometry.plate_half_y, geometry.plate_thickness),
            ),
        )
    )
    cos_yaw, sin_yaw = math.cos(tray.yaw), math.sin(tray.yaw)
    for color, slot_x, slot_y in tray.slots:
        dx, dy = slot_x - tray.x, slot_y - tray.y
        local_x, local_y = cos_yaw * dx + sin_yaw * dy, -sin_yaw * dx + cos_yaw * dy
        local = _translate(local_x, local_y, geometry.plate_thickness / 2.0 + 0.0005)
        patch = _compose(
            tray_transform, _compose(local, _scale(2.0 * geometry.slot_patch_half, 2.0 * geometry.slot_patch_half, 1.0))
        )
        instances.append(InstanceDesc("quad", f"slot/{color}", patch))
        instances.extend(
            _tray_print_instances(
                tray_transform,
                local_x,
                local_y,
                geometry.plate_thickness / 2.0,
                geometry.slot_patch_half,
                snapshot.tray_line_width,
            )
        )

    # 任务卡：基系坐标 + 基系 yaw（卡面高度 z）；每槽引用自己的 card/<slot>
    # 纹理材质（#955——槽位绑定显式在材质 id，不经 instance index 隐式猜）
    for card in world.task_cards:
        transform = _compose(
            _translate(card.base_x, card.base_y, card.z),
            _compose(
                _transform(_rot_z(card.base_yaw), (0.0, 0.0, 0.0)),
                _scale(2.0 * geometry.card_half_x, 2.0 * geometry.card_half_y, 1.0),
            ),
        )
        instances.append(InstanceDesc("quad", f"card/{card.slot_index}", transform))

    # 方块 = 白坯本体（立方体）+ 局部 +Z 彩色贴纸面片（issue #503 彩色面绑物理面；
    # 尺寸按块取 block.edge（#1421）与 block.height（#1422——高度≠边长时本体 z 轴
    # 缩放随 height、贴纸抬到 height/2，顶面 = 块底 + height，与 WebGL 侧
    # buildEntities 的 scale.z 同源同值）
    for block in world.blocks:
        pose = _pose_transform(block.pose3d)
        instances.append(
            InstanceDesc(
                "cube",
                "block_side",
                _compose(pose, _scale(block.edge, block.edge, block.height)),
            )
        )
        sticker = _compose(
            pose,
            _compose(
                _translate(0.0, 0.0, block.height / 2.0 + 0.0001),
                _scale(block.edge, block.edge, 1.0),
            ),
        )
        instances.append(InstanceDesc("quad", f"block/{block.color}", sticker))

    # 工具头四件（法兰盘/吸盘柱/吸嘴/相机盒，见 _tool_instances）
    instances.extend(_tool_instances(snapshot))

    # 光照语义映射（模块 docstring：主光面积光 / 环境渐变 / 腕部发射体）
    wrist = snapshot.lighting.wrist
    wrist_emission = tuple(
        channel * (wrist.intensity * _WRIST_EMISSION_SCALE) for channel in _linear_rgb_from_hex(wrist.color)
    )
    env_value = preset.ambient.intensity * snapshot.lighting.pathtrace.env_intensity_scale
    environment_top = tuple(channel * env_value for channel in _linear_rgb_from_hex(preset.ambient.color))
    # 地面方向环境光减半（台面下方的环境反弹天然更暗）——与 WebGL PT 的
    # GradientEquirectTexture bottomColor×0.5 同一语义（scene/pathtrace/lights.js）
    environment_bottom = tuple(channel * 0.5 for channel in environment_top)
    return FrameDesc(
        instances=tuple(instances),
        camera=_camera_desc(snapshot),
        key_light=_key_light_desc(snapshot),
        wrist_position=camera.eye,
        wrist_emission=wrist_emission,  # type: ignore[arg-type]
        wrist_on=snapshot.wrist_light,
        environment_bottom=environment_bottom,  # type: ignore[arg-type]
        environment_top=environment_top,  # type: ignore[arg-type]
        exposure=snapshot.exposure,  # #1414 通光量：native 后处理 Neutral 曲线前乘
        grain=snapshot.grain,  # #1419 出图颗粒：native 最终内核 tone map 后线性域加噪（与 WebGL finish 同语义）
    )
