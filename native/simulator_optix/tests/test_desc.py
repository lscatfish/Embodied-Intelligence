# SPDX-License-Identifier: Apache-2.0
"""静态场景 / 逐帧描述的 Python 参数校验（#924：普通无 GPU 环境可测）。"""

import hashlib
import math

import pytest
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

_TRIANGLE = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
_QUAD_UV = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0), (1.0, 1.0), (0.0, 1.0))
_IDENTIFY12 = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)
_FINGERPRINT = hashlib.sha256(b"pixel").hexdigest()


def _texture(texture_id: str = "card/1", width: int = 2, height: int = 2) -> TextureDesc:
    # rgb8 固定 2×2（4 像素）——尺寸参数与字节数解耦，长度校验用例才能制造不一致
    return TextureDesc(
        id=texture_id,
        width=width,
        height=height,
        rgb8=bytes([255, 0, 0] * 4),
        fingerprint=_FINGERPRINT,
    )


def _scene() -> StaticSceneDesc:
    return StaticSceneDesc(
        meshes=(MeshDesc("cube", _TRIANGLE * 12),),
        materials=(MaterialDesc("grey", (0.4, 0.4, 0.4)), MaterialDesc("red", (1.0, 0.0, 0.0))),
    )


def _frame() -> FrameDesc:
    return FrameDesc(
        instances=(InstanceDesc("cube", "red", _IDENTIFY12),),
        camera=CameraDesc((0.0, 0.0, 2.0), (1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, -1.0)),
        key_light=AreaLightDesc(
            (-0.25, -0.1, 1.0), (0.5, 0.0, 0.0), (0.0, 0.5, 0.0), (0.0, 0.0, -1.0), (6.5, 6.5, 6.5)
        ),
        wrist_position=(0.03, 0.02, 1.9),
        wrist_emission=(0.018, 0.017, 0.015),
        wrist_on=True,
        environment_bottom=(0.468, 0.494, 0.533),
        environment_top=(0.598, 0.611, 0.65),
    )


class TestMeshDesc:
    def test_rejects_empty_id(self):
        with pytest.raises(ValueError, match="网格 id"):
            MeshDesc("", _TRIANGLE)

    def test_rejects_fewer_than_one_triangle(self):
        with pytest.raises(ValueError, match="至少包含 1 个三角形"):
            MeshDesc("cube", _TRIANGLE[:2])

    def test_rejects_non_finite_vertex(self):
        bad = ((math.inf, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
        with pytest.raises(ValueError, match="有限浮点数"):
            MeshDesc("cube", bad)

    def test_native_payload_flattens_vertices(self):
        mesh = MeshDesc("cube", _TRIANGLE * 2)
        mesh_id, flat, texcoords = mesh.native_payload()
        assert mesh_id == "cube"
        assert flat == (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)
        assert texcoords == ()  # 无 UV → 空

    def test_texcoords_length_must_match_vertices(self):
        with pytest.raises(ValueError, match="texcoords 长度"):
            MeshDesc("quad", _TRIANGLE * 2, texcoords=_QUAD_UV[:5])

    def test_texcoords_rejects_non_finite(self):
        bad = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 0.0), (1.0, 1.0), (math.nan, 1.0))
        with pytest.raises(ValueError, match="UV 必须是 2 个有限浮点数"):
            MeshDesc("quad", _TRIANGLE * 2, texcoords=bad)

    def test_native_payload_flattens_texcoords(self):
        mesh = MeshDesc("quad", _TRIANGLE * 2, texcoords=_QUAD_UV)
        _, _, texcoords = mesh.native_payload()
        assert texcoords == (0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 0.0, 1.0, 1.0, 0.0, 1.0)


class TestTextureDesc:
    def test_rejects_bad_length(self):
        with pytest.raises(ValueError, match="rgb8 长度"):
            _texture(width=2, height=3)  # rgb8 仍 2×2，与声明尺寸不符

    def test_rejects_non_positive_size(self):
        with pytest.raises(ValueError, match="尺寸必须为正"):
            _texture(width=0, height=2)

    def test_rejects_short_fingerprint(self):
        with pytest.raises(ValueError, match="64 位十六进制"):
            TextureDesc("card/1", 2, 2, bytes(12), "abc")

    def test_rejects_non_hex_fingerprint(self):
        with pytest.raises(ValueError, match="64 位十六进制"):
            TextureDesc("card/1", 2, 2, bytes(12), "z" * 64)

    def test_rejects_empty_id(self):
        with pytest.raises(ValueError, match="纹理 id"):
            TextureDesc("", 2, 2, bytes(12), _FINGERPRINT)

    def test_accepts_valid_texture(self):
        texture = _texture()
        assert texture.rgb8 == bytes([255, 0, 0] * 4)
        assert texture.fingerprint == _FINGERPRINT


