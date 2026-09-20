# SPDX-License-Identifier: Apache-2.0
"""标定会话通用步骤端点的载荷模型与校验（issue #704 子项 2）。

四会话（homography/plane/verticality/tool）的 ``step/{step_id}/prepare|confirm``
共用同一载荷面：步骤语义字段（``side`` 双触侧 / ``action`` 子动作 / ``index`` 点序号）
全部可选（载荷按步骤语义取用，见各会话路由 docstring），类型与词表在类型层拦截。

畸形载荷（未知字段 / 类型不符 / 词表外取值）统一 400——与会话业务错误（词表、
守卫）同层为用户输入错误，不落到服务内部 TypeError 的 500。步骤级语义校验
（如当前步骤不接受某字段）仍在会话服务内。
"""

from __future__ import annotations

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StrictInt, ValidationError


class StepPayload(BaseModel):
    """通用步骤载荷（四会话唯一模型）：步骤语义字段全可选、未知字段拒绝。

    ``index`` 用 StrictInt——不宽松转换（"3"/3.5 直接 400），类型错误在类型层
    显式拒绝而非静默修复（掩盖调用方 bug）。
    """

    model_config = ConfigDict(extra="forbid")

    side: Literal["pos", "neg"] | None = None  # tool tip 双触侧（#735 起归 tool 会话）
    action: Literal["touch", "capture", "grid_sweep"] | None = None  # plane 多点步子动作
    index: StrictInt | None = None  # 扫点/复核点序号（homography sweep/review、plane grid_sweep）
    resume_at_current: bool | None = None  # locate 接管续跑（#1872）：从当前位姿重启粗定位


def validate_step_payload(payload: dict | None) -> StepPayload:
    """原始 dict 载荷 → 类型安全模型；畸形载荷显式 400（issue #704）。"""
    if payload is None:
        return StepPayload()
    try:
        return StepPayload.model_validate(payload)
    except ValidationError as exc:
        errors = "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or '载荷'}: {err['msg']}" for err in exc.errors()
        )
        raise HTTPException(status_code=400, detail=f"步骤载荷不合法: {errors}") from exc


__all__ = ["StepPayload", "validate_step_payload"]
