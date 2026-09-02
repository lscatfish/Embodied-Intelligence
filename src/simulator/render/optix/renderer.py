# SPDX-License-Identifier: Apache-2.0
"""OptiX 出图渲染器（#925 / ADR 0025）：native wheel 的 SceneRenderer adapter。

`OptixRenderer` 把 PR-B sidecar wheel（`simulator_optix.NativeRenderer`）适配到
CAPTURE 渲染 seam：构造只解析命名档（四档白名单在 wheel profiles 与
simulator.yaml `render.optix.profile` 同源）；快照 → native 描述全部经
`render/optix/params.py` 纯值转换（唯一映射点，测试同源）。

生命周期（与 WebGLRenderer 同约）：

- `prepare(snapshot)`：静态场景（网格基元 + 材质目录）native prepare + 同一
  snapshot 预热一帧（丢弃，保住首次正式 CAPTURE 的 200ms 红线，ADR 0025 决策 3）；
- `render(snapshot)`：逐帧描述 native render，只返回 BGR uint8 ndarray
  （render_jpeg 沿用基类 OpenCV 编码——JPEG 不进 200ms native 红线）；
- `close()`：幂等关闭 native 实例（CUDA/OptiX 资源释放）。

材质切换的即时生效（#959）：`render` 每帧比对快照激活材质——档案变化时结构
兼容（仅参数/id 变化、纹理绑定不变）走 `update_materials` SBT 增量 patch，不
重建 GAS/IAS；结构不兼容（纹理绑定/任务卡数量/网格表变化）整棵重跑 prepare
（native prepare 可重复调用，重建唯一网格 GAS ~百毫秒量级）。兼容性判定唯一
实现 = wheel 门面 `materials_patchable`。注意：#956 表面纹理接入后，现档案目录
table 三档纹理绑定互异（painted_steel=steel / white_paper=paper / reflective=
无），面板可达的档案切换恒变纹理绑定、恒走 re-prepare——patch 快路径面向
「同纹理族仅参数变化」的档案组合，当前目录无此组合，行为由注入孪生档案的
adapter 测试锁定（#1148）。光照档切换是逐帧参数、无需重建。

任务卡纹理（#955）：`prepare`/`render` 都在材质档处理之后、render_frame 之前
经 `_sync_card_textures` 把 `snapshot.card_textures` 增量下发 native（指纹未变
零传输；变化槽只更新一个 CUDA texture + SBT patch，不重建 GAS/IAS、不触发
prepare）。卡内容变化不进 `_prepared_materials` 比对——纹理与材质档是两条
独立资源链，re-prepare 只由激活材质档案变化触发。换纹理后的首个 render()
计入性能闸（texture_upload 分段出现在该帧 timings，不做未计时旁路）。

镜头畸变（#926）：native 光线生成是针孔模型，快照非零畸变在 adapter 侧经
cv2.undistortPoints（OpenCV 惯例逆变换，与 camera.py `project_camera` 正向模型
同一约定）构造源采样图后 cv2.remap 后处理——出图内容位移方向与 WebGL GLSL
后处理（scene/distortion.js 反向迭代）一致，共享契约测试以 project_camera 为
公开 oracle 对拍锁定（tests/simulator/render/contract.py）。采样图按
（内参 + 畸变系数）缓存（畸变切换是低频面板操作）；零畸变直通零开销。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import cv2
import numpy as np

from simulator.render.renderer import SceneRenderer

if TYPE_CHECKING:
    from simulator.render.snapshot import CameraFrame, RenderSnapshot


def _distortion_source_maps(
    camera: CameraFrame, distortion: tuple[float, float, float, float, float]
) -> tuple[np.ndarray, np.ndarray]:
    """针孔渲染图 → 畸变出图的 (map_x, map_y) 源采样图（cv2.remap 消费）。

    出图像素 p（畸变域）的采样源 = undistort(p)（针孔域，OpenCV 惯例迭代求逆）；
    与 GLSL 后处理同方向：出图内容位移 = `project_camera` 正向模型的预测方向，
    非 GLSL/Python 各自实现第二份公式（模型约定单一源 = camera.py + OpenCV）。
    """
    intrinsics = np.array(
        [[camera.fx, 0.0, camera.cx], [0.0, camera.fy, camera.cy], [0.0, 0.0, 1.0]],
        dtype=np.float64,
    )
    columns, rows = np.meshgrid(np.arange(camera.width, dtype=np.float32), np.arange(camera.height, dtype=np.float32))
    points = np.stack([columns.ravel(), rows.ravel()], axis=1).reshape(-1, 1, 2)
    source = cv2.undistortPoints(points, intrinsics, np.asarray(distortion), P=intrinsics)
    map_x = source[:, :, 0].reshape(camera.height, camera.width)
    map_y = source[:, :, 1].reshape(camera.height, camera.width)
    return map_x.astype(np.float32), map_y.astype(np.float32)


class OptixRenderer(SceneRenderer):
    """OptiX 出图渲染器（构造即创建 CUDA/OptiX 上下文；约 200ms 冷启动）。"""

    def __init__(self, profile: str = "quality") -> None:
        # 懒导入：未装 optix extra 的环境 import 本模块不触发 wheel 依赖
        from simulator_optix import NativeRenderer

        self._profile_name = profile
        self._native = NativeRenderer(profile)
        self._prepared_materials: dict[str, object] | None = None
        self._prepared_desc: object | None = None
        self._distortion_maps: tuple[tuple[float, ...], np.ndarray, np.ndarray] | None = None

    @property
    def profile_name(self) -> str:
        """命名渲染档 id（performance/balanced/quality/full_resolution）。"""
        return self._profile_name

    def prepare(self, snapshot: RenderSnapshot) -> None:
        """静态场景 native prepare → 卡纹理同步 → 同一 snapshot 预热一帧（错误原样抛出）。"""
        from simulator.render.optix.params import frame_desc_from_snapshot, static_scene_desc_from_snapshot

        self._prepared_desc = static_scene_desc_from_snapshot(snapshot)
        self._native.prepare(self._prepared_desc)
        self._sync_card_textures(snapshot)  # 缺纹理时下方预热 render 由 native/门面报错
        self._native.render_frame(frame_desc_from_snapshot(snapshot))  # 预热帧丢弃
        self._prepared_materials = dict(snapshot.materials)

    def render(self, snapshot: RenderSnapshot) -> np.ndarray:
        """渲染快照一帧，返回 BGR uint8 图像（native 直出 BGR + 畸变后处理）。"""
        from simulator_optix import materials_patchable

        from simulator.render.optix.params import frame_desc_from_snapshot, static_scene_desc_from_snapshot

        if self._prepared_materials is None:
            raise RuntimeError("OptixRenderer 必须先 prepare（启动期经 select_capture_renderer/ CaptureService 预热）")
        if self._prepared_materials != dict(snapshot.materials):
            # 激活材质变化（#959）：结构兼容（仅参数/id 变化、纹理绑定不变）走
            # SBT 增量 patch，不重建 GAS/IAS；结构不兼容（纹理绑定/任务卡数量/
            # 网格表变化）整棵 prepare（当前档案目录的切换恒属后者，见模块 docstring）。
            # 卡内容指纹变化不在此分支——纹理走 _sync_card_textures 增量链。
            new_desc = static_scene_desc_from_snapshot(snapshot)
            if materials_patchable(self._prepared_desc, new_desc) is None:
                self._native.update_materials(new_desc)
                self._prepared_desc = new_desc
                self._prepared_materials = dict(snapshot.materials)
            else:
                self.prepare(snapshot)
        self._sync_card_textures(snapshot)
        image = self._native.render_frame(frame_desc_from_snapshot(snapshot)).image
        if any(snapshot.distortion):
            return self._apply_distortion(image, snapshot)
        return image

    def _sync_card_textures(self, snapshot: RenderSnapshot) -> None:
        """卡纹理增量同步（#955）：转换唯一走 params.texture_descs_from_snapshot，
        下发/指纹短路由 wheel 门面承担，本方法不解码、不哈希、不复制像素。"""
        from simulator.render.optix.params import texture_descs_from_snapshot

        self._native.update_textures(texture_descs_from_snapshot(snapshot))

    def _apply_distortion(self, image: np.ndarray, snapshot: RenderSnapshot) -> np.ndarray:
        """非零畸变后处理（remap 源采样图按 内参+系数 缓存，见模块 docstring）。"""
        camera = snapshot.camera
        key = (
            camera.width,
            camera.height,
            camera.fx,
            camera.fy,
            camera.cx,
            camera.cy,
            *snapshot.distortion,
        )
        if self._distortion_maps is None or self._distortion_maps[0] != key:
            self._distortion_maps = (key, *_distortion_source_maps(camera, snapshot.distortion))
        _, map_x, map_y = self._distortion_maps
        return cv2.remap(image, map_x, map_y, interpolation=cv2.INTER_LINEAR)

    def close(self) -> None:
        """幂等关闭 native 实例（CUDA/OptiX 资源；close 后再用由 native 报错）。"""
        self._native.close()