class TestMaterialAndScene:
    def test_rejects_bad_diffuse(self):
        with pytest.raises(ValueError, match="diffuse"):
            MaterialDesc("red", (1.0, 0.0))

    def test_rejects_empty_texture_id(self):
        with pytest.raises(ValueError, match="texture_id"):
            MaterialDesc("card", (1.0, 1.0, 1.0), texture_id="")

    def test_rejects_empty_meshes(self):
        with pytest.raises(ValueError, match="至少包含一个网格"):
            StaticSceneDesc(meshes=(), materials=(MaterialDesc("red", (1.0, 0.0, 0.0)),))

    def test_rejects_empty_materials(self):
        with pytest.raises(ValueError, match="至少包含一档材质"):
            StaticSceneDesc(meshes=(MeshDesc("cube", _TRIANGLE * 12),), materials=())

    def test_rejects_duplicate_mesh_ids(self):
        mesh = MeshDesc("cube", _TRIANGLE * 12)
        with pytest.raises(ValueError, match="网格 id 重复"):
            StaticSceneDesc(meshes=(mesh, mesh), materials=(MaterialDesc("red", (1.0, 0.0, 0.0)),))

    def test_rejects_duplicate_material_ids(self):
        material = MaterialDesc("red", (1.0, 0.0, 0.0))
        with pytest.raises(ValueError, match="材质 id 重复"):
            StaticSceneDesc(meshes=(MeshDesc("cube", _TRIANGLE * 12),), materials=(material, material))

    def test_allows_shared_texture_binding_across_material_records(self):
        scene = StaticSceneDesc(
            meshes=(MeshDesc("quad", _TRIANGLE * 2),),
            materials=(
                MaterialDesc("card/1", (1.0, 1.0, 1.0), texture_id="card/1"),
                MaterialDesc("card/2", (1.0, 1.0, 1.0), texture_id="card/1"),
            ),
        )
        assert scene.declared_texture_ids() == ("card/1",)

    def test_payloads_carry_texcoords_and_texture_binding(self):
        scene = StaticSceneDesc(
            meshes=(MeshDesc("quad", _TRIANGLE * 2, texcoords=_QUAD_UV),),
            materials=(
                MaterialDesc("card/1", (1.0, 1.0, 1.0), texture_id="card/1"),
                MaterialDesc("plain", (0.5, 0.5, 0.5)),
            ),
        )
        assert scene.mesh_payload()[0] == (
            "quad",
            (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0),
            (0.0, 0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 0.0, 1.0, 1.0, 0.0, 1.0),
        )
        assert scene.material_payload() == (
            ("card/1", (1.0, 1.0, 1.0), "card/1", "", "", 0.0, 1.0, 0.0, 0.0, 1.0, 1.0),
            ("plain", (0.5, 0.5, 0.5), "", "", "", 0.0, 1.0, 0.0, 0.0, 1.0, 1.0),
        )

    def test_pbr_fields_default_to_lambertian_degenerate(self):
        """缺省 PBR 参数组 = Lambertian 精确退化组（m=0/r=1/cc=0，#948 防线）。"""
        material = MaterialDesc("red", (1.0, 0.0, 0.0))
        assert (material.metalness, material.roughness, material.clearcoat, material.clearcoat_roughness) == (
            0.0,
            1.0,
            0.0,
            0.0,
        )

    def test_pbr_fields_in_payload(self):
        material = MaterialDesc(
            "steel", (0.4, 0.4, 0.4), metalness=0.2, roughness=0.5, clearcoat=0.6, clearcoat_roughness=0.2
        )
        scene = StaticSceneDesc(meshes=(MeshDesc("cube", _TRIANGLE * 12),), materials=(material,))
        assert scene.material_payload() == (("steel", (0.4, 0.4, 0.4), "", "", "", 0.2, 0.5, 0.6, 0.2, 1.0, 1.0),)

    def test_rejects_out_of_range_pbr_field(self):
        with pytest.raises(ValueError, match="metalness"):
            MaterialDesc("bad", (1.0, 0.0, 0.0), metalness=1.5)

    def test_rejects_non_numeric_pbr_field(self):
        with pytest.raises(ValueError, match="roughness"):
            MaterialDesc("bad", (1.0, 0.0, 0.0), roughness="0.5")

    def test_declared_texture_ids_sorted_and_unique(self):
        scene = StaticSceneDesc(
            meshes=(MeshDesc("quad", _TRIANGLE * 2),),
            materials=(
                MaterialDesc("card/2", (1.0, 1.0, 1.0), texture_id="card/2"),
                MaterialDesc("card/1", (1.0, 1.0, 1.0), texture_id="card/1"),
                MaterialDesc("plain", (0.5, 0.5, 0.5)),
            ),
        )
        assert scene.declared_texture_ids() == ("card/1", "card/2")


