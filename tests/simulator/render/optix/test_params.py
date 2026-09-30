# SPDX-License-Identifier: Apache-2.0
"""params 纯值转换测试（#925）：snapshot → native 描述的语义映射（摆位/相机/光照）。

需要 optix extra（`simulator_optix.desc` 值对象与 wheel 门面同包；纯 Python，无 GPU
调用）——未装 wheel 的环境整体跳过（登记见 tests/AGENTS.md）。
"""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

# 收集期守卫：params 顶部 import simulator_optix.desc（#955 纹理契约），未装 wheel
# 的环境必须在模块级 import 之前跳过（skipif 守卫在 import 后不救收集期 ImportError）
pytest.importorskip(
    "simulator_optix",
    reason="params 转换测试需要 optix extra 的 desc 值对象（uv sync --extra optix；见 tests/AGENTS.md 登记）",
)

from render_testkit import make_render_state  # noqa: E402

from simulator.config.mount import DEFAULT_TRAY_LINE_WIDTH_M  # noqa: E402
from simulator.render.camera import VirtualCamera  # noqa: E402

# 接线锁豁免注释（tests/AGENTS.md 核心纪律 2「断言只走公开接口，禁 ._ 私有」）：
# _BLOCK_FACE_SRGB 是跨语言颜色单一源接线锁——JS entities.js COLOR_RGB 与 Python
# 表互锁（test_block_face_colors_match_entities_js 逐色比对），锁的是「两表恒一致」
# 的装配关系而非参数值，属既有豁免模式；#1417 新断言（打印色分类/绑定锚）沿用
# 同一表作期望集，理由相同（改 JS 颜色必须双端同步，正是本锁的意义所在）
from simulator.render.optix.params import (  # noqa: E402
    _BLOCK_FACE_SRGB,
    _BLOCK_STICKER_ROUGHNESS,
    _RING_COUNT,
    _RING_FIRST_OFFSET_M,
    _RING_SPACING_M,
    frame_desc_from_snapshot,
    static_scene_desc_from_snapshot,
    texture_descs_from_snapshot,
)
from simulator.render.textures import (  # noqa: E402
    BLOCK_PRINT_MOTTLE_NORMAL_TEXTURE_ID,
    BLOCK_PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID,
    BLOCK_PRINT_MOTTLE_TEXTURE_ID,
    SLOT_PRINT_MOTTLE_TEXTURE_ID,
)
from simulator.world.layout import DEFAULT_BLOCK_HEIGHT, default_world  # noqa: E402

# entities.js 路径（六色单一源；跨语言一致性锁定用）
_ENTITIES_JS = Path(__file__).resolve().parents[4] / "src" / "simulator" / "web" / "static" / "scene" / "entities.js"
# tray_print.js 路径（托盘框线版式单一源；#1347 跨语言一致性锁定用）
_TRAY_PRINT_JS = (
    Path(__file__).resolve().parents[4]
    / "src"
    / "simulator"
    / "web"
    / "static"
    / "scene"
    / "textures"
    / "tray_print.js"
)


@pytest.fixture(scope="module")
def snapshot():
    world = default_world(seed=42)
    return make_render_state().snapshot(world, VirtualCamera())


