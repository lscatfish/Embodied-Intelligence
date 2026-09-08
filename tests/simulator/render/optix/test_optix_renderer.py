# SPDX-License-Identifier: Apache-2.0
"""OptixRenderer adapter 测试（#925）：注入 fake `_native`（只伪造 GPU I/O 边界，
wheel 门面/desc 值对象/params 转换全是生产代码），断公开 prepare/render/close 与
snapshot→params 语义；fake 不复刻 native 数学。

需要 optix extra（wheel 的 Python 门面与 desc；无 GPU 调用）——未装 wheel 的
环境整体跳过（登记见 tests/AGENTS.md）。
"""

from __future__ import annotations

import importlib.util
import sys
import types

import numpy as np
import pytest
from render_testkit import make_render_state

from simulator.render.camera import VirtualCamera
from simulator.world.layout import default_world

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("simulator_optix") is None,
    reason="OptixRenderer 测试需要 optix extra 的 wheel Python 门面（uv sync --extra optix；见 tests/AGENTS.md 登记）",
)

_FAKE_IMAGE = np.full((2048, 3072, 3), 120, dtype=np.uint8)


class FakeNativeRenderer:
    """伪造的 _native.NativeRenderer（记录调用；render 恒回固定图）。

    update_textures 记录收到的纹理项（生产门面的指纹过滤之后）；failure_textures
    命中的纹理 id 抛错（模拟 CUDA 上传失败，锁"失败不提交指纹、下帧重发"）。
    update_materials 记录收到的材质 payload（#959 SBT patch 链）。
    """

    last: "FakeNativeRenderer | None" = None

    def __init__(self, width: int, height: int, output_width: int, output_height: int, samples: int) -> None:
        self.dims = (width, height, output_width, output_height, samples)
        self.prepare_calls: list = []
        self.render_calls: list = []
        self.update_calls: list[list[tuple]] = []
        self.update_materials_calls: list[list[tuple]] = []
        self.close_calls = 0
        self.failure_textures: set[str] = set()
        FakeNativeRenderer.last = self

    def prepare(self, mesh_payload, material_payload) -> None:  # noqa: ANN001
        self.prepare_calls.append((mesh_payload, material_payload))

    def update_textures(self, textures) -> None:  # noqa: ANN001
        entries = list(textures)
        for entry in entries:
            if entry[0] in self.failure_textures:
                raise RuntimeError(f"纹理 {entry[0]} 上传失败（fake CUDA 故障）")
        self.update_calls.append(entries)

    def update_materials(self, materials) -> None:  # noqa: ANN001
        self.update_materials_calls.append(list(materials))

    def render_frame(self, **kwargs):
        self.render_calls.append(kwargs)
        return _FAKE_IMAGE, {"render": 1.0}

    def close(self) -> None:
        self.close_calls += 1


@pytest.fixture()
def fake_native(monkeypatch):
    module = types.ModuleType("simulator_optix._native")
    module.NativeRenderer = FakeNativeRenderer
    monkeypatch.setitem(sys.modules, "simulator_optix._native", module)
    FakeNativeRenderer.last = None
    return FakeNativeRenderer


def _snapshot(active_materials: dict | None = None, lighting: str = "default"):
    world = default_world(seed=42)
    overrides = {}
    if active_materials is not None:
        overrides["active_materials"] = active_materials
    if lighting != "default":
        overrides["active_lighting"] = lighting
    return make_render_state(**overrides).snapshot(world, VirtualCamera())


def _card_jpeg(rgb: tuple[int, int, int]) -> bytes:
    """纯色 PNG 卡图（上传→快照→纹理链的最小驱动数据）。"""
    import cv2
    import numpy as np

    image = np.full((8, 8, 3), rgb[::-1], dtype=np.uint8)  # BGR
    encoded = cv2.imencode(".png", image)[1].tobytes()
    return encoded


def _snapshot_with_card(world, rgb: tuple[int, int, int]):
    world.set_card_image(1, _card_jpeg(rgb))
    world.set_card_image(2, _card_jpeg(rgb))
    return make_render_state().snapshot(world, VirtualCamera())


