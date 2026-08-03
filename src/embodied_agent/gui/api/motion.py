"""业务运动档案配置与 Lua 参数只读查询 REST adapter。"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from embodied_agent.motion.configuration import (
    ACTION_CATALOG,
    MotionConfigurationError,
    MotionConfigurationSnapshot,
    OverrideConfirmation,
    OverrideConfirmationRequiredError,
    RevisionConflictError,
)
from embodied_agent.robot.client import RobotCommandError
from embodied_agent.robot.speed import SpeedGear

_ACTION_BY_ID = {action.id: action for action in ACTION_CATALOG}


class OverrideConfirmationRequest(BaseModel):
    action_id: str
    selected_profile: str
    recommended_max: str


class MotionConfigurationRequest(BaseModel):
    expected_revision: int
    assignments: dict[str, str]
    confirmations: list[OverrideConfirmationRequest] = Field(default_factory=list)


def _configuration_view(snapshot: MotionConfigurationSnapshot) -> dict:
    return {
        "revision": snapshot.revision,
        "profiles": [profile.value for profile in SpeedGear],
        "assignments": dict(snapshot.assignments),
        "actions": [
            {
                "id": action.id,
                "flow": action.flow,
                "label": action.label,
                "default_profile": action.default_profile,
                "recommended_max": action.recommended_max,
                "risk_level": action.risk_level,
                "over_recommended": snapshot.is_over_recommended(action.id),
                "override_confirmed": snapshot.is_override_confirmed(action.id),
            }
            for action in ACTION_CATALOG
        ],
    }


def create_motion_router(motion, robot) -> APIRouter:
    """创建运动配置路由；motion 管配置，robot 只负责实时查询 Lua。"""
    router = APIRouter(prefix="/motion")

    @router.get("/configuration")
    def motion_configuration():
        try:
            return _configuration_view(motion.load_configuration())
        except MotionConfigurationError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @router.put("/configuration")
    def save_motion_configuration(req: MotionConfigurationRequest):
        confirmations = tuple(OverrideConfirmation(**item.model_dump()) for item in req.confirmations)
        try:
            snapshot = motion.save_configuration(
                req.assignments,
                expected_revision=req.expected_revision,
                confirmations=confirmations,
            )
        except RevisionConflictError as exc:
            current_revision = motion.load_configuration().revision
            raise HTTPException(
                status_code=409,
                detail={"reason": "revision_conflict", "current_revision": current_revision},
            ) from exc
        except OverrideConfirmationRequiredError as exc:
            risks = [
                {
                    "action_id": action_id,
                    "label": _ACTION_BY_ID[action_id].label,
                    "selected_profile": req.assignments[action_id],
                    "recommended_max": _ACTION_BY_ID[action_id].recommended_max,
                }
                for action_id in exc.action_ids
            ]
            raise HTTPException(
                status_code=409,
                detail={"reason": "override_confirmation_required", "risks": risks},
            ) from exc
        except MotionConfigurationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return _configuration_view(snapshot)

    @router.get("/profiles")
    async def motion_profiles():
        try:
            profiles = await robot.get_motion_profiles()
        except (RobotCommandError, ConnectionError, OSError, TimeoutError):
            return {"available": False, "profiles": [], "message": "无法读取机器人运动档案"}
        return {
            "available": True,
            "profiles": [
                {
                    "id": name,
                    "joint_velocity": parameters.joint_velocity,
                    "joint_acceleration": parameters.joint_acceleration,
                    "end_velocity": parameters.end_velocity,
                    "end_acceleration": parameters.end_acceleration,
                }
                for name, parameters in profiles.items()
            ],
        }

    return router


__all__ = ["create_motion_router"]
