# SPDX-License-Identifier: Apache-2.0
"""人工高度档案 REST adapter（issue #1364 手填入口）：九色 mm 数值读写。

- ``GET /api/assembly/heights`` → ``{revision, updated_at, heights_mm}``（九键全量
  模板，未填写色为 null）；
- ``PUT /api/assembly/heights`` → 必传 ``expected_revision`` + 完整九色
  ``heights_mm``（部分更新拒绝 400）；revision 冲突 409
  ``detail={"reason": "revision_conflict", "current_revision": ...}``；
  非法值（0/负数/NaN/Infinity/字符串数字/未知颜色键/bool）与畸形载荷 400。

store 由组合根创建并与 ``BlockHeightService`` 共享同一实例（#1364 组合根收敛，
禁止各自读盘缓存）；路由层不自建存储。数值合法性判定唯一实现在
``agent/height/profile.py``（store.save 的 ValueError），本模块只做错误码翻译与
「完整九色」的接口层约束——不复制校验规则。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, StrictInt, ValidationError, field_validator

from embodied_agent.agent.height.profile import (
    BLOCK_HEIGHT_COLORS,
    ManualHeightProfile,
    ManualHeightProfileStore,
    ManualHeightRevisionError,
)
from embodied_agent.runtime_config import RuntimeConfigError


class AssemblyHeightsRequest(BaseModel):
    """PUT 载荷模型：畸形载荷（未知字段/类型不符/字符串数字）在类型层 400。

    ``expected_revision`` 用 StrictInt（不宽松转换，对齐 step_payload 先例）；
    ``heights_mm`` 值只接受有限正数或 null——字符串数字/布尔在 Pydantic 宽松
    转换前经 ``mode="before"`` 校验器拦截（掩盖调用方 bug 不得静默修复）。
    """

    model_config = ConfigDict(extra="forbid")

    expected_revision: StrictInt
    heights_mm: dict[str, float | None]

    @field_validator("heights_mm", mode="before")
    @classmethod
    def _reject_non_numeric(cls, value: object) -> object:
        """类型层拦截：拒绝 bool/字符串数字/非数值（NaN/Infinity 归 store 判定）。"""
        if not isinstance(value, dict):
            raise ValueError("heights_mm 必须是对象")
        for color, item in value.items():
            if item is not None and (isinstance(item, bool) or not isinstance(item, (int, float))):
                raise ValueError(f"{color} 高度必须是有限正数（毫米）或 null")
        return value


def _profile_view(profile: ManualHeightProfile) -> dict:
    """GET/PUT 响应的档案视图：九键全量模板（未填写色 null）。"""
    return {
        "revision": profile.revision,
        "updated_at": profile.updated_at,
        "heights_mm": {color: profile.heights_mm.get(color) for color in BLOCK_HEIGHT_COLORS},
    }


def create_assembly_heights_router(store: ManualHeightProfileStore) -> APIRouter:
    """人工高度档案路由；store 为组合根唯一实例（与 BlockHeightService 共享）。"""
    router = APIRouter(prefix="/assembly")

    @router.get("/heights")
    def get_assembly_heights():
        try:
            return _profile_view(store.load())
        except (RuntimeConfigError, OSError) as exc:
            # 配置损坏由组合根启动时拦截；运行期再损属服务器异常，显式 500 不兜底
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.put("/heights")
    def save_assembly_heights(payload: dict):
        try:
            req = AssemblyHeightsRequest.model_validate(payload)
        except ValidationError as exc:
            errors = "; ".join(
                f"{'.'.join(str(part) for part in err['loc']) or '载荷'}: {err['msg']}" for err in exc.errors()
            )
            raise HTTPException(status_code=400, detail=f"人工高度载荷不合法: {errors}") from exc
        if set(req.heights_mm) != set(BLOCK_HEIGHT_COLORS):
            missing = ", ".join(sorted(set(BLOCK_HEIGHT_COLORS) - set(req.heights_mm)))
            extra = ", ".join(sorted(set(req.heights_mm) - set(BLOCK_HEIGHT_COLORS)))
            detail = "heights_mm 必须提交完整九色"
            if missing:
                detail += f"；缺失: {missing}"
            if extra:
                detail += f"；未知键: {extra}"
            raise HTTPException(status_code=400, detail=detail)
        try:
            profile = store.save(expected_revision=req.expected_revision, heights_mm=req.heights_mm)
        except ManualHeightRevisionError as exc:
            current = store.load().revision
            raise HTTPException(
                status_code=409,
                detail={"reason": "revision_conflict", "current_revision": current},
            ) from exc
        except (RuntimeConfigError, OSError) as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except ValueError as exc:
            # 0/负数/NaN/Infinity/未知色键/空值等非法高度值（判定唯一实现在 store）
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _profile_view(profile)

    return router


__all__ = ["AssemblyHeightsRequest", "create_assembly_heights_router"]
