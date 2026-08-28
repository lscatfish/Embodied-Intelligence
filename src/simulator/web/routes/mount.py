# SPDX-License-Identifier: Apache-2.0
"""仿真 Web 面板工具头安装参数路由（issue #868）：工具头安装参数（4 端点）。

自 `web/app.py` 单工厂纯搬迁（#868）：`_current_mount`/`_mount_dict` 由嵌套闭包 →
模块级函数，`executor`/`world`/`yaw_animator` 闭包变量 → `ctx.` 前缀机械改写。
`save_toolhead_mount`/`load_toolhead_mount` 经 `web.app` 模块属性在调用时解析（测试
monkeypatch 目标，见 tests/simulator/test_panel_mount.py）。handler 内部逻辑一字不改
（HTTP 面零变化）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import simulator.web.app as _app
from simulator.config.mount import ToolheadMount

if TYPE_CHECKING:
    from simulator.web.app import PanelContext
    from simulator.world.world import SimWorld

# 工具头安装参数字段映射（issue #469）：POST 请求体键 → ToolheadMount 字段名
# （camera/suction 两节；值与 simulator.yaml / ADR 0018 同构）
_CAMERA_FIELD_ATTRS = (
    ("dx", "camera_dx"),
    ("dy", "camera_dy"),
    ("dz", "camera_dz"),
    ("rx", "camera_rx"),
    ("ry", "camera_ry"),
    ("rz", "camera_rz"),
)
_SUCTION_FIELD_ATTRS = (
    ("mount_drop", "suction_mount_drop"),
    ("tilt_sx", "suction_tilt_sx"),
    ("tilt_sy", "suction_tilt_sy"),
    ("rest_length", "suction_rest_length"),
)


class _CameraParams(BaseModel):
    """相机安装参数（法兰局部系：位置偏移米 + 安装姿态角弧度，ADR 0018；rz 全角度
    合法，issue #533）。全量或部分。"""

    dx: float | None = None
    dy: float | None = None
    dz: float | None = None
    rx: float | None = None
    ry: float | None = None
    rz: float | None = None


class _SuctionParams(BaseModel):
    """吸盘安装参数（法兰局部系：安装点下垂/倾角/静止长度，米/弧度）。全量或部分。"""

    mount_drop: float | None = None
    tilt_sx: float | None = None
    tilt_sy: float | None = None
    rest_length: float | None = None


class _MountRequest(BaseModel):
    """工具头安装参数调节请求（issue #469）：camera/suction 两节，全量或部分字段。

    非法值（如吸盘倾角大到轴不再指向工作方向）由 SuctionSpring 构造校验，
    经 422 透出（见 rematerialize）。
    """

    camera: _CameraParams | None = None
    suction: _SuctionParams | None = None


def _current_mount(world: SimWorld) -> ToolheadMount:
    """当前运行态工具头安装参数（相机字段直写 + 吸盘弹簧参数 → ToolheadMount，issue #469）。

    面板调参的权威读取：保存写回 / reload 重置 / GET 回显 / 部分调参合并都用它，
    全仓库唯一一处「ToolHead + SuctionSpring → ToolheadMount」映射。
    """
    toolhead = world.toolhead
    spring = toolhead.spring
    return ToolheadMount(
        camera_dx=toolhead.camera_dx,
        camera_dy=toolhead.camera_dy,
        camera_dz=toolhead.camera_dz,
        camera_rx=toolhead.camera_rx,
        camera_ry=toolhead.camera_ry,
        camera_rz=toolhead.camera_rz,
        suction_mount_drop=spring.mount_drop,
        suction_tilt_sx=spring.tilt_sx,
        suction_tilt_sy=spring.tilt_sy,
        suction_rest_length=spring.rest_length,
    )


def _mount_dict(mount: ToolheadMount) -> dict:
    """ToolheadMount → REST 载荷（camera/suction 两节，与 POST /api/toolhead/mount 请求同构）。"""
    return {
        "camera": {
            "dx": mount.camera_dx,
            "dy": mount.camera_dy,
            "dz": mount.camera_dz,
            "rx": mount.camera_rx,
            "ry": mount.camera_ry,
            "rz": mount.camera_rz,
        },
        "suction": {
            "mount_drop": mount.suction_mount_drop,
            "tilt_sx": mount.suction_tilt_sx,
            "tilt_sy": mount.suction_tilt_sy,
            "rest_length": mount.suction_rest_length,
        },
    }