class TestStaticScene:
    def test_meshes_are_unit_primitives(self, snapshot):
        scene = static_scene_desc_from_snapshot(snapshot)
        assert [mesh.id for mesh in scene.meshes] == ["cube", "quad", "prism"]

    def test_material_catalog_ids(self, snapshot):
        scene = static_scene_desc_from_snapshot(snapshot)
        assert [material.id for material in scene.materials] == [
            "table/painted_steel",
            "tray_board/tray_default",
            "block/red",
            "block/orange",
            "block/yellow",
            "block/green",
            "block/blue",
            "block/purple",
            "block/cyan",
            "block/pink",
            "block/brown",
            "slot/red",
            "slot/orange",
            "slot/yellow",
            "slot/green",
            "slot/blue",
            "slot/purple",
            "slot/cyan",
            "slot/pink",
            "slot/brown",
            "block_side",
            "tray_print_ink",
            "card/1",
            "card/2",
            "flange",
            "suction",
        ]

    def test_quad_uv_matches_plane_geometry_convention(self, snapshot):
        """quad UV 与 Three.js PlaneGeometry 同约定（#955）：uv(0,0)=局部左下、
        uv(1,1)=局部右上——六个展开顶点逐一断言（顶点与 UV 平行数组）。"""
        scene = static_scene_desc_from_snapshot(snapshot)
        quad = next(mesh for mesh in scene.meshes if mesh.id == "quad")
        assert quad.texcoords is not None
        expected = {
            (-0.5, -0.5): (0.0, 0.0),
            (0.5, -0.5): (1.0, 0.0),
            (0.5, 0.5): (1.0, 1.0),
            (-0.5, 0.5): (0.0, 1.0),
        }
        for vertex, uv in zip(quad.vertices, quad.texcoords, strict=True):
            assert expected[vertex[:2]] == uv

    def test_cube_has_face_uv_for_surface_materials(self, snapshot):
        """托盘板使用 cube 网格时仍提供可采样的面 UV，避免 OptiX 预热拒绝。"""
        scene = static_scene_desc_from_snapshot(snapshot)
        cube = next(mesh for mesh in scene.meshes if mesh.id == "cube")
        assert cube.texcoords is not None
        assert len(cube.texcoords) == len(cube.vertices) == 36
        top = cube.texcoords[6:12]
        assert top == ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0), (1.0, 1.0), (0.0, 1.0))

    def test_card_materials_bind_textures_per_slot(self, snapshot):
        """两卡独立材质：白 diffuse × 纹理相乘 = 原样卡面，texture_id 按槽绑定（#955）。"""
        scene = static_scene_desc_from_snapshot(snapshot)
        cards = {material.id: material for material in scene.materials if material.id.startswith("card/")}
        assert set(cards) == {"card/1", "card/2"}
        for material_id, material in cards.items():
            assert material.diffuse == (1.0, 1.0, 1.0)
            assert material.texture_id == material_id
        others = [material for material in scene.materials if not material.id.startswith("card/")]
        assert {material.id for material in others if material.texture_id is not None} == {
            "table/painted_steel",
            "tray_board/tray_default",
            *{f"block/{color}" for color in _BLOCK_FACE_SRGB},
            *{f"slot/{color}" for color in _BLOCK_FACE_SRGB},
        }

    def test_card_instances_reference_own_slot_material(self, snapshot):
        """每张任务卡实例引用自己的 card/<slot> 材质（不经 instance index 隐式猜）。"""
        frame = frame_desc_from_snapshot(snapshot)
        for card in snapshot.world.task_cards:
            own = [
                instance
                for instance in frame.instances
                if instance.material == f"card/{card.slot_index}" and instance.mesh == "quad"
            ]
            assert len(own) == 1, f"槽 {card.slot_index} 应恰有 1 个 card 实例"
            assert own[0].transform[3] == pytest.approx(card.base_x)
            assert own[0].transform[7] == pytest.approx(card.base_y)

    def test_card_instance_scale_matches_a5_geometry(self, snapshot):
        """卡实例 scale = 2×geometry.card_half_x/y（#1423 A5：尺寸单一数据源在实体
        CARD_HALF_X/Y，经 geometry snapshot 直达 native 描述——与 JS entities.js
        卡网格双端同值，无第二处尺寸字面量）。"""
        frame = frame_desc_from_snapshot(snapshot)
        geom = snapshot.world.geometry
        for card in snapshot.world.task_cards:
            own = next(
                instance
                for instance in frame.instances
                if instance.material == f"card/{card.slot_index}" and instance.mesh == "quad"
            )
            # 默认卡片 yaw=0（Rz(0)·diag(sx,sy,1)）：行主序 3×4 的 R00/R11 即缩放值
            assert own.transform[0] == pytest.approx(2.0 * geom.card_half_x)
            assert own.transform[5] == pytest.approx(2.0 * geom.card_half_y)

    def test_texture_descs_map_from_snapshot_textures(self, snapshot):
        """texture_descs_from_snapshot 唯一映射（#955）：只消费 snapshot.card_textures，
        id=card/<slot>，像素/指纹逐字段同源；不读 TaskCard.image（原始字节已清空）。
        #1417 起方块贴纸/槽色块的 print_mottle 固定资源与表面档案纹理同一通道
        下发（固定场景属性，无绑定 surface）。"""
        from simulator.render.snapshot import RenderSnapshot

        textures = texture_descs_from_snapshot(snapshot)
        assert [texture.id for texture in textures] == [
            "card/1",
            "card/2",
            "surface/steel/v1/albedo",
            "surface/steel/v1/normal",
            "surface/paper/v2/albedo",
            "surface/paper/v2/roughness",
            "surface/print_mottle/v2/albedo",
            "surface/print_mottle/v2/roughness",
            "surface/print_mottle/v2/normal",
            "surface/print_mottle/v1/albedo",
        ]
        assert all(card.image_bytes is None for card in snapshot.world.task_cards)  # 原始字节不进 adapter
        assert isinstance(snapshot, RenderSnapshot)
        for texture, source in zip(textures[:2], snapshot.card_textures, strict=True):
            assert texture.width == source.width
            assert texture.height == source.height
            assert texture.rgb8 == source.rgb8
            assert texture.fingerprint == source.fingerprint

    def test_block_face_colors_match_entities_js(self):
        """九色表与 JS COLOR_RGB 单一源一致（防跨语言漂移，issue #503 语义；
        #1421 追加青/粉/棕——正则表驱动自动覆盖新色）。"""
        text = _ENTITIES_JS.read_text(encoding="utf-8")
        js_colors = {name: int(value, 16) for name, value in re.findall(r"(\w+):\s*(0x[0-9a-fA-F]{6}),", text)}
        assert js_colors["red"] == _BLOCK_FACE_SRGB["red"]
        assert {name: js_colors[name] for name in _BLOCK_FACE_SRGB} == dict(_BLOCK_FACE_SRGB)

    def test_table_diffuse_is_linearized_greenish_gray(self, snapshot):
        scene = static_scene_desc_from_snapshot(snapshot)
        table = next(material for material in scene.materials if material.id.startswith("table/"))
        r, g, b = table.diffuse
        assert all(0.0 <= channel <= 1.0 for channel in (r, g, b))
        assert g == max(r, g, b)  # 0x9aa19b：灰绿，绿色分量最高（sRGB→线性保主序）

    def test_block_red_is_linear_pure_red(self, snapshot):
        scene = static_scene_desc_from_snapshot(snapshot)
        red = next(material for material in scene.materials if material.id == "block/red")
        r, g, b = red.diffuse
        # 2026-09-27 实机档案对齐后红色 = 0x7A190B（暗砖红，不再是纯红）：
        # sRGB (122,25,11)/255 → 线性 ≈ (0.194, 0.010, 0.003)
        assert r == pytest.approx(0.194, abs=0.01)
        assert g == pytest.approx(0.010, abs=0.005)
        assert b == pytest.approx(0.003, abs=0.005)
        assert r == max(r, g, b)  # 红通道仍为主序

    def test_surface_materials_carry_profile_pbr_params(self, snapshot):
        """table/tray_board 材质直传档案 PBR 四参数（#959：painted_steel 档案值逐项锁定）。"""
        scene = static_scene_desc_from_snapshot(snapshot)
        table = next(material for material in scene.materials if material.id == "table/painted_steel")
        assert (table.metalness, table.roughness, table.clearcoat, table.clearcoat_roughness) == (0.2, 0.5, 0.6, 0.2)
        tray = next(material for material in scene.materials if material.id == "tray_board/tray_default")
        assert (tray.metalness, tray.roughness, tray.clearcoat, tray.clearcoat_roughness) == (0.0, 0.85, 0.0, 0.0)

    def test_surface_materials_carry_physical_repeat(self, snapshot):
        scene = static_scene_desc_from_snapshot(snapshot)
        table = next(material for material in scene.materials if material.id == "table/painted_steel")
        tray = next(material for material in scene.materials if material.id == "tray_board/tray_default")
        assert table.repeat_u == pytest.approx(1.2 / 0.9)
        assert table.repeat_v == pytest.approx(1.2 / 0.9)
        assert tray.repeat_u == pytest.approx(0.297 / 0.9)
        assert tray.repeat_v == pytest.approx(0.21 / 0.9)

    def test_printed_and_fixed_materials_use_lambertian_degenerate_params(self, snapshot):
        """非 surface 材质的 Lambertian 精确退化组防线（m=0/r=1/cc=0，#948）。

        材质分类（2026-09 渲染对齐真机起）：「半光打印色」= block/*（九色贴纸，
        覆膜半光件——标量 roughness 0.55 × print_mottle v2 微表面贴图，脱离退化组
        是本任务目的：贴纸高光随视角/高度移动）；「哑光打印色」= slot/*（九色槽
        色块）+ card/*（任务卡）——纹理只退 diffuse 调制、退化组不变；「固定色」
        = block_side/tray_print_ink/flange/suction（纯 diffuse）。"""
        scene = static_scene_desc_from_snapshot(snapshot)
        excluded = {"table/painted_steel", "tray_board/tray_default"} | {f"block/{color}" for color in _BLOCK_FACE_SRGB}
        others = [material for material in scene.materials if material.id not in excluded]
        assert others, "退化组材质清单为空（场景结构变化，本测试需同步）"
        for material in others:
            assert (material.metalness, material.roughness, material.clearcoat, material.clearcoat_roughness) == (
                0.0,
                1.0,
                0.0,
                0.0,
            ), f"{material.id} 未取 Lambertian 退化组"
        printed = {material.id for material in others if material.texture_id is not None}
        assert printed == {f"slot/{color}" for color in _BLOCK_FACE_SRGB} | {"card/1", "card/2"}
        fixed = {material.id for material in others if material.texture_id is None}
        assert fixed == {"block_side", "tray_print_ink", "flange", "suction"}

    def test_block_sticker_materials_use_semigloss_pbr(self, snapshot):
        """九色贴纸（block/*）覆膜半光 PBR（2026-09 渲染对齐真机）：标量 roughness
        0.55（× v2 贴图基值 0.75 → 有效 ≈0.41 缎面）+ roughness/normal 微表面贴图
        + repeat 恒 1.0（一瓦盖满 30mm 贴片）；metalness/clearcoat 保持 0（打印件
        非金属、本票不加清漆层）。"""
        scene = static_scene_desc_from_snapshot(snapshot)
        for color in _BLOCK_FACE_SRGB:
            material = next(m for m in scene.materials if m.id == f"block/{color}")
            assert material.texture_id == BLOCK_PRINT_MOTTLE_TEXTURE_ID
            assert material.roughness_texture_id == BLOCK_PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID
            assert material.normal_texture_id == BLOCK_PRINT_MOTTLE_NORMAL_TEXTURE_ID
            assert (material.repeat_u, material.repeat_v) == (1.0, 1.0)
            assert (material.metalness, material.roughness) == (0.0, _BLOCK_STICKER_ROUGHNESS)
            assert (material.clearcoat, material.clearcoat_roughness) == (0.0, 0.0)

    def test_slot_materials_bind_print_mottle_albedo_only(self, snapshot):
        """槽色块（slot/*）哑光打印件：只挂 print_mottle albedo（diffuse 调制），
        不挂 roughness/normal 微表面图（真机槽色块是纸面打印哑光，无缎面高光），
        repeat 恒 1.0。"""
        scene = static_scene_desc_from_snapshot(snapshot)
        for color in _BLOCK_FACE_SRGB:
            material = next(m for m in scene.materials if m.id == f"slot/{color}")
            assert material.texture_id == SLOT_PRINT_MOTTLE_TEXTURE_ID
            assert material.roughness_texture_id is None
            assert material.normal_texture_id is None
            assert (material.repeat_u, material.repeat_v) == (1.0, 1.0)

    def test_block_print_mottle_texture_id_matches_entities_js(self):
        """打印斑驳纹理 id（#1417）与贴纸 PBR 标量（2026-09 渲染对齐真机）：JS
        entities.js 常量与 Python 单一源一致（防跨语言漂移）。"""
        text = _ENTITIES_JS.read_text(encoding="utf-8")
        for js_name, python_value in (
            ("PRINT_MOTTLE_TEXTURE_ID", BLOCK_PRINT_MOTTLE_TEXTURE_ID),
            ("PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID", BLOCK_PRINT_MOTTLE_ROUGHNESS_TEXTURE_ID),
            ("PRINT_MOTTLE_NORMAL_TEXTURE_ID", BLOCK_PRINT_MOTTLE_NORMAL_TEXTURE_ID),
            ("SLOT_PRINT_MOTTLE_TEXTURE_ID", SLOT_PRINT_MOTTLE_TEXTURE_ID),
        ):
            match = re.search(rf'{js_name} = "([^"]+)"', text)
            assert match is not None, f"entities.js 缺少 {js_name} 常量"
            assert match.group(1) == python_value
        match = re.search(r"STICKER_ROUGHNESS = ([0-9.]+)", text)
        assert match is not None, "entities.js 缺少 STICKER_ROUGHNESS 常量"
        assert float(match.group(1)) == _BLOCK_STICKER_ROUGHNESS

    def test_material_switch_changes_params_and_rejects_patch(self):
        """切 white_paper：参数与 id 变化，且纹理绑定 steel→paper 变化 →
        materials_patchable 返回原因（非 None = 不可 patch），render 侧走整棵 re-prepare
        （#956 表面纹理接入后档案切换恒属此类，#1148）。"""
        from simulator_optix import materials_patchable

        world = default_world(seed=42)
        default = static_scene_desc_from_snapshot(make_render_state().snapshot(world, VirtualCamera()))
        switched = static_scene_desc_from_snapshot(
            make_render_state(active_materials={"table": "white_paper", "tray_board": "tray_default"}).snapshot(
                world, VirtualCamera()
            )
        )
        assert materials_patchable(default, switched) is not None
        table = switched.materials[0]
        assert table.id == "table/white_paper"
        assert (table.metalness, table.roughness) == (0.0, 0.85)
        assert table.texture_id != default.materials[0].texture_id  # steel → paper 绑定变化