class TestMaterialsPatchable:
    """materials_patchable（#959）：SBT 增量 patch 的结构兼容性判定。"""

    def test_param_or_id_change_is_patchable(self):
        from simulator_optix import materials_patchable

        old = _scene()
        new = StaticSceneDesc(
            meshes=old.meshes,
            materials=(
                MaterialDesc("grey_v2", (0.5, 0.5, 0.5), metalness=0.3),
                MaterialDesc("red", (1.0, 0.0, 0.0), roughness=0.4, clearcoat=0.6),
            ),
        )
        assert materials_patchable(old, new) is None

    def test_mesh_change_rejected(self):
        from simulator_optix import materials_patchable

        old = _scene()
        new = StaticSceneDesc(meshes=(MeshDesc("cube", _TRIANGLE * 4),), materials=old.materials)
        assert "网格" in materials_patchable(old, new)

    def test_material_count_change_rejected(self):
        from simulator_optix import materials_patchable

        old = _scene()
        new = StaticSceneDesc(meshes=old.meshes, materials=old.materials[:1])
        assert "数量" in materials_patchable(old, new)

    def test_texture_binding_change_rejected(self):
        from simulator_optix import materials_patchable

        old = StaticSceneDesc(
            meshes=(MeshDesc("quad", _TRIANGLE * 2, texcoords=_QUAD_UV),),
            materials=(MaterialDesc("card/1", (1.0, 1.0, 1.0), texture_id="card/1"),),
        )
        new = StaticSceneDesc(
            meshes=old.meshes,
            materials=(MaterialDesc("card/1", (1.0, 1.0, 1.0)),),
        )
        assert "纹理绑定" in materials_patchable(old, new)


class TestFrameDesc:
    def test_rejects_empty_instances(self):
        frame = _frame()
        with pytest.raises(ValueError, match="至少包含一个实例"):
            FrameDesc(
                instances=(),
                camera=frame.camera,
                key_light=frame.key_light,
                wrist_position=frame.wrist_position,
                wrist_emission=frame.wrist_emission,
                wrist_on=True,
                environment_bottom=frame.environment_bottom,
                environment_top=frame.environment_top,
            )

    def test_rejects_non_bool_wrist_on(self):
        frame = _frame()
        with pytest.raises(ValueError, match="wrist_on"):
            FrameDesc(
                instances=frame.instances,
                camera=frame.camera,
                key_light=frame.key_light,
                wrist_position=frame.wrist_position,
                wrist_emission=frame.wrist_emission,
                wrist_on=1,
                environment_bottom=frame.environment_bottom,
                environment_top=frame.environment_top,
            )

    def test_rejects_short_transform(self):
        with pytest.raises(ValueError, match="12 个有限浮点数"):
            InstanceDesc("cube", "red", _IDENTIFY12[:11])

    def test_rejects_non_finite_transform(self):
        transform = list(_IDENTIFY12)
        transform[3] = math.nan
        with pytest.raises(ValueError, match="有限浮点数"):
            InstanceDesc("cube", "red", tuple(transform))

    def test_rejects_non_finite_camera(self):
        with pytest.raises(ValueError, match="相机 w"):
            CameraDesc((0.0, 0.0, 2.0), (1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, math.nan))

    def test_exposure_defaults_to_one_and_validates_positive_finite(self):
        """#1414：exposure 尾部默认字段（1.0 恒等）+ 结构校验（有限正数）——面板
        量程政策 [0.25,4.0] 归 src 侧 mount.validate_exposure，本处不复制。"""
        frame = _frame()
        assert frame.exposure == 1.0  # 默认恒等（与未接曝光链路逐位一致）
        assert FrameDesc(
            instances=frame.instances,
            camera=frame.camera,
            key_light=frame.key_light,
            wrist_position=frame.wrist_position,
            wrist_emission=frame.wrist_emission,
            wrist_on=True,
            environment_bottom=frame.environment_bottom,
            environment_top=frame.environment_top,
            exposure=1.5,
        ).exposure == 1.5
        with pytest.raises(ValueError, match="exposure"):
            FrameDesc(
                instances=frame.instances,
                camera=frame.camera,
                key_light=frame.key_light,
                wrist_position=frame.wrist_position,
                wrist_emission=frame.wrist_emission,
                wrist_on=True,
                environment_bottom=frame.environment_bottom,
                environment_top=frame.environment_top,
                exposure=0.0,  # 非正数
            )
        with pytest.raises(ValueError, match="exposure"):
            FrameDesc(
                instances=frame.instances,
                camera=frame.camera,
                key_light=frame.key_light,
                wrist_position=frame.wrist_position,
                wrist_emission=frame.wrist_emission,
                wrist_on=True,
                environment_bottom=frame.environment_bottom,
                environment_top=frame.environment_top,
                exposure=math.inf,  # 非有限
            )

    def test_grain_defaults_to_off_and_validates_non_negative_finite(self):
        """#1419：grain 尾部默认字段（0.0 = 关闭颗粒，像素级直通红线）+ 结构校验
        （有限非负）——面板量程政策 [0.0,0.05] 归 src 侧 mount.validate_grain，
        本处不复制。"""
        frame = _frame()
        assert frame.grain == 0.0  # 默认关闭（与未接颗粒链路逐位一致）
        assert FrameDesc(
            instances=frame.instances,
            camera=frame.camera,
            key_light=frame.key_light,
            wrist_position=frame.wrist_position,
            wrist_emission=frame.wrist_emission,
            wrist_on=True,
            environment_bottom=frame.environment_bottom,
            environment_top=frame.environment_top,
            grain=0.012,
        ).grain == 0.012
        with pytest.raises(ValueError, match="grain"):
            FrameDesc(
                instances=frame.instances,
                camera=frame.camera,
                key_light=frame.key_light,
                wrist_position=frame.wrist_position,
                wrist_emission=frame.wrist_emission,
                wrist_on=True,
                environment_bottom=frame.environment_bottom,
                environment_top=frame.environment_top,
                grain=-0.001,  # 负数
            )
        with pytest.raises(ValueError, match="grain"):
            FrameDesc(
                instances=frame.instances,
                camera=frame.camera,
                key_light=frame.key_light,
                wrist_position=frame.wrist_position,
                wrist_emission=frame.wrist_emission,
                wrist_on=True,
                environment_bottom=frame.environment_bottom,
                environment_top=frame.environment_top,
                grain=math.inf,  # 非有限
            )


