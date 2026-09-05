# SPDX-License-Identifier: Apache-2.0
"""GUI REST 路由聚合模块。"""

from __future__ import annotations

from fastapi import APIRouter

from embodied_agent.agent.height.profile import ManualHeightProfileStore
from embodied_agent.camera.store import CameraModelStore
from embodied_agent.config import AppConfig
from embodied_agent.gui.api.agent import create_agent_router
from embodied_agent.gui.api.assembly_heights import create_assembly_heights_router
from embodied_agent.gui.api.calibration import create_calibration_router
from embodied_agent.gui.api.color_calibration import create_color_calibration_router
from embodied_agent.gui.api.eai import create_eai_router
from embodied_agent.gui.api.eai import ssh as _default_ssh
from embodied_agent.gui.api.homography import create_calibration_session_services, create_homography_router
from embodied_agent.gui.api.media import create_media_router
from embodied_agent.gui.api.motion import create_motion_router
from embodied_agent.gui.api.motion_control import create_motion_control_router
from embodied_agent.gui.api.observation_sites import create_observation_sites_router
from embodied_agent.gui.api.placement.compensation import create_placement_compensation_router
from embodied_agent.gui.api.placement.correction import create_placement_correction_router
from embodied_agent.gui.api.speech import box_health as _default_box_health
from embodied_agent.gui.api.speech import create_speech_router
from embodied_agent.gui.api.tool import create_tool_router
from embodied_agent.gui.api.tray_profile import create_tray_profile_router
from embodied_agent.gui.api.verticality import create_verticality_router
from embodied_agent.gui.api.zones import create_zone_router
from embodied_agent.gui.server import GuiServer


def create_router(
    gui: GuiServer,
    config: AppConfig,
    calibration=None,
    *,
    camera_model_store: CameraModelStore,
    robot=None,
    image_dir: str | None = None,
    detection=None,
    motion=None,
    placement_correction=None,
    placement_compensation=None,
    verticality=None,
    tool_calibration=None,
    box_health=None,
    ssh=None,
    height_store: ManualHeightProfileStore | None = None,
    tray_profile=None,
) -> APIRouter:
    """创建完整 REST 路由；公开 interface 与拆分前保持一致。

    camera_model_store（issue #401/#590 实例归一）：必填注入——生产 cli 传组合根
    唯一实例，测试传临时路径实例；路由层一律不自建 store。
    box_health / ssh（issue #789）：可覆写的 I/O callable——缺省取生产默认实现
    （api/speech.py::box_health、api/eai.py::ssh），生产 cli.py 显式装配，测试注入
    fake 隔离网络（取代模块级 patch seam）。
    """
    if box_health is None:
        box_health = _default_box_health
    if ssh is None:
        ssh = _default_ssh
    if detection is None:
        from embodied_agent.vision.opencv.detection_service import DetectionService

        detection = DetectionService()

    router = APIRouter(prefix="/api")
    router.include_router(create_agent_router(gui, config))
    # 标定会话服务组合根创建（issue #667 期 4b）：homography 路由与统一运动控制端点
    # （会话模块 jog dispatch）共享同两个服务实例——同一功能一处实现
    sweep_service, plane_service = create_calibration_session_services(
        gui,
        config,
        camera_model_store=camera_model_store,
        robot=robot,
        detection=detection,
        motion=motion,
    )
    # homography/plane/tool 僵持自动释放判据（issue #667 期 4c）：三会话的 hub 激活在
    # 路由层（start/cancel/发布释放），判活挂服务会话视图 active 投影——会话活跃
    # 期间 probe 恒 True，启动窗口（activate → 服务 start 建会话）由 hub 宽限覆盖
    gui.motion_hub.register_liveness("homography", lambda: bool(sweep_service.session_view().get("active")))
    gui.motion_hub.register_liveness("plane", lambda: bool(plane_service.session_view().get("active")))
    if tool_calibration is not None:
        gui.motion_hub.register_liveness("tool", tool_calibration.is_active)
    # 统一运动控制（issue #667 期 4 终态）：模块激活互斥与统一点动，与运动配置路由同前缀共存
    router.include_router(
        create_motion_control_router(
            gui,
            motion=motion,
            plane_service=plane_service,
            placement_service=placement_correction,
            verticality_service=verticality,
            tool_service=tool_calibration,
        )
    )
    router.include_router(create_speech_router(gui, box_health=box_health))
    router.include_router(create_media_router(gui, config))
    router.include_router(create_eai_router(gui, ssh=ssh))
    router.include_router(create_zone_router(gui, config, camera_model_store=camera_model_store))
    router.include_router(create_observation_sites_router(gui))
    if motion is not None and robot is not None:
        router.include_router(create_motion_router(motion, robot))
    router.include_router(create_calibration_router(gui, calibration))
    router.include_router(
        create_homography_router(
            gui,
            config,
            camera_model_store=camera_model_store,
            sweep_service=sweep_service,
            plane_service=plane_service,
        )
    )
    router.include_router(create_color_calibration_router(gui, detection, image_dir))
    if placement_correction is not None:
        router.include_router(create_placement_correction_router(placement_correction))
    if placement_compensation is not None:
        router.include_router(create_placement_compensation_router(placement_compensation))
    if verticality is not None:
        router.include_router(create_verticality_router(verticality))
    if tool_calibration is not None:
        router.include_router(create_tool_router(gui, tool_calibration))
    # 人工高度档案（#1364 组合根收敛）：store 为组合根唯一实例，与
    # BlockHeightService 共享——路由层不自建存储、不各自读盘缓存
    if height_store is not None:
        router.include_router(create_assembly_heights_router(height_store))
    # 静态托盘构型档案受控建档（#1401）：服务为组合根唯一实例（builder+store
    # 注入），仅在组合根装配时注册；只读静态档案消费方 = agent bootstrap_tray
    if tray_profile is not None:
        router.include_router(create_tray_profile_router(tray_profile))
    return router