class TestFrameInstances:
    def test_instance_inventory(self, snapshot):
        frame = frame_desc_from_snapshot(snapshot)
        meshes = [instance.mesh for instance in frame.instances]
        # 台面 1 + 托盘板 1 + 槽色块 6 + 打印纹环条 6槽×20环×4条 + 方块（本体+贴纸）
        # 12 + 任务卡 2 + 工具头 3
        assert len(frame.instances) == 25 + 6 * _RING_COUNT * 4
        assert meshes.count("quad") == 1 + 6 + 6 * _RING_COUNT * 4 + 6 + 2  # 台面 + 槽色块 + 环条 + 贴纸 + 卡
        assert meshes.count("cube") == 7  # 托盘板 + 方块本体（相机盒不进 OptiX 场景）
        assert meshes.count("prism") == 3  # 法兰盘 + 吸盘柱 + 吸嘴

    def test_ring_layout_constants_match_tray_print_js(self):
        """框线版式固定常量与 JS tray_print.js 单一源一致（#1347，防跨语言漂移）；
        可调线宽（#1350）锁「JS 默认常量 = 服务端 mount 默认值」——两端都消费
        运行值（快照/载荷），默认值同源是漂移防线。"""
        text = _TRAY_PRINT_JS.read_text(encoding="utf-8")
        js = {name: float(value) for name, value in re.findall(r"export const (\w+) = ([0-9.]+);", text)}
        assert js["RING_COUNT"] == _RING_COUNT
        assert js["RING_FIRST_OFFSET"] == pytest.approx(_RING_FIRST_OFFSET_M)
        assert js["RING_SPACING"] == pytest.approx(_RING_SPACING_M)
        assert js["DEFAULT_RING_LINE_WIDTH"] == pytest.approx(DEFAULT_TRAY_LINE_WIDTH_M)

    def test_tray_print_ring_strips_geometry(self, snapshot):
        """打印纹环条（#1347/#1350）：每槽 20 环 × 4 条；环带半宽自色块外缘 0.5mm
        起 1mm 等距（任务书规格）；线宽 = 快照运行值（默认 0.2mm）；条中心 z =
        板顶 + 0.8mm（JS decal 同高）。"""
        world = snapshot.world
        geometry = world.geometry
        line_width = snapshot.tray_line_width
        assert line_width == pytest.approx(DEFAULT_TRAY_LINE_WIDTH_M)  # 默认 0.2mm（#1350）
        frame = frame_desc_from_snapshot(snapshot)
        strips = [i for i in frame.instances if i.material == "tray_print_ink"]
        assert len(strips) == len(world.tray.slots) * _RING_COUNT * 4
        # default_world 托盘 yaw=0（旋转单位阵），条尺寸/槽心偏移可从对角与平移直读；
        # 条世界坐标 = 托盘 pose3d 平移 + 托盘局部偏移（局部 = 槽位 − 托盘心）
        tray = world.tray
        assert tray.yaw == pytest.approx(0.0)
        plate_top_z = geometry.plate_thickness / 2.0
        for slot_index, (_, slot_x, slot_y) in enumerate(world.tray.slots):
            base_x = tray.pose3d[0] + (slot_x - tray.x)
            base_y = tray.pose3d[1] + (slot_y - tray.y)
            own = strips[slot_index * _RING_COUNT * 4 : (slot_index + 1) * _RING_COUNT * 4]
            for k in range(_RING_COUNT):
                h = geometry.slot_patch_half + _RING_FIRST_OFFSET_M + k * _RING_SPACING_M
                w = line_width
                ring = own[k * 4 : (k + 1) * 4]
                # 上/下横条：宽 2h+w、厚 w、中心 y = ±h（托盘局部系）
                for strip, oy in ((ring[0], h), (ring[1], -h)):
                    assert strip.transform[0] == pytest.approx(2.0 * h + w)
                    assert strip.transform[5] == pytest.approx(w)
                    assert strip.transform[3] == pytest.approx(base_x)
                    assert strip.transform[7] == pytest.approx(base_y + oy)
                # 左/右竖条：厚 w、长 2h−w、中心 x = ∓h
                for strip, ox in ((ring[2], -h), (ring[3], h)):
                    assert strip.transform[0] == pytest.approx(w)
                    assert strip.transform[5] == pytest.approx(2.0 * h - w)
                    assert strip.transform[3] == pytest.approx(base_x + ox)
                    assert strip.transform[7] == pytest.approx(base_y)
                for strip in ring:
                    assert strip.mesh == "quad"
                    # 条中心 z = 托盘面中心 z + 板顶 + 0.8mm
                    assert strip.transform[11] == pytest.approx(tray.pose3d[2] + plate_top_z + 0.0008)
        # 规格锚（默认线宽 0.2mm）：首环内缘距色块外缘 0.4mm（0.5mm − 0.1mm 半线宽），
        # 最外环外缘距色块外缘 19.6mm（0.5mm + 19×1mm + 0.1mm 半线宽）
        inner_edge = _RING_FIRST_OFFSET_M - line_width / 2
        outer_edge = _RING_FIRST_OFFSET_M + (_RING_COUNT - 1) * _RING_SPACING_M + line_width / 2
        assert inner_edge == pytest.approx(0.0004)
        assert outer_edge == pytest.approx(0.0196)

    def test_tray_print_ring_strips_follow_snapshot_line_width(self):
        """线宽是快照运行值（#1350 面板可调）：非默认线宽经 RenderState 构造注入后，
        环条几何跟随变化（不是模块常量）。"""
        world = default_world(seed=42)
        custom = 0.0003
        snapshot = make_render_state(tray_line_width=custom).snapshot(world, VirtualCamera())
        frame = frame_desc_from_snapshot(snapshot)
        strips = [i for i in frame.instances if i.material == "tray_print_ink"]
        # 首槽首环上横条：厚 = 线宽
        assert strips[0].transform[5] == pytest.approx(custom)
        # 竖条长 = 2h−w 随线宽缩短（h = 槽半宽 + 首线偏移）
        h = snapshot.world.geometry.slot_patch_half + _RING_FIRST_OFFSET_M
        assert strips[2].transform[5] == pytest.approx(2.0 * h - custom)

    def test_table_transform_places_workbench(self, snapshot):
        frame = frame_desc_from_snapshot(snapshot)
        table = frame.instances[0]
        assert table.mesh == "quad"
        wb_x, wb_y, wb_yaw, _ = snapshot.world.workbench
        assert table.transform[3] == pytest.approx(wb_x)
        assert table.transform[7] == pytest.approx(wb_y)
        assert table.transform[11] == pytest.approx(0.0)  # 台面贴 z=0
        half = snapshot.world.geometry.table_half_extent
        assert table.transform[0] == pytest.approx(2.0 * half)  # 单位面片缩放到全幅
        assert table.transform[5] == pytest.approx(2.0 * half)

    def test_block_sticker_sits_on_local_plus_z_face(self, snapshot):
        """方块贴纸面片中心 = 方块中心 + R·(0, 0, height/2 + 0.1mm)（局部 +Z 彩色面，
        issue #503；#1422 高度 per-block——贴纸抬到半高而非半边长；期望值经公共
        四元数原语计算，不复刻 params 的组合链）。"""
        from robot_protocol.pose import quaternion_to_rotation_matrix

        block = snapshot.world.blocks[0]
        x, y, z, qw, qx, qy, qz = block.pose3d
        rotation = quaternion_to_rotation_matrix(qw, qx, qy, qz)
        local = rotation @ [0.0, 0.0, block.height / 2.0 + 0.0001]
        frame = frame_desc_from_snapshot(snapshot)
        # block/{color} + quad 的实例唯一 = 方块贴纸（槽色块自 2026-09 渲染对齐起
        # 拆 slot/{color} 哑光材质，不再与贴纸共享材质 id）
        candidates = [
            instance
            for instance in frame.instances
            if instance.material == f"block/{block.color}" and instance.mesh == "quad"
        ]
        assert len(candidates) == 1
        sticker = candidates[0]
        assert sticker.transform[3] == pytest.approx(x + local[0], abs=1e-9)
        assert sticker.transform[7] == pytest.approx(y + local[1], abs=1e-9)
        assert sticker.transform[11] == pytest.approx(z + local[2], abs=1e-9)

    def test_nine_blocks_instance_edge_and_height_are_per_block(self):
        """块实例缩放 per-block（#1421/#1422）：六色 0.03、青/粉/棕 28mm 块本体与贴纸
        面片尺寸取 block.edge；本体 z 轴缩放与贴纸抬高取 block.height（默认等高
        16mm，2026-09-27 实测）——与 WebGL buildEntities 同数据源（blocks[].edge/height）。"""
        world = default_world(nine_blocks=True, seed=42)
        snapshot = make_render_state().snapshot(world, VirtualCamera())
        frame = frame_desc_from_snapshot(snapshot)
        blocks = snapshot.world.blocks
        assert len(blocks) == 9
        bodies = [i for i in frame.instances if i.mesh == "cube" and i.material == "block_side"]
        for block in blocks:
            body = min(
                bodies, key=lambda i: abs(i.transform[3] - block.pose3d[0]) + abs(i.transform[7] - block.pose3d[1])
            )
            # 块姿态含 yaw 旋转（默认散摆 yaw≠0），缩放读旋转列范数（轴对齐缩放 3×4 第一列 = R·(edge,0,0)）；
            # 第三列 = R·(0,0,height)（#1422 高度 z 轴缩放）
            assert math.hypot(body.transform[0], body.transform[4], body.transform[8]) == pytest.approx(block.edge)
            assert math.hypot(body.transform[2], body.transform[6], body.transform[10]) == pytest.approx(block.height)
            sticker = next(
                i
                for i in frame.instances
                if i.mesh == "quad"
                and i.material == f"block/{block.color}"
                and abs(i.transform[3] - block.pose3d[0]) < 1e-9
            )
            assert math.hypot(sticker.transform[0], sticker.transform[4], sticker.transform[8]) == pytest.approx(
                block.edge
            )
        # 三色边长锚：青/粉/棕贴纸第一列范数恒 0.028（本体已在循环内逐块断言）；
        # 默认九块等高（2026-09-27 实测 16mm；取代 #1422 差异化高度）
        for color in ("cyan", "pink", "brown"):
            assert any(
                i.material == f"block/{color}"
                and i.mesh == "quad"
                and math.hypot(i.transform[0], i.transform[4], i.transform[8]) == pytest.approx(0.028)
                for i in frame.instances
            )
        heights = {block.color: block.height for block in blocks}
        assert set(heights.values()) == {DEFAULT_BLOCK_HEIGHT}
        assert len(heights) == 9


