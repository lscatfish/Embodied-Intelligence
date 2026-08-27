"""静态场景 / 逐帧描述的 Python 参数校验（#924：普通无 GPU 环境可测）。"""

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
)

_TRIANGLE = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))
_IDENTIFY12 = (1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0)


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
        mesh_id, flat = mesh.native_payload()
        assert mesh_id == "cube"
        assert flat == (0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)


class TestMaterialAndScene:
    def test_rejects_bad_diffuse(self):
        with pytest.raises(ValueError, match="diffuse"):
            MaterialDesc("red", (1.0, 0.0))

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
        }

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