class TestNativePayload:
    def test_resolves_ids_to_indices(self):
        scene = _scene()
        scene = StaticSceneDesc(
            meshes=(MeshDesc("plane", _TRIANGLE * 2), MeshDesc("cube", _TRIANGLE * 12)),
            materials=scene.materials,
        )
        frame = FrameDesc(
            instances=(InstanceDesc("cube", "red", _IDENTIFY12), InstanceDesc("plane", "grey", _IDENTIFY12)),
            camera=_frame().camera,
            key_light=_frame().key_light,
            wrist_position=(0.03, 0.02, 1.9),
            wrist_emission=(0.018, 0.017, 0.015),
            wrist_on=False,
            environment_bottom=(0.1, 0.1, 0.1),
            environment_top=(0.9, 0.9, 0.9),
        )
        payload = frame.native_payload(scene)
        assert payload["instances"] == [(1, 1, _IDENTIFY12), (0, 0, _IDENTIFY12)]
        assert payload["wrist_on"] is False

    def test_payload_covers_all_native_keyword_arguments(self):
        payload = _frame().native_payload(_scene())
        assert set(payload) == {
            "instances",
            "camera_eye",
            "camera_u",
            "camera_v",
            "camera_w",
            "key_corner",
            "key_edge_u",
            "key_edge_v",
            "key_normal",
            "key_emission",
            "wrist_position",
            "wrist_emission",
            "wrist_on",
            "environment_bottom",
            "environment_top",
            "exposure",  # #1414 通光量（native 后处理 Neutral 曲线前乘）
            "grain",  # #1419 出图颗粒（native 最终内核 tone map 后线性域加噪）
        }
        assert payload["exposure"] == 1.0
        assert payload["grain"] == 0.0

    def test_unknown_mesh_id_fails_before_native(self):
        frame = _frame()
        broken = FrameDesc(
            instances=(InstanceDesc("ghost", "red", _IDENTIFY12),),
            camera=frame.camera,
            key_light=frame.key_light,
            wrist_position=frame.wrist_position,
            wrist_emission=frame.wrist_emission,
            wrist_on=True,
            environment_bottom=frame.environment_bottom,
            environment_top=frame.environment_top,
        )
        with pytest.raises(ValueError, match="未 prepare 的网格 id 'ghost'"):
            broken.native_payload(_scene())

    def test_unknown_material_id_fails_before_native(self):
        frame = _frame()
        broken = FrameDesc(
            instances=(InstanceDesc("cube", "glow", _IDENTIFY12),),
            camera=frame.camera,
            key_light=frame.key_light,
            wrist_position=frame.wrist_position,
            wrist_emission=frame.wrist_emission,
            wrist_on=True,
            environment_bottom=frame.environment_bottom,
            environment_top=frame.environment_top,
        )
        with pytest.raises(ValueError, match="未 prepare 的材质 id 'glow'"):
            broken.native_payload(_scene())