def register_mount_routes(router: APIRouter, ctx: PanelContext) -> None:
    """注册工具头安装参数域 4 端点（issue #469：面板滑块实时调参 + 显式保存写回）。"""

    @router.get("/api/toolhead/mount")
    async def get_mount() -> dict:
        """当前工具头安装参数（camera/suction 两节，与 POST 请求体同构）：面板滑块回显源。

        与面板视图载荷（toolhead.camera/suction 段）并行：视图段的 suction 只有安装
        几何派生（mount/axis/rest_length），原始倾角 tilt_sx/tilt_sy 不在此列，滑块
        初始化与调参后回读经本端点取原始十参数（唯一源 = 当前运行态）。
        """
        return _mount_dict(_current_mount(ctx.world))

    @router.post("/api/toolhead/mount")
    async def adjust_mount(body: _MountRequest) -> dict:
        """实时调参（十参数全量或部分）：吸盘参数 → `world.rematerialize(mount)` 重建
        引擎场景；相机参数 → 字段直写（活参数，不重建引擎）。

        **运动中拒调**：`MotionExecutor.busy`（运动锁占用中 = 插值循环正在写引擎）时
        返 409——重建会抽掉其脚下状态（#485 前提）。未注入 executor 时无运动通道，
        不做 busy 检查。非法吸盘倾角由 SuctionSpring 构造校验（rematerialize 内，
        失败不改变世界状态）经 422 透出。
        """
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒调：请等待当前运动结束后再调节工具头安装参数")
        if body.camera is None and body.suction is None:
            raise HTTPException(status_code=400, detail="请求体为空：至少提供 camera 或 suction 一节")
        # 合并请求更新到当前运行态参数（frozen dataclass 用 dataclasses.replace 重建）
        merged = _current_mount(ctx.world)
        if body.camera is not None:
            for key, attr in _CAMERA_FIELD_ATTRS:
                value = getattr(body.camera, key)
                if value is not None:
                    merged = replace(merged, **{attr: value})
        if body.suction is not None:
            for key, attr in _SUCTION_FIELD_ATTRS:
                value = getattr(body.suction, key)
                if value is not None:
                    merged = replace(merged, **{attr: value})
        if body.suction is not None:
            # 吸盘参数 → rematerialize 重建引擎场景（合并后的相机参数随 mount 一并应用）；
            # 重建会抽掉在途旋转动画脚下的引擎状态，先令其让位（issue #561，#485 同前提）
            await ctx.yaw_animator.stop_and_wait()
            try:
                ctx.world.rematerialize(merged)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
        else:
            # 仅相机参数 → 字段直写（活参数，不重建引擎）
            ctx.world.toolhead.camera_dx = merged.camera_dx
            ctx.world.toolhead.camera_dy = merged.camera_dy
            ctx.world.toolhead.camera_dz = merged.camera_dz
            ctx.world.toolhead.camera_rx = merged.camera_rx
            ctx.world.toolhead.camera_ry = merged.camera_ry
            ctx.world.toolhead.camera_rz = merged.camera_rz
        return ctx.view()

    @router.post("/api/toolhead/mount/save")
    async def save_mount() -> dict:
        """保存到 simulator.yaml：把当前运行态参数写回 YAML（ruamel round-trip 保留
        注释/格式/未知节）。只持久化、不改变运行态——调参只改运行态不自动落盘，
        显式保存才写回（issue #469 定案）。
        """
        _app.save_toolhead_mount(_current_mount(ctx.world))
        return ctx.view()

    @router.post("/api/toolhead/mount/reload")
    async def reload_mount() -> dict:
        """重置为文件值：从 simulator.yaml 重读（load_toolhead_mount 现成）重置运行态，
        吸盘参数同样走 rematerialize（重建引擎场景）。运动中同样拒调（409）；
        文件中途损坏 → SimulatorError（全局 handler 转 409）；吸盘倾角非法 → 422。
        """
        if ctx.executor is not None and ctx.executor.busy:
            raise HTTPException(status_code=409, detail="运动中拒调：请等待当前运动结束后再重置工具头安装参数")
        mount = _app.load_toolhead_mount()
        # 吸盘参数重置走 rematerialize 重建引擎场景，在途旋转动画先让位（issue #561）
        await ctx.yaw_animator.stop_and_wait()
        try:
            ctx.world.rematerialize(mount)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return ctx.view()
