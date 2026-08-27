# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板渲染路由（issue #868）：环境光档/表面材质/镜头畸变（8 端点）。

自 `web/app.py` 单工厂纯搬迁（#868）：`_surface_materials`/`_distortion_dict` 由嵌套
闭包 → 模块级函数，`renderer`/`capture_renderer` 闭包变量 → `ctx.` 前缀机械改写。
`save_camera_distortion`/`load_camera_distortion`/`MATERIALS_DIR` 经 `web.app` 模块
属性在调用时解析（测试 monkeypatch 目标，见 tests/simulator/test_panel_distortion.py）。
handler 内部逻辑一字不改（HTTP 面零变化）。
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import simulator.web.app as _app
from simulator.config.mount import MATERIAL_SURFACES
from simulator.render.renderer import SceneRenderer
from simulator.world.errors import SimulatorError

if TYPE_CHECKING:
    from simulator.web.app import PanelContext


class _LightingRequest(BaseModel):
    """环境光档切换请求（#795 双光源模型）：preset = lights.js LIGHTING_PRESETS 键。

    非字符串/缺字段由 pydantic 422 拒绝；空串（含纯空白）在本端点显式 400 拒绝。
    非空字符串一律放行——预设表唯一数据源在 JS 侧 lights.js，未知 id 在下次出图
    时由 JS 抛 SimulatorError（Python 不复制清单）。只切环境光层，腕部光不受影响。
    """

    preset: str


class _MaterialActivateRequest(BaseModel):
    """表面材质切换请求（#752 PR-3）：surface ∈ MATERIAL_SURFACES 白名单、
    material = simulator_materials/<名>.json 档案名。

    非字符串/缺字段由 pydantic 422 拒绝；未知 surface / 档案不在目录内由本端点
    显式 422 拒绝（surface 白名单服务端单一来源 mount.py；档案目录即唯一数据源）。
    """

    surface: str
    material: str


class _DistortionRequest(BaseModel):
    """镜头畸变调参请求（#795）：OpenCV 惯例五系数，全量必填。

    k1/k2/k3 径向 + p1/p2 切向（次序与 simulator.yaml camera 节 / project_camera
    一致）。缺字段/非数值由 pydantic 422 拒绝；系数本身无合法区间（任何实数都有
    数学意义，极端值只是画面难看），不做范围校验。
    """

    k1: float
    k2: float
    p1: float
    p2: float
    k3: float


def _surface_materials() -> dict[str, list[str]]:
    """按档案 surface 字段归组的可用档案名（{surface: [档案名，排序稳定]}）。

    目录即唯一数据源——不硬编码清单（新增档 = 放一个 JSON 并写对 surface 字段，
    API 自动归组）。读取失败 / 档案缺 surface 字段或值不在白名单 → SimulatorError
    （坏档案必须暴露，不静默跳过）。档案参数本身的完整校验在 JS 侧
    scene/materials.js（Python 只读归组字段，不复制参数——lighting 分工同款）。
    """
    grouped: dict[str, list[str]] = {surface: [] for surface in MATERIAL_SURFACES}
    for path in sorted(_app.MATERIALS_DIR.glob("*.json")):
        try:
            profile = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SimulatorError(f"材质档案读取失败: {path}（{exc}）") from exc
        surface = profile.get("surface") if isinstance(profile, dict) else None
        if surface not in MATERIAL_SURFACES:
            raise SimulatorError(f"材质档案 {path} 的 surface 字段非法: {surface!r}（合法：{list(MATERIAL_SURFACES)}）")
        grouped[surface].append(path.stem)
    return grouped


def _distortion_dict(renderer: SceneRenderer) -> dict:
    """当前运行态畸变五系数 → REST 载荷（键名与 yaml/GLSL 一致）。"""
    coeffs = renderer.distortion
    if coeffs is None:
        return {"k1": None, "k2": None, "p1": None, "p2": None, "k3": None}
    k1, k2, p1, p2, k3 = coeffs
    return {"k1": k1, "k2": k2, "p1": p1, "p2": p2, "k3": k3}