class TestCameraMapping:
    def test_camera_desc_scales_axes_by_tan_half_fov(self, snapshot):
        frame = frame_desc_from_snapshot(snapshot)
        camera = frame.camera
        source = snapshot.camera
        assert camera.eye == source.eye
        assert camera.w == source.w
        tan_h = (source.width / 2.0) / source.fx
        tan_v = (source.height / 2.0) / source.fy
        assert math.hypot(*camera.u) == pytest.approx(tan_h)
        assert math.hypot(*camera.v) == pytest.approx(tan_v)
        # 方向保持：u/v 与源轴同向（非取反）
        assert camera.u[0] == pytest.approx(source.u[0] * tan_h, rel=1e-6)

    def test_camera_desc_tan_half_follows_fov_override(self):
        """#1413（SP-P2-2）：fov 覆盖重算 fx → native camera 描述 u/v 幅值
        （tan_half_h=(width/2)/fx、tan_half_v=(height/2)/fy）联动随动——「OptiX
        侧零改动」从静态核对升级为纯函数测试锁定（无 GPU，仅 desc 值对象）。"""
        world = default_world(seed=42)
        state = make_render_state()
        state.set_camera_fov(40.0)
        snapshot = state.snapshot(world, VirtualCamera())
        source = snapshot.camera
        # 40° 覆盖已生效（≠ 缺省构造期内参），native 描述按重算后的 fx 取 tan 半角
        tan_h = (source.width / 2.0) / source.fx
        tan_v = (source.height / 2.0) / source.fy
        frame = frame_desc_from_snapshot(snapshot)
        assert math.hypot(*frame.camera.u) == pytest.approx(tan_h)
        assert math.hypot(*frame.camera.v) == pytest.approx(tan_v)

    def test_frame_exposure_maps_from_snapshot(self):
        """#1414：FrameDesc.exposure 直映射 snapshot.exposure（native 后处理在
        Neutral 曲线前乘）——默认快照 1.0、set_exposure 后随动（纯函数测试锁定，
        无 GPU；内核接线由 optix_gpu 曝光语义测试覆盖）。"""
        world = default_world(seed=42)
        state = make_render_state()
        assert frame_desc_from_snapshot(state.snapshot(world, VirtualCamera())).exposure == pytest.approx(1.0)
        state.set_exposure(1.5)
        snapshot = state.snapshot(world, VirtualCamera())
        frame = frame_desc_from_snapshot(snapshot)
        assert frame.exposure == pytest.approx(1.5)
        assert frame.native_payload(static_scene_desc_from_snapshot(snapshot))["exposure"] == pytest.approx(1.5)

    def test_frame_grain_maps_from_snapshot(self):
        """#1419：FrameDesc.grain 直映射 snapshot.grain（native 最终内核 tone map
        后线性域加噪）——默认快照 0.012（真机实测对齐值）、set_grain 后随动（纯
        函数测试锁定，无 GPU；内核接线由 optix_gpu 颗粒语义测试覆盖）。"""
        world = default_world(seed=42)
        state = make_render_state()
        assert frame_desc_from_snapshot(state.snapshot(world, VirtualCamera())).grain == pytest.approx(0.012)
        state.set_grain(0.02)
        snapshot = state.snapshot(world, VirtualCamera())
        frame = frame_desc_from_snapshot(snapshot)
        assert frame.grain == pytest.approx(0.02)
        assert frame.native_payload(static_scene_desc_from_snapshot(snapshot))["grain"] == pytest.approx(0.02)