class TestLifecycle:
    def test_constructs_native_with_profile_dimensions(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        renderer = OptixRenderer("performance")
        assert renderer.profile_name == "performance"
        # performance 档：1536×1024 内部分辨率 / 16spp，输出恒 3072×2048
        assert fake_native.last.dims == (1536, 1024, 3072, 2048, 16)

    def test_prepare_converts_snapshot_and_warms_up(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        snapshot = _snapshot()
        renderer = OptixRenderer("quality")
        renderer.prepare(snapshot)
        native = fake_native.last
        assert len(native.prepare_calls) == 1
        meshes, materials = native.prepare_calls[0]
        assert [mesh[0] for mesh in meshes] == ["cube", "quad", "prism"]  # StaticSceneDesc 经门面摊平
        assert len(native.render_calls) == 1  # 同一 snapshot 预热一帧（丢弃）

    def test_render_maps_frame_kwargs_from_snapshot(self, fake_native):
        # 接线锁豁免注释（tests/AGENTS.md 核心纪律 2「断言只走公开接口，禁 ._ 私有」）：
        # _RING_COUNT 是打印纹环条实例清单的环数常量单一源，此处仅取值派生
        # 「25 基础 + 6 槽 × 环数 × 4 条」的装配一致性期望（与 test_params.py 同一
        # 豁免模式），锁的是 params 常量与渲染实例清单恒一致，非参数值本身。
        from simulator.render.optix.params import _RING_COUNT
        from simulator.render.optix.renderer import OptixRenderer

        snapshot = _snapshot()
        renderer = OptixRenderer("quality")
        renderer.prepare(snapshot)
        image = renderer.render(snapshot)
        assert image is _FAKE_IMAGE  # native BGR 直传，无通道交换/拷贝
        kwargs = fake_native.last.render_calls[-1]
        assert kwargs["camera_eye"] == snapshot.camera.eye
        # params 实例清单（见 test_params）：25 基础 + 打印纹环条 6 槽 × 环数 × 4 条（#1347）
        assert len(kwargs["instances"]) == 25 + 6 * _RING_COUNT * 4
        assert kwargs["wrist_on"] is snapshot.wrist_light

    def test_render_before_prepare_raises(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        renderer = OptixRenderer("quality")
        with pytest.raises(RuntimeError, match="必须先 prepare"):
            renderer.render(_snapshot())

    def test_close_is_idempotent(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        renderer = OptixRenderer("quality")
        renderer.close()
        renderer.close()
        assert fake_native.last.close_calls == 2  # 幂等语义由 native 保证，adapter 只透传

    def test_render_jpeg_encodes_native_image(self, fake_native):
        import cv2

        from simulator.render.optix.renderer import OptixRenderer

        snapshot = _snapshot()
        renderer = OptixRenderer("quality")
        renderer.prepare(snapshot)
        jpeg = renderer.render_jpeg(snapshot)
        decoded = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        assert decoded.shape == (2048, 3072, 3)
        assert (decoded == 120).all()


class TestMaterialHotUpdate:
    """材质档案切换的生效路径（#959/#956/#1148）：现档案目录 table 三档纹理绑定
    互异（painted_steel=steel / white_paper=paper / reflective=无），面板可达的
    档案切换恒变纹理绑定 → materials_patchable 判不可 patch → 整棵 re-prepare
    （百毫秒级 GAS 重建）；SBT patch 快路径仅「同纹理族仅参数变化」可达，由
    注入孪生档案的用例锁定（生产目录暂无此组合，若赛事需切档零卡顿再评估档案
    纹理族设计）。"""

    def test_material_switch_with_texture_change_reprepares(self, fake_native):
        """painted_steel→white_paper 变纹理绑定（steel→paper）：不可 patch，整棵 re-prepare。"""
        from simulator.render.optix.renderer import OptixRenderer

        default = _snapshot()
        switched = _snapshot(active_materials={"table": "white_paper", "tray_board": "tray_default"})
        renderer = OptixRenderer("quality")
        renderer.prepare(default)
        renderer.render(default)
        assert len(fake_native.last.prepare_calls) == 1
        renderer.render(switched)  # 面板切换材质 → 纹理绑定变化 → 整棵重 prepare
        native = fake_native.last
        assert len(native.prepare_calls) == 2
        assert not native.update_materials_calls

    def test_material_reprepare_resends_all_textures(self, fake_native):
        """档案切换触发 re-prepare：纹理指纹表清空 → 卡纹理全量重发（资源随场景重建）。"""
        from simulator.render.optix.renderer import OptixRenderer

        world = default_world(seed=42)
        renderer = OptixRenderer("quality")
        renderer.prepare(_snapshot_with_card(world, (200, 30, 30)))
        renderer.render(_snapshot_with_card(world, (200, 30, 30)))
        switched = make_render_state(active_materials={"table": "white_paper", "tray_board": "tray_default"})
        renderer.render(switched.snapshot(world, VirtualCamera()))
        native = fake_native.last
        assert len(native.prepare_calls) == 2
        assert not native.update_materials_calls
        assert len(native.update_calls) == 2  # 材质纹理绑定变化走 re-prepare

    def test_param_twin_switch_patches_sbt_without_reprepare(self, fake_native):
        """同纹理族（steel）仅 PBR 参数变化的孪生档案切换：SBT 增量 patch——
        不重 prepare（GAS/IAS 不重建）、纹理绑定与首帧逐位一致、纹理链零重发
        （指纹表不清）、patch 状态提交后重复渲染零 patch/零 prepare。"""
        from dataclasses import replace

        from simulator.render.materials import MaterialCatalog, load_material_catalog
        from simulator.render.optix.renderer import OptixRenderer

        base = load_material_catalog()
        profiles = {name: base.profile(surface, name) for surface, names in base.available().items() for name in names}
        profiles["steel_param_twin"] = replace(
            profiles["painted_steel"],
            name="steel_param_twin",
            label="钢面参数孪生",
            roughness=0.7,
            clearcoat=0.3,
        )
        catalog = MaterialCatalog(profiles)

        world = default_world(seed=42)
        default = make_render_state(materials=catalog).snapshot(world, VirtualCamera())
        switched = make_render_state(
            materials=catalog,
            active_materials={"table": "steel_param_twin", "tray_board": "tray_default"},
        ).snapshot(world, VirtualCamera())
        renderer = OptixRenderer("quality")
        renderer.prepare(default)
        renderer.render(default)
        assert len(fake_native.last.prepare_calls) == 1
        renderer.render(switched)  # 同族仅参数变化 → SBT patch
        native = fake_native.last
        assert len(native.prepare_calls) == 1
        assert len(native.update_materials_calls) == 1
        table = native.update_materials_calls[0][0]  # 材质目录首位 = table
        assert table[0] == "table/steel_param_twin"  # 新档案进 SBT（patch 载荷为全量目录）
        assert table[5:9] == (0.2, 0.7, 0.3, 0.2)  # 孪生 PBR 四参（m/r/cc/cc_roughness）
        assert table[2:5] == native.prepare_calls[0][1][0][2:5]  # 纹理绑定与首帧逐位一致
        assert len(native.update_calls) == 1  # patch 不清指纹表：纹理零重发
        renderer.render(switched)  # patch 已提交（_prepared_* 状态更新）：重复渲染零调用
        assert len(native.prepare_calls) == 1
        assert len(native.update_materials_calls) == 1

    def test_lighting_change_does_not_reprepare(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        renderer = OptixRenderer("quality")
        renderer.prepare(_snapshot())
        renderer.render(_snapshot(lighting="dim"))  # 光照是逐帧参数
        assert len(fake_native.last.prepare_calls) == 1
        assert not fake_native.last.update_materials_calls
        kwargs = fake_native.last.render_calls[-1]
        assert kwargs["environment_bottom"][0] < 0.3  # dim 档环境更暗（帧参数生效）


class TestCardTextureSync:
    """卡纹理增量同步链（#955）：prepare 顺序、指纹短路、单槽增量、失败重发。"""

    def test_prepare_syncs_textures_before_warmup_render(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        world = default_world(seed=42)
        renderer = OptixRenderer("quality")
        renderer.prepare(_snapshot_with_card(world, (200, 30, 30)))
        native = fake_native.last
        # prepare → update_textures → render_frame（预热帧在纹理就位后；门面校验兜底）
        assert len(native.prepare_calls) == 1
        assert len(native.update_calls) == 1  # 首帧全量两槽
        assert sorted(entry[0] for entry in native.update_calls[0] if entry[0].startswith("card/")) == [
            "card/1",
            "card/2",
        ]
        assert len(native.render_calls) == 1

    def test_same_fingerprint_zero_update(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        world = default_world(seed=42)
        snapshot = _snapshot_with_card(world, (200, 30, 30))
        renderer = OptixRenderer("quality")
        renderer.prepare(snapshot)
        renderer.render(snapshot)
        renderer.render(snapshot)
        # 内容未变：prepare 全量 1 次，后续帧零 Python→native 像素传输
        assert len(fake_native.last.update_calls) == 1

    def test_changed_slot_only_syncs_that_slot(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        world = default_world(seed=42)
        renderer = OptixRenderer("quality")
        renderer.prepare(_snapshot_with_card(world, (200, 30, 30)))
        world.set_card_image(2, _card_jpeg((30, 30, 200)))  # 只换槽 2
        renderer.render(make_render_state().snapshot(world, VirtualCamera()))
        assert len(fake_native.last.update_calls) == 2
        assert [entry[0] for entry in fake_native.last.update_calls[-1]] == ["card/2"]

    def test_texture_change_does_not_reprepare(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        world = default_world(seed=42)
        renderer = OptixRenderer("quality")
        renderer.prepare(_snapshot_with_card(world, (200, 30, 30)))
        world.set_card_image(1, _card_jpeg((30, 200, 30)))
        renderer.render(make_render_state().snapshot(world, VirtualCamera()))
        # 卡内容指纹变化只走纹理增量链，prepare 次数保持不变（spec 硬约束）
        assert len(fake_native.last.prepare_calls) == 1
        assert len(fake_native.last.update_calls) == 2

    def test_failed_upload_resends_next_frame(self, fake_native):
        from simulator.render.optix.renderer import OptixRenderer

        world = default_world(seed=42)
        renderer = OptixRenderer("quality")
        renderer.prepare(_snapshot_with_card(world, (200, 30, 30)))
        native = fake_native.last
        native.failure_textures = {"card/2"}
        world.set_card_image(2, _card_jpeg((30, 30, 200)))
        with pytest.raises(RuntimeError, match="上传失败"):
            renderer.render(make_render_state().snapshot(world, VirtualCamera()))
        # 失败不提交指纹：故障恢复后下一帧槽 2 重发（而非零传输直通）
        native.failure_textures.clear()
        renderer.render(make_render_state().snapshot(world, VirtualCamera()))
        assert [entry[0] for entry in native.update_calls[-1]] == ["card/2"]

    def test_reprepare_clears_fingerprints_and_resends_all(self, fake_native):
        """显式 re-prepare（结构变化路径；#956 起档案切换恒走此路，仅同族参数档
        走 patch）：指纹表清空 → 全量重发（纹理资源已被释放）。"""
        from simulator.render.optix.renderer import OptixRenderer

        world = default_world(seed=42)
        renderer = OptixRenderer("quality")
        renderer.prepare(_snapshot_with_card(world, (200, 30, 30)))
        renderer.render(make_render_state().snapshot(world, VirtualCamera()))
        renderer.prepare(_snapshot_with_card(world, (200, 30, 30)))
        renderer.render(make_render_state().snapshot(world, VirtualCamera()))
        native = fake_native.last
        assert len(native.prepare_calls) == 2
        assert sorted(entry[0] for entry in native.update_calls[-1] if entry[0].startswith("card/")) == [
            "card/1",
            "card/2",
        ]
