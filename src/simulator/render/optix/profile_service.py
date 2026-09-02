# SPDX-License-Identifier: Apache-2.0
"""OptiX 渲染档运行时切换服务（#961 / ADR 0025 决策 8：档位热切的服务对象）。

`OptixProfileService` 是面板「OptiX 渲染档」控制区的唯一业务入口——路由只调它，
不堆 factory/锁/配置逻辑。语义契约（#961 拍板）：

- 只在已选 OptiX backend 内切档：backend 非 optix（或 CAPTURE 尚未装配完成）
  `available=False`，apply/save/reload 抛 `SimulatorError`（路由转 409）。
  profile 热切不等于 backend 热切——运行期 backend 固定（ADR 0025）。
- 切换走「候选先就绪再换入」：factory 构造候选 → `CaptureService.replace_renderer`
  （锁外 prepare + 帧边界原子换入，失败保留旧档不降级）→ 成功才更新 active。
- 同时只允许一个切档任务：`threading.Lock` 非阻塞取得，失败即「切换中」；
  并发 apply/save/reload 一律拒绝（不并行创建多个 CUDA context）。
- 面板「应用」只改运行态（apply）；「保存」才写 `simulator.yaml`
  `render.optix.profile`（save，经注入的 save_render_optix_profile）；「重置」
  读文件值并走与 apply 完全相同的切换路径（reload）。
- `saved` 每次 view/save/reload 都从 `load_render_config()` 重读——显示值与
  YAML 真值不漂移。

依赖注入（I/O 边界全部可替换，测试注入替身）：capture_provider/selection_provider
为回调而非直接引用——runner 的组合根时序是「panel app 构造在前、CAPTURE 选择
完成在后」（ADR 0025 决策 3：WebGL probe 依赖面板页可达），回调返回 None =
启动未完成/无选择（视为不可用）。optix_factory 缺省懒导入真实 OptixRenderer
（本模块不 import native——未装 optix extra 的环境可安全 import，供 app.py
组合根构造 unavailable 服务）。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

from simulator.config.mount import (
    OPTIX_PROFILES,
    RenderConfig,
    load_render_config,
    save_render_optix_profile,
)
from simulator.render.capture import CaptureService
from simulator.render.renderer import SceneRenderer
from simulator.render.selection import RendererSelection
from simulator.world.errors import SimulatorError


@dataclass(frozen=True, slots=True)
class OptixProfileView:
    """面板「OptiX 渲染档」视图载荷（GET/POST 统一返回）。"""

    available: bool
    active: str | None
    saved: str
    profiles: tuple[str, ...]
    switching: bool


def _default_optix_factory(profile: str) -> SceneRenderer:
    """默认 OptiX 工厂（懒导入：本模块不连带依赖 optix extra wheel）。"""
    from simulator.render.optix.renderer import OptixRenderer

    return OptixRenderer(profile)


class OptixProfileService:
    """OptiX 档位运行时切换服务（view/apply/save/reload 四入口）。"""

    def __init__(
        self,
        capture_provider: Callable[[], CaptureService | None],
        selection_provider: Callable[[], RendererSelection | None],
        *,
        optix_factory: Callable[[str], SceneRenderer] = _default_optix_factory,
        load_config: Callable[[], RenderConfig] = load_render_config,
        save_profile: Callable[[str], None] = save_render_optix_profile,
    ) -> None:
        self._capture_provider = capture_provider
        self._selection_provider = selection_provider
        self._optix_factory = optix_factory
        self._load_config = load_config
        self._save_profile = save_profile
        self._switch_lock = threading.Lock()
        # 运行态 active 档：None = 尚未切过（真源 = selection.profile 启动档）；
        # apply/reload 成功后更新。service 内唯一可变状态。
        self._active: str | None = None

    # ---------- 视图 ----------

    def view(self) -> OptixProfileView:
        """当前档位状态（saved 每次从配置重读，不与 YAML 漂移）。"""
        saved = self._load_config().optix_profile
        selection = self._selection_provider()
        if selection is None or selection.backend != "optix":
            return OptixProfileView(available=False, active=None, saved=saved, profiles=OPTIX_PROFILES, switching=False)
        active = self._active if self._active is not None else selection.profile
        return OptixProfileView(
            available=True,
            active=active,
            saved=saved,
            profiles=OPTIX_PROFILES,
            switching=self._switch_lock.locked(),
        )

    # ---------- 操作（apply/save/reload 共用切换锁，并发拒绝） ----------

    def apply(self, profile: str) -> OptixProfileView:
        """切到指定档（面板「应用」）：只改运行态，不落盘。"""
        self._validate_profile(profile)
        selection = self._require_optix_selection()
        with self._switch_guard():
            if profile != self._current_profile(selection):
                self._switch(selection, profile)
        return self.view()

    def save(self) -> OptixProfileView:
        """把当前运行态 active 档写回 simulator.yaml（面板「保存」）。"""
        selection = self._require_optix_selection()
        with self._switch_guard():
            active = self._current_profile(selection)
            self._save_profile(active)
        return self.view()

    def reload(self) -> OptixProfileView:
        """重置为文件值（面板「重置」）：读文件 profile 后走同一切换路径。

        切换失败 active 保持不变（不能只改回显）；文件损坏经 load_config 抛错。
        """
        selection = self._require_optix_selection()
        with self._switch_guard():
            profile = self._load_config().optix_profile
            if profile != self._current_profile(selection):
                self._switch(selection, profile)
        return self.view()

    # ---------- 内部 ----------

    @contextmanager
    def _switch_guard(self):
        """非阻塞取切换锁上下文：拿不到 = 已有切档任务在途，拒绝并发；退出必释放。"""
        if not self._switch_lock.acquire(blocking=False):
            raise SimulatorError("OptiX 档位切换进行中，请稍后重试（不并行创建多个渲染上下文）")
        try:
            yield
        finally:
            self._switch_lock.release()

    def _require_optix_selection(self) -> RendererSelection:
        """操作前置：当前 CAPTURE 必须是 OptiX（backend 运行期固定，无切换通道）。"""
        selection = self._selection_provider()
        if selection is None or selection.backend != "optix":
            raise SimulatorError(
                "当前 CAPTURE 渲染后端非 OptiX，档位切换不可用（backend 运行期固定，改 simulator.yaml 重启生效）"
            )
        return selection

    def _current_profile(self, selection: RendererSelection) -> str:
        if self._active is not None:
            return self._active
        # 不变量：backend=optix 的选择结果必带档名（selection 构造方约定）
        assert selection.profile is not None
        return selection.profile

    def _validate_profile(self, profile: str) -> None:
        if profile not in OPTIX_PROFILES:
            raise SimulatorError(f"未知 OptiX 渲染档 {profile!r}（合法档位：{list(OPTIX_PROFILES)}）")

    def _switch(self, selection: RendererSelection, profile: str) -> None:
        """唯一切换路径：候选构造 → replace_renderer（失败原样抛，active 不动）。"""
        capture = self._capture_provider()
        if capture is None:
            raise SimulatorError("CAPTURE 出图服务未就绪")
        candidate = self._optix_factory(profile)
        # prepare 失败：replace_renderer 已 close 候选并抛出，active 保持旧档
        capture.replace_renderer(candidate)
        self._active = profile
