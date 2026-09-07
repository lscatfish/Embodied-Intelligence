# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板渲染路由（issue #868；#923/#961/ADR 0025 改造）：环境光档/
表面材质/镜头畸变/OptiX 档位/托盘框线线宽/相机视场角/通光量/方块高度（28 端点）。

光照/材质/畸变端点读写共享 `ctx.render_state`（RenderState 唯一运行态，CAPTURE 与
面板预览两个出图链路消费同一状态——「双 renderer 手工同步」已删，渲染器零状态）。
OptiX 档位端点（#961）读写 `ctx.optix_profiles`（OptixProfileService）——档位切换
是 CAPTURE adapter 实例级操作（候选 prepare → 帧边界换入），不走 RenderState；
阻塞段（native 构造/prepare/close）一律 `asyncio.to_thread` 下放线程池，不在事件
循环执行。HTTP 语义：未知档 422（白名单在路由分流）；非 OptiX 后端/切换中/服务
未就绪 = SimulatorError → 409（全局 handler 之外的显式 409，与端点语义一致）。

畸变/线宽/视场角的 save/reload 写读目标自 #1412 起为激活渲染档案（经
`ctx.profile_store`，测试经 create_panel_app 注入 tmp 根目录的 ProfileStore）；
save 端点的读-改-写落位经 `ProfileStore.merge_into_active`（全仓唯一实现；旧 yaml
写回链 save_camera_distortion/load_camera_distortion 已删）。相机视场角（#1413：
物理变焦语义，下次出图经快照 CameraFrame.fx/fy 重算直传——WebGL/OptiX 双端零
改动）与畸变/线宽同链路；焦距不进 simulator.yaml（#1409 裁决）。
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from simulator.config.mount import CAMERA_LENS_KEYS, MATERIAL_SURFACES, OPTIX_PROFILES
from simulator.world.entities import BlockColor, BlockState, validate_block_height
from simulator.world.errors import SimulatorError
from simulator.world.layout import resolved_block_heights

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

    k1/k2/k3 径向 + p1/p2 切向（次序与设备档案 camera.distortion 节 /
    project_camera 一致）。缺字段/非数值由 pydantic 422 拒绝；系数本身无合法区间（任何实数都有
    数学意义，极端值只是画面难看），不做范围校验。
    """

    k1: float
    k2: float
    p1: float
    p2: float
    k3: float


class _OptixProfileRequest(BaseModel):
    """OptiX 档位应用请求（#961）：profile = 四档白名单命名档。

    非字符串/缺字段由 pydantic 422 拒绝；未知档名在本端点显式 422（白名单与
    config.mount OPTIX_PROFILES 同源；service 层再校验一遍作直接调用防线）。
    """

    profile: str


class _TrayLineWidthRequest(BaseModel):
    """托盘框线线宽调参请求（#1350）：ring_line_width 米，键名与档案 tray_print
    节一致。缺字段/非数值由 pydantic 422；范围校验（0.1~0.6mm）单一
    来源 = config.mount.validate_tray_line_width（RenderState.set_tray_line_width
    内部同源调用，越界 SimulatorError → 本端点 422）。"""

    ring_line_width: float


class _CameraFovRequest(BaseModel):
    """相机视场角调参请求（#1413：物理变焦语义）：horizontal_fov_deg 度，键名与
    档案 camera 节一致。缺字段/非数值由 pydantic 422；范围校验（40~80°）单一
    来源 = config.mount.validate_camera_fov（RenderState.set_camera_fov 内部同源
    调用，越界 SimulatorError → 本端点 422）。"""

    horizontal_fov_deg: float


class _ExposureRequest(BaseModel):
    """通光量调参请求（#1414：线性域曝光增益）：exposure 倍数，键名与档案 camera
    节一致。缺字段/非数值由 pydantic 422；范围校验（0.25~4.0）单一来源 =
    config.mount.validate_exposure（RenderState.set_exposure 内部同源调用，越界
    SimulatorError → 本端点 422）。bool 经 pydantic v2 强转为 1.0（与 fov 端点
    同行为，端点层接受）——bool 的显式拒绝由 validate_exposure 在
    mount/RenderState/profile 层把关（档案/YAML/内部路径不受 pydantic 强转影响）。
    """

    exposure: float


class _GrainRequest(BaseModel):
    """出图颗粒调参请求（#1419：线性域均匀亮度噪声 ±）：grain 幅度，键名与
    档案 camera 节一致。缺字段/非数值由 pydantic 422；范围校验（0.0~0.05）
    单一来源 = config.mount.validate_grain（RenderState.set_grain 内部同源调用，
    越界 SimulatorError → 本端点 422）。bool 经 pydantic v2 强转（与 exposure
    端点同行为，端点层接受）——bool 的显式拒绝由 validate_grain 在
    mount/RenderState/profile 层把关。
    """

    grain: float


class _BlockHeightRequest(BaseModel):
    """方块高度调节请求（#1422）：color = 九色键名、height = 米（协议/档案单位与
    blocks 节 {color: {height}} 同构）。缺字段/非数值由 pydantic 422；范围校验
    （10~60mm 量程）单一来源 = world/entities.validate_block_height（零重复规则）；
    bool 经 pydantic v2 强转为 1.0——bool 的显式拒绝由 validate_block_height 在
    世界写入/profile/内部路径把关。
    """

    color: str
    height: float


def _block_heights_payload(world) -> dict:
    """当前世界逐块高度载荷（米；颜色行序 = 世界块序——六色 + 青/粉/棕，前端按
    此顺序建行，单一构造：GET 回显与 POST/save/reload 返回共用）。"""
    return {"heights": {block.color.value: block.height for block in world.blocks}}


def register_render_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册渲染域 32 端点（环境光档/表面材质/镜头畸变/OptiX 档位/托盘框线线宽/
    相机视场角/通光量/出图颗粒/方块高度）。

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
    经 `ctx.profile_store.merge_into_active` 把五系数合并写入激活渲染档案（issue
    #1412：写回目标自 simulator.yaml 迁移至档案，focal/exposure/其余节保留）。
    默认全零 = 无畸变（「好识别默认场景」红线）。

    托盘框线线宽语义（#1350）：当前值权威 = RenderState（WebGL decal 栅格化与
    OptiX 环条几何两端同消费快照字段）；POST 只改运行态；「保存」经
    `ctx.profile_store.merge_into_active` 写入激活档案 tray_print 节（#1412 与
    畸变同口径迁移）。默认 0.2mm，可调范围 0.1~0.6mm（校验单一来源
    config.mount.validate_tray_line_width）。

    相机视场角语义（#1413）：当前值权威 = RenderState（物理变焦语义——POST 只改
    运行态，下一帧快照的 CameraFrame.fx/fy 按 fov 重算直传，WebGL CapturePayload
    与 OptiX CameraDesc 双端零改动消费）；「保存」经 `ctx.profile_store.
    merge_into_active` 写入激活档案 camera 节（与畸变/线宽同链路）；默认 60°，
    可调范围 40~80°（校验单一来源 config.mount.validate_camera_fov）。焦距不进
    simulator.yaml（#1409 裁决）；agent 侧 camera_focal_px 为真机解算口径，与
    仿真视场角的关系见 #1408。

    通光量语义（#1414）：当前值权威 = RenderState（线性域曝光增益——POST 只改
    运行态，下一帧快照的 exposure 字段直传 WebGL tone map uniform 与 OptiX 后处理
    内核，两链都在 Neutral 曲线前乘、同一 uniform 语义）；「保存」经
    `ctx.profile_store.merge_into_active` 写入激活档案 camera 节（与畸变/线宽/
    视场角同链路）；默认 1.0（= 与未接曝光链路逐位一致），可调范围 0.25~4.0
    （校验单一来源 config.mount.validate_exposure）。不做自动曝光模拟（design/12
    §5 修订口径）。

    出图颗粒语义（#1419）：当前值权威 = RenderState（线性域均匀亮度噪声 ±——POST
    只改运行态，下一帧快照的 grain 字段直传 WebGL finish pass uniform 与 OptiX
    后处理内核，两链都在 tone map 后线性域同点加噪、同一 uniform 语义）；「保存」
    经 `ctx.profile_store.merge_into_active` 写入激活档案 camera 节（与通光量同
    链路）；默认 0.012（对齐真机实测，docs/research/2026-09-06-真机传感器噪声
    实测.md），可调范围 0.0~0.05（校验单一来源 config.mount.validate_grain，
    0 = 关闭颗粒像素级直通）。

    方块高度语义（#1422）：当前值权威 = 世界块（Block.height——引擎盒体半尺寸
    与双端渲染都消费它，不是渲染运行态参数；POST 只改世界值 + 重建引擎场景，
    下次出图经快照 blocks[].height 生效），「保存」经 `ctx.profile_store.
    merge_into_active` 写入激活档案 blocks 节（{color: {height}}）、「重置」
    经 resolved_block_heights 解析档案值（缺节/缺色 = 默认等高 30mm）并
    重建引擎；默认 = 该色边长、量程 10~60mm（校验单一来源
    world/entities.validate_block_height）。世界写入前置照 mount.py：运动中 409、
    场景写入独占窗口（scene_write_window）、被吸盘持有 409。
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
        """保存畸变系数到激活渲染档案：把当前运行态五系数合并写入激活档案（其余节
        保留；指针缺失自动补 default）。只持久化、不改变运行态。写盘在线程池执行
        （禁事件循环阻塞 I/O）。"""
        coeffs = ctx.render_state.view().distortion
        await asyncio.to_thread(ctx.profile_store.merge_into_active, distortion=coeffs)
        return ctx.render_state.view().distortion_payload()

    @router.post("/api/camera/distortion/reload")
    async def reload_distortion() -> dict:
        """重置为档案值：从激活渲染档案重读畸变五系数重置运行态（指针缺失自动补
        default；档案损坏 → SimulatorError，全局 handler 转 409）。读盘在线程池
        执行。"""
        profile = await asyncio.to_thread(ctx.profile_store.load_active)
        coeffs = tuple(float(profile.camera["distortion"][key]) for key in CAMERA_LENS_KEYS)
        ctx.render_state.set_distortion(coeffs)
        return ctx.render_state.view().distortion_payload()

    # ---------- 托盘框线线宽（#1350：面板可调 + 显式保存写回 tray_print 节） ----------

    @router.get("/api/tray-print/line-width")
    async def get_tray_line_width() -> dict:
        """当前托盘框线打印纹线宽（米；RenderState 运行态，面板数值输入回显源）。"""
        return ctx.render_state.view().tray_line_width_payload()

    @router.post("/api/tray-print/line-width")
    async def set_tray_line_width(body: _TrayLineWidthRequest) -> dict:
        """实时调线宽：写共享 RenderState，下次出图生效（WebGL decal 重建 +
        OptiX 环条几何同源消费快照字段）。只改运行态，不落盘——持久化走
        /api/tray-print/line-width/save（同 #469「调参不自动落盘」定案）。
        越界（0.1~0.6mm 外）→ 422。
        """
        try:
            ctx.render_state.set_tray_line_width(body.ring_line_width)
        except SimulatorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ctx.render_state.view().tray_line_width_payload()

    @router.post("/api/tray-print/line-width/save")
    async def save_tray_line_width() -> dict:
        """保存线宽到激活渲染档案 tray_print 节（合并写入，其余节保留；指针缺失
        自动补 default）。只持久化、不改变运行态。写盘在线程池执行（禁事件循环
        阻塞 I/O）。
        """
        width = ctx.render_state.view().tray_line_width
        await asyncio.to_thread(ctx.profile_store.merge_into_active, ring_line_width=width)
        return ctx.render_state.view().tray_line_width_payload()

    @router.post("/api/tray-print/line-width/reload")
    async def reload_tray_line_width() -> dict:
        """重置为档案值：从激活渲染档案重读线宽重置运行态（指针缺失自动补
        default；非法值 → SimulatorError 409）。读盘在线程池执行。"""
        profile = await asyncio.to_thread(ctx.profile_store.load_active)
        width = float(profile.tray_print["ring_line_width"])
        ctx.render_state.set_tray_line_width(width)
        return ctx.render_state.view().tray_line_width_payload()

    # ---------- 相机视场角（#1413：物理变焦语义，面板调参 + 显式保存写回） ----------

    @router.get("/api/camera/fov")
    async def get_camera_fov() -> dict:
        """当前相机水平视场角（度；RenderState 运行态，面板数值输入回显源）。"""
        return ctx.render_state.view().camera_fov_payload()

    @router.post("/api/camera/fov")
    async def set_camera_fov(body: _CameraFovRequest) -> dict:
        """实时调视场角：写共享 RenderState，下一帧快照的 CameraFrame.fx/fy 按新
        FOV 重算直传（WebGL CapturePayload 与 OptiX CameraDesc 双端零改动消费）。
        只改运行态，不落盘——持久化走 /api/camera/fov/save（同 #469「调参不自动
        落盘」定案）。越界（40~80° 外）→ 422。
        """
        try:
            ctx.render_state.set_camera_fov(body.horizontal_fov_deg)
        except SimulatorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ctx.render_state.view().camera_fov_payload()

    @router.post("/api/camera/fov/save")
    async def save_camera_fov() -> dict:
        """保存视场角到激活渲染档案 camera 节（合并写入，其余节保留；指针缺失
        自动补 default）。只持久化、不改变运行态。写盘在线程池执行（禁事件循环
        阻塞 I/O）。"""
        fov_deg = ctx.render_state.view().camera_fov_deg
        await asyncio.to_thread(ctx.profile_store.merge_into_active, horizontal_fov_deg=fov_deg)
        return ctx.render_state.view().camera_fov_payload()

    @router.post("/api/camera/fov/reload")
    async def reload_camera_fov() -> dict:
        """重置为档案值：从激活渲染档案重读视场角重置运行态（指针缺失自动补
        default；非法值 → SimulatorError 409；旧档案缺键按默认 60° 兼容加载）。
        读盘在线程池执行。"""
        profile = await asyncio.to_thread(ctx.profile_store.load_active)
        ctx.render_state.set_camera_fov(float(profile.camera["horizontal_fov_deg"]))
        return ctx.render_state.view().camera_fov_payload()

    # ---------- 通光量（#1414：线性域曝光增益，面板调参 + 显式保存写回） ----------

    @router.get("/api/camera/exposure")
    async def get_exposure() -> dict:
        """当前通光量（线性曝光增益倍数；RenderState 运行态，面板数值输入回显源）。"""
        return ctx.render_state.view().exposure_payload()

    @router.post("/api/camera/exposure")
    async def set_exposure(body: _ExposureRequest) -> dict:
        """实时调通光量：写共享 RenderState，下一帧快照的 exposure 字段直传
        WebGL tone map uniform 与 OptiX 后处理内核（Neutral 曲线前乘，两链同一
        uniform 语义）。只改运行态，不落盘——持久化走 /api/camera/exposure/save
        （同 #469「调参不自动落盘」定案）。越界（0.25~4.0 外）→ 422。
        """
        try:
            ctx.render_state.set_exposure(body.exposure)
        except SimulatorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ctx.render_state.view().exposure_payload()

    @router.post("/api/camera/exposure/save")
    async def save_exposure() -> dict:
        """保存通光量到激活渲染档案 camera 节（合并写入，其余节保留；指针缺失
        自动补 default）。只持久化、不改变运行态。写盘在线程池执行（禁事件循环
        阻塞 I/O）。"""
        exposure = ctx.render_state.view().exposure
        await asyncio.to_thread(ctx.profile_store.merge_into_active, exposure=exposure)
        return ctx.render_state.view().exposure_payload()

    @router.post("/api/camera/exposure/reload")
    async def reload_exposure() -> dict:
        """重置为档案值：从激活渲染档案重读通光量重置运行态（指针缺失自动补
        default；非法值 → SimulatorError 409；旧档案缺键/空映射按默认 1.0 兼容
        加载）。读盘在线程池执行。"""
        profile = await asyncio.to_thread(ctx.profile_store.load_active)
        ctx.render_state.set_exposure(float(profile.camera["exposure"]))
        return ctx.render_state.view().exposure_payload()

    # ---------- 出图颗粒（#1419：线性域均匀亮度噪声 ±，面板调参 + 显式保存写回） ----------

    @router.get("/api/camera/grain")
    async def get_grain() -> dict:
        """当前出图颗粒幅度（线性域 ±；RenderState 运行态，面板数值输入回显源）。"""
        return ctx.render_state.view().grain_payload()

    @router.post("/api/camera/grain")
    async def set_grain(body: _GrainRequest) -> dict:
        """实时调出图颗粒：写共享 RenderState，下一帧快照的 grain 字段直传
        WebGL finish pass uniform 与 OptiX 后处理内核（tone map 后线性域加噪，
        两链同一语义）。只改运行态，不落盘——持久化走 /api/camera/grain/save
        （同 #469「调参不自动落盘」定案）。越界（0.0~0.05 外）→ 422。
        """
        try:
            ctx.render_state.set_grain(body.grain)
        except SimulatorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ctx.render_state.view().grain_payload()

    @router.post("/api/camera/grain/save")
    async def save_grain() -> dict:
        """保存出图颗粒到激活渲染档案 camera 节（合并写入，其余节保留；指针
        缺失自动补 default）。只持久化、不改变运行态。写盘在线程池执行（禁事件
        循环阻塞 I/O）。"""
        grain = ctx.render_state.view().grain
        await asyncio.to_thread(ctx.profile_store.merge_into_active, grain=grain)
        return ctx.render_state.view().grain_payload()

    @router.post("/api/camera/grain/reload")
    async def reload_grain() -> dict:
        """重置为档案值：从激活渲染档案重读颗粒幅度重置运行态（指针缺失自动
        补 default；非法值 → SimulatorError 409；旧档案缺键按默认 0.012 兼容
        加载）。读盘在线程池执行。"""
        profile = await asyncio.to_thread(ctx.profile_store.load_active)
        ctx.render_state.set_grain(float(profile.camera["grain"]))
        return ctx.render_state.view().grain_payload()

    # ---------- 方块高度（#1422：逐块高度可调；随畸变/fov 旋钮链路
    #           GET 回显 / POST 调参 / save / reload 写读 profile blocks 节） ----------

    @router.get("/api/blocks/height")
    async def get_block_heights() -> dict:
        """当前世界逐块高度（米，键序 = 世界块序）：面板逐块数值输入回显源。"""
        return _block_heights_payload(ctx.world)

    @router.post("/api/blocks/height")
    async def set_block_height(body: _BlockHeightRequest) -> dict:
        """实时调单块高度：写世界块 height 并重建引擎场景（盒体半尺寸构造期烘焙进
        引擎）——即时生效（物理碰撞体与双端渲染随高度），世界渲染快照经
        blocks[].height 携带（panel_view/出图页同源）。

        世界级写入前置（mount.py 同款）：运动中 409（重建会抽掉插值循环脚下状态）
        + 场景写入独占窗口（issue #1098 占运动通道 + 在途旋转动画让位）；未知颜色
        404、越界（10~60mm 外）422、被吸盘持有 409。只改运行态不落盘——持久化走
        /api/blocks/height/save（同 #469「调参不自动落盘」定案）。
        """
        try:
            color = BlockColor(body.color)
        except ValueError:
            raise HTTPException(status_code=404, detail=f"未知方块颜色: {body.color}") from None
        block = next((b for b in ctx.world.blocks if b.color is color), None)
        if block is None:
            raise HTTPException(status_code=404, detail=f"方块颜色不存在于当前世界: {body.color}")
        if block.state is BlockState.GRIPPED:
            raise HTTPException(status_code=409, detail=f"方块 {body.color} 被吸盘持有中，先放下再调高度")
        try:
            validate_block_height(body.height, where=f"方块 {body.color} 高度")
        except SimulatorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒调：请等待当前运动结束后再调节方块高度")
        async with ctx.scene_write_window():
            ctx.world.apply_block_heights({color: body.height})
        return _block_heights_payload(ctx.world)

    @router.post("/api/blocks/height/save")
    async def save_block_heights() -> dict:
        """保存当前世界逐块高度到激活档案 blocks 节（merge_into_active 合并写入
        {color: {height}}——未覆盖颜色与其余节保留；指针缺失自动补 default）。
        只持久化、不改变运行态。写盘在线程池执行（禁事件循环阻塞 I/O）。"""
        heights = {block.color.value: block.height for block in ctx.world.blocks}
        await asyncio.to_thread(ctx.profile_store.merge_into_active, block_heights=heights)
        return _block_heights_payload(ctx.world)

    @router.post("/api/blocks/height/reload")
    async def reload_block_heights() -> dict:
        """重置为档案值：从激活渲染档案重读 blocks 节，经 resolved_block_heights
        解析出当前世界逐块高度（缺节/缺色 = 默认等高 30mm）并重建引擎场景
        （同一重物化路径）。运动中 409；读盘在线程池执行（禁事件循环阻塞 I/O）；
        档案损坏 → 全局 handler 转 409。"""
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒调：请等待当前运动结束后再重置方块高度")
        profile = await asyncio.to_thread(ctx.profile_store.load_active)
        heights = resolved_block_heights(profile.blocks, (block.color for block in ctx.world.blocks))
        async with ctx.scene_write_window():
            ctx.world.apply_block_heights(heights)
        return _block_heights_payload(ctx.world)

    # ---------- OptiX 档位（#961 / ADR 0025 决策 8：运行时档位热切） ----------

    @router.get("/api/render/optix-profile")
    async def get_optix_profile() -> dict:
        """当前 OptiX 档位状态（active=运行态、saved=simulator.yaml 真值、
        switching=切档任务在途）。backend 非 OptiX 时 available=False 其余字段
        仍完整返回（前端禁用控件但能显示档位清单与文件值）。saved 每次重读
        simulator.yaml（线程池执行，禁事件循环阻塞 I/O）。
        """
        return asdict(await asyncio.to_thread(ctx.optix_profiles.view))

    @router.post("/api/render/optix-profile")
    async def apply_optix_profile(body: _OptixProfileRequest) -> dict:
        """应用档位（只改运行态）：候选 renderer 构造+prepare+纹理同步+预热在
        线程池完成后帧边界换入（CaptureService.replace_renderer）；失败保留旧档
        原错抛出。未知档 422；非 OptiX 后端/切换中 409。阻塞段全部 to_thread
        ——native 构造/prepare/close 绝不在事件循环执行。
        """
        if body.profile not in OPTIX_PROFILES:
            raise HTTPException(
                status_code=422, detail=f"未知 OptiX 渲染档: {body.profile}（合法：{list(OPTIX_PROFILES)}）"
            )
        try:
            view = await asyncio.to_thread(ctx.optix_profiles.apply, body.profile)
        except SimulatorError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return asdict(view)

    @router.post("/api/render/optix-profile/save")
    async def save_optix_profile() -> dict:
        """保存当前 active 档到 simulator.yaml render.optix.profile（ruamel
        round-trip 保留注释/其他键）。非 OptiX 后端/切换中 409。
        """
        try:
            view = await asyncio.to_thread(ctx.optix_profiles.save)
        except SimulatorError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return asdict(view)

    @router.post("/api/render/optix-profile/reload")
    async def reload_optix_profile() -> dict:
        """重置为文件值：读 simulator.yaml 档位并走与 apply 相同的热切路径
        （切换失败 active 保持，不能只改回显）。非 OptiX 后端/切换中 409。
        """
        try:
            view = await asyncio.to_thread(ctx.optix_profiles.reload)
        except SimulatorError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return asdict(view)
