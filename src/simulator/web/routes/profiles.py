# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板设备档案路由（issue #1411）：渲染档案选择器（4 端点）。

档案语义（存储层见 `store/profile_store.py`，issue #1410）：一份命名档案在
`data/sim_profiles/<名>.yaml` 保存 camera.distortion / camera.horizontal_fov_deg /
camera.exposure / camera.grain / tray_print.ring_line_width / materials 六个渲染节 +
blocks 节（#1422 逐块高度，原预留节转活跃——focal 仍为预留节；
camera.horizontal_fov_deg 为 #1413 相机视场角、camera.exposure 为 #1414 通光量、
camera.grain 为 #1419 出图颗粒幅度）——profile = 一整套设备参数，
切换档案 = 整组参数原子生效（#1409 定案，与畸变/线宽同节语义）。
本域端点把面板当前运行态（RenderState 唯一运行态，#923 + 世界逐块高度 #1422）
与具名档案互相搬运，不写 simulator.yaml（同 render.py 口径：档案与 simulator.yaml
是两套持久层，前者经本域端点维护、后者仍是启动/显式保存的底）。

**渲染面（不碰世界）**：材质/畸变/框线线宽/相机视场角只影响渲染管线（下次出图
经快照载荷生效），不改引擎场景；**blocks 节（#1422 逐块高度）例外——载入时要写
世界块并重建引擎场景**（与 /api/blocks/height 端点同链路：scene_write_window +
运动中 409 前置 + 持有中拒绝），因此本域 load 端点占用场景写入窗口、受运动中
约束；save 端点只读世界高度落档、不写世界。

错误语义（对齐 layouts.py）：保存/载入被拒（档案损坏/非法名）返回 ok:false + 原因
（HTTP 200，结构化载荷让前端统一处理反馈）；未知名 404（客户端错误）；
handler 内磁盘 I/O（列表/读写/删/指针）一律 `asyncio.to_thread` 下放线程池
（事件循环禁阻塞 I/O，store 模块 docstring「异步消费方义务」）。
"""

from __future__ import annotations

import asyncio
from types import MappingProxyType
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from simulator.config.mount import MATERIAL_SURFACES
from simulator.render.state import RenderState, RenderStateView
from simulator.store.profile_store import ProfileData, default_profile
from simulator.world.errors import SimulatorError
from simulator.world.layout import resolved_block_heights

if TYPE_CHECKING:
    from simulator.web.app import PanelContext
    from simulator.world.world import SimWorld


class _ProfileActionRequest(BaseModel):
    """设备档案操作请求（issue #1411）：name = 档案名（save/load/delete 共用）。"""

    name: str


def _current_sections(state: RenderStateView, world: SimWorld) -> dict:
    """当前运行态 → 档案覆盖节（键序与 profile_store yaml 契约一致）。

    - `distortion`：{k1..k3}（RenderState 畸变 payload，键名与 yaml/GLSL 一致）；
    - `tray_line_width`：float（框线线宽，米）；
    - `camera_fov_deg`：float（相机视场角，度，#1413）；
    - `exposure`：float（通光量，线性曝光增益，#1414）；
    - `grain`：float（出图颗粒幅度，线性域 ±，#1419）；
    - `materials`：{surface: 档案名}；
    - `blocks`：{color: 米}（#1422 逐块高度——从世界读当前值，「保存 = 运行态
      显式写回」语义，与 RenderState 各节同构）。
    """
    return {
        "distortion": state.distortion_payload(),
        "tray_line_width": state.tray_line_width_payload()["ring_line_width"],
        "camera_fov_deg": state.camera_fov_deg,
        "exposure": state.exposure,
        "grain": state.grain,
        "materials": dict(state.materials),
        "blocks": {block.color.value: block.height for block in world.blocks},
    }


