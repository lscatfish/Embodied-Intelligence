# SPDX-License-Identifier: Apache-2.0
"""CAPTURE 出图服务（#923 / ADR 0025：vision/panel 的外部 deep module）。

`CaptureService` 把「构造渲染快照 → 调 renderer 出图」编排为一个深模块：依赖
全部构造注入（世界、渲染状态、相机、renderer adapter），不做后端选择（启动期
选择归 runner/组合根，运行期 OptiX 档位热切经 `replace_renderer` 由
render/optix/profile_service.py 驱动）。调用方（vision_server 的 CAPTURE、面板
frame.jpeg）只碰 `render()/render_jpeg()`，不接触快照构造细节——每次出图原子
生成新的不可变 RenderSnapshot（请求开始时刻的世界），渲染期间世界继续运行
（ADR 0025 决策 4）。

生命周期：`prepare()` 构造首份快照并调 `renderer.prepare(snapshot)`（浏览器拉起/
着色器预热等，在 simulator 对外就绪前完成）；`close()` 幂等委托 renderer。
`replace_renderer(candidate)`（#961）在帧边界原子换 adapter：候选先在锁外用当前
世界状态完成 prepare（旧 renderer 全程继续服务），成功才交换并当场关闭旧实例
——失败只关闭候选，旧 renderer 与对外行为不变。

帧锁（#961）：`_renderer_lock` 序列化同一 service 的 adapter 调用（native/browser
本就不是并发帧 API；快照构造在锁外，持锁段只覆盖 adapter 调用）。
"""

from __future__ import annotations

import logging
import threading

import numpy as np

from simulator.render.camera import VirtualCamera
from simulator.render.renderer import SceneRenderer
from simulator.render.state import RenderState
from simulator.world.errors import SimulatorError
from simulator.world.world import SimWorld

_log = logging.getLogger("simulator")


class CaptureService:
    """CAPTURE 出图服务（世界 + 渲染状态 + 相机 + adapter 的编排层）。"""

    def __init__(self, world: SimWorld, state: RenderState, camera: VirtualCamera, renderer: SceneRenderer) -> None:
        self._world = world
        self._state = state
        self._camera = camera
        self._renderer = renderer
        self._renderer_lock = threading.RLock()
        self._closed = False

    def _snapshot(self):
        """当前世界的渲染快照（锁外构造：世界锁与帧锁互不纠缠）。"""
        return self._state.snapshot(self._world, self._camera)

    def prepare(self) -> None:
        """渲染后端初始化与预热（构造首份快照喂 renderer.prepare，错误原样抛出）。

        simulator 对外就绪的硬条件（ADR 0025 决策 3）：正式 CAPTURE 不承担冷启动
        成本——浏览器/着色器/加速结构在此就绪。
        """
        snapshot = self._snapshot()
        with self._renderer_lock:
            self._require_open()
            self._renderer.prepare(snapshot)

    def render(self) -> np.ndarray:
        """渲染当前世界一帧（每次构造新快照），返回 BGR uint8 图像。"""
        snapshot = self._snapshot()
        with self._renderer_lock:
            self._require_open()
            return self._renderer.render(snapshot)

    def render_jpeg(self) -> bytes:
        """渲染当前世界一帧并编码 JPEG（每次构造新快照）。"""
        snapshot = self._snapshot()
        with self._renderer_lock:
            self._require_open()
            return self._renderer.render_jpeg(snapshot)

    def replace_renderer(self, candidate: SceneRenderer) -> None:
        """帧边界原子替换 adapter（#961 OptiX 档位热切的唯一换入通道）。

        顺序契约（ADR 0025 决策 8）：
        1. 锁外用当前 state/world/camera 新快照 prepare 候选——旧 renderer 全程
           继续服务，在途帧不见半初始化状态；
        2. prepare 失败：close 候选、原错抛出，旧 renderer 与身份不变（不降级）；
        3. 取帧锁；service 已关闭则 close 候选并抛错（close 后不得复活）；
        4. 交换 `_renderer` 后释放锁，锁外 close 旧实例（此刻无任何帧持有它）。
        """
        try:
            candidate.prepare(self._snapshot())
        except Exception:
            candidate.close()
            raise
        with self._renderer_lock:
            if self._closed:
                candidate.close()
                raise SimulatorError("CAPTURE 服务已关闭，拒绝替换 renderer（不得复活）")
            old = self._renderer
            self._renderer = candidate
        # 交换已成事实：旧实例清理失败只警告不回滚（回滚无从做起——candidate 已在
        # 服务；抛错会让调用方误以为切换失败而 active 与真 renderer 错位）
        try:
            old.close()
        except Exception:
            _log.warning("已换出的旧 renderer 关闭失败（资源可能延迟释放）", exc_info=True)

    def close(self) -> None:
        """关闭底层 adapter（幂等；持锁覆盖 close 调用，与在途帧互斥）。"""
        with self._renderer_lock:
            if self._closed:
                return
            self._closed = True
            self._renderer.close()

    def _require_open(self) -> None:
        if self._closed:
            raise SimulatorError("CAPTURE 服务已关闭")