def register_render_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册渲染域 8 端点（环境光档/表面材质/镜头畸变）。

    环境光档语义：环境档预设表唯一数据源在 JS 侧 lights.js（LIGHTING_PRESETS：
    default 标准顶光 / dim 压暗 / ambient_only 残余环境光），Python 只存预设 id、
    不复制清单；POST 只改渲染器运行态的环境光层（set_lighting，实际光照在下次出
    图时经 CapturePayload.lighting 由 JS 应用）——**腕部光层正交不受影响**（腕部
    光唯一源 = DO_00 协议，见 runner.on_light_change）。切换对两个渲染器（CAPTURE
    全分辨率 + 面板预览）同步——面板页（用户浏览器场景）由前端轮询视图载荷
    lighting 字段后 applyLighting 即时同步；CAPTURE 出图页在下次 render 时生效。
    **不写回 simulator.yaml**（`lighting` 节只作启动初值，见 config/mount.py
    docstring）。

    表面材质语义：材质档案唯一数据源在仓库根 simulator_materials/*.json（glTF
    metallic-roughness，挂为 /materials/ 静态路由由 JS 消费），Python 只存
    {surface: 档案名} 映射；POST 只改渲染器运行态（set_materials，实际材质在
    下次出图时经 CapturePayload.materials 由 JS 应用）。切换对两个渲染器（CAPTURE
    全分辨率 + 面板预览）同步；面板页由前端轮询视图载荷 materials 字段后
    applyMaterials 即时同步。**不写回 simulator.yaml**（`materials` 节只作启动
    初值，见 config/mount.py）。surface 白名单服务端单一来源 mount.MATERIAL_SURFACES。

    镜头畸变语义：当前系数权威值 = 渲染器 camera.distortion（GLSL 后处理与
    project_camera 同一数学模型）；POST 只改运行态（对 CAPTURE 与面板预览两个
    渲染器同步 set_distortion，下次出图经 CapturePayload.distortion 全量直传生效）；
    「保存」经 save_camera_distortion 写回 simulator.yaml camera 节（ruamel
    round-trip 保留注释/格式）。默认全零 = 无畸变（「好识别默认场景」红线）。真机
    畸变口径见 docs/design/12-simulator-realistic-rendering.md §7。
    """

    # ---------- 环境光档（#795 双光源模型；原 #747 / #752 PR-2 整档光影模式拆分） ----------

    @router.get("/api/render/lighting")
    async def get_lighting() -> dict:
        """当前环境光档预设（面板渲染器实例属性；GET 独立端点供 curl/测试读取）。

        前端面板场景的即时同步经视图载荷 `lighting` 字段（_view 附加）轮询获得，
        本端点是同一值的独立读取通道。无光影能力的渲染器（如 FakeJpegRenderer）
        返回 {"preset": null}。
        """
        return {"preset": ctx.renderer.lighting}

    @router.post("/api/render/lighting")
    async def set_lighting(body: _LightingRequest) -> dict:
        """切换环境光档：对 CAPTURE 与面板预览两个渲染器同步 set_lighting。

        只动环境光层（腕部光开关由 DO_00 协议独占，本端点绝不触碰）。空串（含纯
        空白）→ 400；缺字段/非字符串由 pydantic 422。非空字符串一律放行——预设表
        唯一数据源在 JS 侧 lights.js，**未知预设 id 不在本层校验**，在下次出图时
        由 JS 抛 SimulatorError（Python 不复制清单、不做静默回落）。
        """
        preset = body.preset.strip()
        if not preset:
            raise HTTPException(status_code=400, detail="preset 不能为空串")
        ctx.renderer.set_lighting(preset)
        if ctx.capture_renderer is not None:
            ctx.capture_renderer.set_lighting(preset)
        return {"preset": preset}

    # ---------- 表面材质（#742 / #752 PR-3） ----------

    @router.get("/api/materials")
    async def get_materials() -> dict:
        """表面材质清单：每个 surface 的当前激活档案名 + 可用档案名列表。

        available 按档案 surface 字段归组（目录即唯一数据源——桌面只见桌面档、
        托盘只见托盘档，跨组档案不混入）；active 来自渲染器实例属性（无材质能力
        的替身渲染器为 null）。
        """
        grouped = _surface_materials()
        active = ctx.renderer.materials or {}
        return {
            "surfaces": {
                surface: {"active": active.get(surface), "available": grouped[surface]} for surface in MATERIAL_SURFACES
            }
        }

    @router.post("/api/materials/activate")
    async def activate_material(body: _MaterialActivateRequest) -> dict:
        """切换表面材质：对 CAPTURE 与面板预览两个渲染器同步 set_materials。

        校验（不兜底）：surface 不在白名单 → 422；material 不是该 surface 归组的
        档案名（含跨组档案，如托盘档激活到桌面）→ 422；缺字段/非字符串由 pydantic
        422。档案参数本身的合法性由 JS 侧 scene/materials.js 应用时校验（坏档案在
        下次出图时抛错）。
        """
        if body.surface not in MATERIAL_SURFACES:
            raise HTTPException(
                status_code=422, detail=f"未知材质表面: {body.surface}（合法：{list(MATERIAL_SURFACES)}）"
            )
        available = _surface_materials()[body.surface]
        if body.material not in available:
            raise HTTPException(
                status_code=422,
                detail=f"材质档案不存在或不属于表面 {body.surface}: {body.material}（可扫描 simulator_materials/ 目录）",
            )
        updated = dict(ctx.renderer.materials or {})
        updated[body.surface] = body.material
        ctx.renderer.set_materials(updated)
        if ctx.capture_renderer is not None:
            ctx.capture_renderer.set_materials(dict(updated))
        return {"materials": updated}

    # ---------- 镜头畸变（#795：面板五参数调参 + 显式保存写回） ----------

    @router.get("/api/camera/distortion")
    async def get_distortion() -> dict:
        """当前镜头畸变五系数（渲染器实例属性；面板数值输入回显源）。

        无畸变能力的渲染器（如 FakeJpegRenderer）各键返回 null。
        """
        return _distortion_dict(ctx.renderer)

    @router.post("/api/camera/distortion")
    async def set_distortion(body: _DistortionRequest) -> dict:
        """实时调畸变（五系数全量）：对 CAPTURE 与面板预览两个渲染器同步
        set_distortion，下次出图生效（GLSL 后处理）。只改运行态，不落盘——
        持久化走 /api/camera/distortion/save（同 #469「调参不自动落盘」定案）。
        缺字段/非数值由 pydantic 422。
        """
        coeffs = (body.k1, body.k2, body.p1, body.p2, body.k3)
        ctx.renderer.set_distortion(coeffs)
        if ctx.capture_renderer is not None:
            ctx.capture_renderer.set_distortion(coeffs)
        return _distortion_dict(ctx.renderer)

    @router.post("/api/camera/distortion/save")
    async def save_distortion() -> dict:
        """保存畸变系数到 simulator.yaml：把当前运行态五系数写回 camera 节
        （ruamel round-trip 保留注释/格式/其他节）。只持久化、不改变运行态。
        无畸变能力的渲染器（distortion 为 None）→ 409（无值可保存，不静默写零）。
        """
        coeffs = ctx.renderer.distortion
        if coeffs is None:
            raise HTTPException(status_code=409, detail="当前渲染器无畸变能力，无系数可保存")
        _app.save_camera_distortion(coeffs)
        return _distortion_dict(ctx.renderer)

    @router.post("/api/camera/distortion/reload")
    async def reload_distortion() -> dict:
        """重置为文件值：从 simulator.yaml 重读畸变五系数重置运行态（对 CAPTURE 与
        面板预览两个渲染器同步）。文件缺失/键缺省 → 全零（NO_DISTORTION 内置默认，
        load_camera_distortion 口径）；文件损坏 → SimulatorError（全局 handler 转 409）。
        """
        coeffs = _app.load_camera_distortion()
        ctx.renderer.set_distortion(coeffs)
        if ctx.capture_renderer is not None:
            ctx.capture_renderer.set_distortion(coeffs)
        return _distortion_dict(ctx.renderer)