def _merged_profile(base: ProfileData, sections: dict) -> ProfileData:
    """基础档案 + 运行态覆盖节 → 新 ProfileData（save 前组装）。

    camera 节五键齐备：#1413 起 horizontal_fov_deg 为运行态覆盖节（视场角是设备
    渲染参数，切档案须整组生效——#1409 定案），#1414 起 exposure、#1419 起 grain
    同为覆盖节（通光量/颗粒幅度是设备渲染参数，与视场角同节语义）；blocks 节自 #1422 起为覆盖节
    （逐块高度从世界读，切档案整组生效——与原预留节透传保留语义不同，本域
    save 端点负责供应）；focal 仍为预留节，保留 base 原值。
    """
    return ProfileData(
        camera=MappingProxyType(
            {
                "focal": base.camera["focal"],
                "distortion": MappingProxyType(dict(sections["distortion"])),
                "exposure": sections["exposure"],
                "grain": sections["grain"],
                "horizontal_fov_deg": sections["camera_fov_deg"],
            }
        ),
        tray_print=MappingProxyType({"ring_line_width": sections["tray_line_width"]}),
        materials=MappingProxyType(dict(sections["materials"])),
        blocks=MappingProxyType(
            {color: MappingProxyType({"height": float(height)}) for color, height in sections["blocks"].items()}
        ),
    )


def _apply_profile(state: RenderState, data: ProfileData) -> None:
    """档案各节 → RenderState 各 setter 批量应用（固定顺序：畸变 → 线宽 → 视场角 →
    通光量 → 颗粒 → 逐 surface 材质；**blocks 节不在此——世界写在 load 端点尾部单独处理**）。

    应用顺序固定并在 docstring 说明：set_distortion / set_tray_line_width /
    set_camera_fov / set_exposure / set_grain / set_material 各自独立校验（setter 为唯一校验点）
    且互不依赖，顺序本身不影响结果——固定仅为可预期契约（测试与文档同序）。setter
    **校验失败**抛 SimulatorError（如材质名不在 MaterialCatalog）；构造期异常类型与
    setter 校验语义解耦：畸变值经 `float(...)` 显式归一——validate_distortion 对
    长度 ≠ 5 抛 ValueError（非 SimulatorError），本处经 load_data 结构校验（五键
    齐全 + 数值有限）保证不可达，归一后构造期错误不可能冒到 handler 的
    SimulatorError 捕获之外。setter 校验失败时先应用的节已生效（渲染参数各节相互
    独立，不构造回滚）。
    """
    state.set_distortion(tuple(float(v) for v in data.camera["distortion"].values()))
    state.set_tray_line_width(float(data.tray_print["ring_line_width"]))
    state.set_camera_fov(float(data.camera["horizontal_fov_deg"]))
    state.set_exposure(float(data.camera["exposure"]))
    state.set_grain(float(data.camera["grain"]))
    # 按 surface 白名单固定序应用；档案节缺失的表面跳过（视为不覆盖）
    for surface in MATERIAL_SURFACES:
        if surface in data.materials:
            state.set_material(surface, data.materials[surface])


