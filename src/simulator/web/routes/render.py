"""仿真 Web 面板渲染路由（issue #868；#923/ADR 0025 改造）：环境光档/表面材质/
镜头畸变（8 端点）。

全部端点读写共享 `ctx.render_state`（RenderState 唯一运行态，CAPTURE 与面板预览
两个出图链路消费同一状态——「双 renderer 手工同步」已删，渲染器零状态）。光照
定义（预设表/腕部光/阴影/PT 参数）唯一真相源在 simulator.yaml `lighting` 节；
材质档案唯一数据源在 simulator_materials/（`MaterialCatalog` 完整校验，#923）。

HTTP 路径与请求字段保持不变（#923 验收口径）；语义变化一处：环境光档未知 id 从
「下次 JS 出图失败」前移为 POST 当场 422（Python 持有完整预设表后可校验）。
`save_camera_distortion`/`load_camera_distortion` 经 `web.app` 模块属性在调用时
解析（测试 monkeypatch 目标，见 tests/simulator/test_panel_distortion.py）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import simulator.web.app as _app
from simulator.config.mount import MATERIAL_SURFACES
from simulator.world.errors import SimulatorError

if TYPE_CHECKING:
    from simulator.web.app import PanelContext


class _LightingRequest(BaseModel):
    """环境光档切换请求（#795 双光源模型）：preset = lighting.presets 预设表键。

    非字符串/缺字段由 pydantic 422 拒绝；空串（含纯空白）在本端点显式 400 拒绝；
    未知预设 id 在本端点当场 422 拒绝（#923：预设表唯一真相源在 Python
    RenderState，不再「放行等 JS 出图报错」）。只切环境光层，腕部光不受影响。
    """

    preset: str


class _MaterialActivateRequest(BaseModel):
    """表面材质切换请求（#752 PR-3）：surface ∈ MATERIAL_SURFACES 白名单、
    material = simulator_materials/<名>.json 档案名。

    非字符串/缺字段由 pydantic 422 拒绝；未知 surface / 档案不存在或不属于该
    surface（含跨组）由本端点显式 422 拒绝（校验源 = MaterialCatalog）。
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


