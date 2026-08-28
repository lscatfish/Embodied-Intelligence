# SPDX-License-Identifier: Apache-2.0
"""Debug 路由聚合（/api/debug/*）。

机械臂调试端点统一在此挂载。
所有端点在 Agent 未启动时返回 503。
依赖经组合根（cli.py）窄参数注入（issue #679：debug 不再 import gui）。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import APIRouter

from embodied_agent.config import AppConfig
from embodied_agent.debug.arm_routes import ArmDebugContext, create_arm_router
from embodied_agent.robot.motion_hub import MotionControlHub
from embodied_agent.robot.waypoint import WaypointManager


def create_debug_router(
    config: AppConfig,
    *,
    motion_hub: MotionControlHub,
    waypoints: WaypointManager,
    commit_config: Callable[[dict[str, Any]], Awaitable[Any]],
    context_provider: Callable[[], ArmDebugContext | None],
) -> APIRouter:
    """创建 Debug 路由（仅机械臂手动调试）。

    config：/limits 读写的 AppConfig 活引用；其余窄参数由组合根注入
    （motion_hub：写端点激活闸；waypoints：/save 存点；commit_config：/limits
    配置事务提交；context_provider：请求期惰性取 robot/motion 服务，
    None = Agent 未启动 → 503）。
    """
    router = APIRouter(prefix="/api/debug")
    router.include_router(
        create_arm_router(
            config,
            motion_hub=motion_hub,
            waypoints=waypoints,
            commit_config=commit_config,
            context_provider=context_provider,
        )
    )
    return router