def register_profiles_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册设备档案域 4 端点（issue #1411：面板新建/切换/保存/删除档案）。"""

    @router.get("/api/profiles")
    async def get_profiles() -> dict:
        """设备档案列表：names（含 <名>.yaml 的档案名，排序）+ active（激活指针）。

        列表扫描与激活指针读取是纯文件 I/O，to_thread 下放线程池（事件循环禁阻塞 I/O）。
        """
        names = await asyncio.to_thread(ctx.profile_store.list_profiles)
        active = await asyncio.to_thread(ctx.profile_store.read_active)
        return {"names": names, "active": active}

    @router.post("/api/profiles/save")
    async def save_profile(body: _ProfileActionRequest) -> dict:
        """保存当前运行态为具名档案（同名覆盖六节；成功后写激活指针）。

        保存语义（issue #1411 定案；#1413/#1414/#1422 扩展）：从 RenderState.view()
        各 payload 组装 camera.distortion / camera.horizontal_fov_deg / camera.exposure /
        camera.grain / tray_print.ring_line_width / materials 六节，**blocks 节（逐块高度，#1422）从
        世界当前各块 height 读**——「保存 = 运行态显式写回」，与其余五节同构（高度
        只经 /api/blocks/height 或本端点落档）；目标档案已存在 → 先 load_data 取出
        作底、只覆盖这六节（focal 预留节保留原值）；不存在 → 以 default_profile()
        为底覆盖六节。档案损坏或非法名 → ok:false + 原因（不静默覆盖损坏档案——
        损坏即「先取出」失败）。保存后写 active 指针（对齐布局 save 刷新 last 语义）。
        不改世界状态，不受场景锁/运动中约束。
        """
        names = await asyncio.to_thread(ctx.profile_store.list_profiles)
        if body.name not in names:
            base = default_profile()
        else:
            try:
                base = await asyncio.to_thread(ctx.profile_store.load_data, body.name)
            except SimulatorError as exc:
                return {"ok": False, "reason": str(exc)}
        data = _merged_profile(base, _current_sections(ctx.render_state.view(), ctx.world))
        try:
            await asyncio.to_thread(ctx.profile_store.save, body.name, data)
            await asyncio.to_thread(ctx.profile_store.write_active, body.name)
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "name": body.name}

    @router.post("/api/profiles/load")
    async def load_profile(body: _ProfileActionRequest) -> dict:
        """载入档案到运行态（未知名 404；损坏 ok:false + 原因；成功后写激活指针）。

        应用顺序固定（`_apply_profile`）：畸变 → 线宽 → 视场角 → 通光量 → 颗粒 →
        逐 surface 材质，各 setter 自带校验；档案已经 store 层结构校验。**尾部应用 blocks 节
        （#1422 逐块高度）：经 resolved_block_heights 解析出当前世界逐块高度（缺节/
        缺色 = 默认布局差异化高度）→ `world.apply_block_heights` 重建引擎场景——
        世界写，前置条件与 /api/blocks/height 端点同款：运动中 409（先于任何应用，
        避免渲染节已生效再失败）+ `scene_write_window` 独占 + 持有拦截（SimulatorError
        → ok:false + 原因）；渲染节部分已应用不构造回滚（与 _apply_profile 各 setter
        独立失败语义一致）。成功后写 active 指针（对齐布局 load 刷新 last 语义）。
        """
        names = await asyncio.to_thread(ctx.profile_store.list_profiles)
        if body.name not in names:
            raise HTTPException(status_code=404, detail=f"档案不存在: {body.name}")
        try:
            data = await asyncio.to_thread(ctx.profile_store.load_data, body.name)
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(
                status_code=409, detail="运动中拒绝载入：请等待当前运动结束后再切换档案（方块高度需重建引擎场景）"
            )
        try:
            _apply_profile(ctx.render_state, data)
            heights = resolved_block_heights(data.blocks, (block.color for block in ctx.world.blocks))
            async with ctx.scene_write_window():
                ctx.world.apply_block_heights(heights)
            await asyncio.to_thread(ctx.profile_store.write_active, body.name)
        except SimulatorError as exc:
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "name": body.name}

    @router.post("/api/profiles/delete")
    async def delete_profile(body: _ProfileActionRequest) -> dict:
        """删除档案；未知名 → 404。删除的是激活指针指向的档案 → 指针一并清除
        （store.delete 内置语义，对齐布局 delete 清 last）。不改世界状态，
        不受场景锁约束。
        """
        names = await asyncio.to_thread(ctx.profile_store.list_profiles)
        if body.name not in names:
            raise HTTPException(status_code=404, detail=f"档案不存在: {body.name}")
        await asyncio.to_thread(ctx.profile_store.delete, body.name)
        return {"ok": True}