def register_render_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册渲染域 8 端点（环境光档/表面材质/镜头畸变）。

    环境光档语义：光照定义唯一真相源在 simulator.yaml `lighting` 节（经
    RenderState 持有）；POST 只改运行态环境层（set_lighting → RenderState，实际
    光照在下次出图时经快照载荷由 JS 应用）——**腕部光层正交不受影响**（开关唯一
    源 = DO_00 协议，真值 world.toolhead.light_on）。切换不写回 simulator.yaml。

    表面材质语义：档案唯一数据源在仓库根 simulator_materials/*.json（glTF
    metallic-roughness，MaterialCatalog 完整校验）；POST 只改运行态（set_material，
    实际材质在下次出图时经快照载荷的完整档案由 JS 应用——运行时不再 fetch）。
    切换不写回 simulator.yaml。

    镜头畸变语义：当前系数权威值 = RenderState（GLSL 后处理与 project_camera
    同一数学模型）；POST 只改运行态（下次出图经快照载荷全量直传生效）；「保存」
    经 save_camera_distortion 写回 simulator.yaml camera 节（ruamel round-trip
    保留注释/格式）。默认全零 = 无畸变（「好识别默认场景」红线）。
    """

    # ---------- 环境光档（#795 双光源模型；#923 状态收口） ----------

    @router.get("/api/render/lighting")
    async def get_lighting() -> dict:
        """当前环境光档预设（RenderState 运行态；GET 独立端点供 curl/测试读取）。"""
        return {"preset": ctx.render_state.view().lighting}

    @router.post("/api/render/lighting")
    async def set_lighting(body: _LightingRequest) -> dict:
        """切换环境光档：写共享 RenderState（CAPTURE 与面板预览两个出图链路同一
        状态，下次出图同步生效）。

        只动环境光层（腕部光开关由 DO_00 协议独占，本端点绝不触碰）。空串（含纯
        空白）→ 400；缺字段/非字符串由 pydantic 422。未知预设 id 当场 422（#923：
        预设表在 Python，RenderState.set_lighting 校验拒绝）。
        """
        preset = body.preset.strip()
        if not preset:
            raise HTTPException(status_code=400, detail="preset 不能为空串")
        try:
            ctx.render_state.set_lighting(preset)
        except SimulatorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"preset": preset}

    # ---------- 表面材质（#742 / #752 PR-3；#923 状态收口） ----------

    @router.get("/api/materials")
    async def get_materials() -> dict:
        """表面材质清单：每个 surface 的当前激活档案名 + 可用档案名列表 + 完整档案。

        available 来自 MaterialCatalog.available()（目录扫描 + 完整校验的唯一
        实现，#923——跨组档案不混入、排序稳定）；active 来自 RenderState 运行态；
        profiles 为 {surface: {档案名: 完整档案}}（#923 新增字段：JS 不再运行时
        fetch，前端下拉 label 与 applyMaterials 消费同一份数据）。
        """
        state = ctx.render_state.view()
        grouped = ctx.render_state.available_materials()
        catalog = ctx.render_state.catalog_payloads()
        active = state.materials
        return {
            "surfaces": {
                surface: {"active": active.get(surface), "available": grouped[surface]} for surface in MATERIAL_SURFACES
            },
            "profiles": catalog,
        }

    @router.post("/api/materials/activate")
    async def activate_material(body: _MaterialActivateRequest) -> dict:
        """切换表面材质：写共享 RenderState（下次出图经快照载荷的完整档案生效）。

        校验（不兜底，单一校验源 = MaterialCatalog.profile）：surface 不在白名单
        → 422；档案不存在或归属错配（含跨组档案）→ 422；缺字段/非字符串由
        pydantic 422。
        """
        if body.surface not in MATERIAL_SURFACES:
            raise HTTPException(
                status_code=422, detail=f"未知材质表面: {body.surface}（合法：{list(MATERIAL_SURFACES)}）"
            )
        try:
            ctx.render_state.set_material(body.surface, body.material)
        except SimulatorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"materials": dict(ctx.render_state.view().materials)}

    # ---------- 镜头畸变（#795：面板五参数调参 + 显式保存写回） ----------

    @router.get("/api/camera/distortion")
    async def get_distortion() -> dict:
        """当前镜头畸变五系数（RenderState 运行态；面板数值输入回显源）。"""
        return ctx.render_state.view().distortion_payload()

    @router.post("/api/camera/distortion")
    async def set_distortion(body: _DistortionRequest) -> dict:
        """实时调畸变（五系数全量）：写共享 RenderState，下次出图生效（GLSL 后处理）。
        只改运行态，不落盘——持久化走 /api/camera/distortion/save（同 #469「调参
        不自动落盘」定案）。缺字段/非数值由 pydantic 422。
        """
        ctx.render_state.set_distortion((body.k1, body.k2, body.p1, body.p2, body.k3))
        return ctx.render_state.view().distortion_payload()

    @router.post("/api/camera/distortion/save")
    async def save_distortion() -> dict:
        """保存畸变系数到 simulator.yaml：把当前运行态五系数写回 camera 节
        （ruamel round-trip 保留注释/格式/其他节）。只持久化、不改变运行态。
        """
        coeffs = ctx.render_state.view().distortion
        _app.save_camera_distortion(coeffs)
        return ctx.render_state.view().distortion_payload()

    @router.post("/api/camera/distortion/reload")
    async def reload_distortion() -> dict:
        """重置为文件值：从 simulator.yaml 重读畸变五系数重置运行态。文件缺失/
        键缺省 → 全零（NO_DISTORTION 内置默认，load_camera_distortion 口径）；
        文件损坏 → SimulatorError（全局 handler 转 409）。
        """
        ctx.render_state.set_distortion(_app.load_camera_distortion())
        return ctx.render_state.view().distortion_payload()