class TestLightingSemantics:
    def test_default_preset_key_light_emission_anchor(self, snapshot):
        """default 档主光 emission 绝对锚：#1418 光照氛围对齐后 = 白光 ×1.55 强度
        ×6.5 换算 = 10.075（旧 P0 标定值 6.5 = ×1.0×6.5；#990 换算常数 6.5 锚未动，
        强度上调经预设 sun.intensity 表达）。面积光边长 = key_light_size（0.65，
        旧 0.5，#1418 半影加宽对齐实拍软阴影）。"""
        frame = frame_desc_from_snapshot(snapshot)
        key = frame.key_light
        assert key.emission == pytest.approx((10.075, 10.075, 10.075), rel=1e-3)
        assert math.hypot(*key.edge_u) == pytest.approx(0.65)
        assert math.hypot(*key.edge_v) == pytest.approx(0.65)
        assert math.hypot(*key.normal) == pytest.approx(1.0)
        sun = snapshot.lighting.presets["default"].sun
        direction = [sun.target[i] - sun.position[i] for i in range(3)]
        assert sum(key.normal[i] * direction[i] for i in range(3)) > 0  # 法线朝照射方向（#990：曾反向致主光恒灭）

    def test_environment_gradient_from_ambient(self, snapshot):
        """环境光渐变：顶部 = ambient×PT 换算，底部减半（对齐 WebGL PT bottomColor×0.5，#990）。

        #1418：0.6×0.65 → 0.95×0.80 = 0.76（环境光提亮 + PT 环境换算 0.65→0.80）。
        """
        frame = frame_desc_from_snapshot(snapshot)
        expected = 0.95 * 0.80  # 白环境光 0.95 强度 × 0.80 PT 换算
        assert frame.environment_top == pytest.approx((expected, expected, expected), abs=1e-6)
        assert frame.environment_bottom == pytest.approx(tuple(c * 0.5 for c in frame.environment_top), abs=1e-6)

    def test_wrist_light_at_camera_with_calibrated_emission(self, snapshot):
        """腕部光 emission 绝对锚（#1149）：期望字面量按 IEC 61966-2-1 手工导出
        （0xfff2e0 → 线性 1.0/0.8879/0.7454，× 0.8 强度 × 0.0225 换算），R 通道
        0.018 即 P0 探针（#914）标定量级——不 import 生产 _WRIST_EMISSION_SCALE
        自证期望，换算常数或 yaml 色/强度任一漂移时本锚报警；三通道全锁（原断言
        只查 R 且期望由被测常数算出，漂移恒绿）。"""
        frame = frame_desc_from_snapshot(snapshot)
        assert frame.wrist_position == snapshot.camera.eye
        assert frame.wrist_on is snapshot.wrist_light
        assert frame.wrist_emission == pytest.approx((0.018, 0.015983, 0.013417), rel=1e-3)

    def test_dim_preset_darkens_environment(self):
        world = default_world(seed=42)
        snapshot = make_render_state(active_lighting="dim").snapshot(world, VirtualCamera())
        frame = frame_desc_from_snapshot(snapshot)
        dim_level = frame.environment_bottom[0]
        frame_default = frame_desc_from_snapshot(make_render_state().snapshot(world, VirtualCamera()))
        assert dim_level < frame_default.environment_bottom[0]
