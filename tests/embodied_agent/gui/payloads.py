# SPDX-License-Identifier: Apache-2.0
"""gui 测试请求体单一事实来源（issue #595 试点）。

本模块是 GUI REST 测试请求体的单一事实来源：每个端点族一个工厂函数
（`f(...核心语义参数..., **overrides)` 返回 dict），测试不再手写请求体 dict。
工厂实例化对应生产 Pydantic 模型并 `model_dump()`——字段名与字段默认值由生产
模型单点拥有（后端改字段名/改默认值只动模型，测试零改动）；`overrides`
覆盖/追加个别字段（`{**Model(...).model_dump(), **overrides}`），保持请求语义
逐调用点等价。后端给请求模型加带默认值的新字段时，工厂与既有测试自动跟随，
不必逐调用点补字段。

默认值派生优先级（从生产单点派生，不重写）：
1. 生产 Pydantic 模型字段默认值（经 `model_dump()` 派生，如 package="bridge"、
   translation_step_mm=0.5、confirmations=[]、note=""）；
2. 生产事实常量（航点名引 `robot.waypoint`，主观察位 site_id 引 `agent.observation.sites` 常量）；
3. 必填无语义默认的参数由工厂给代表性默认（如 ip/user/password 用测试假值）。
"""

from __future__ import annotations

from embodied_agent.agent.height.profile import BLOCK_HEIGHT_COLORS
from embodied_agent.agent.observation.sites import SOURCE_MAIN_SITE_ID
from embodied_agent.gui.api.agent import (
    ConfigUpdateRequest,
    TextCommandRequest,
    WaypointClearRequest,
    WaypointCreateRequest,
    WaypointGotoRequest,
    WaypointPinRequest,
)
from embodied_agent.gui.api.assembly_heights import AssemblyHeightsRequest
from embodied_agent.gui.api.calibration import CalibDetectRequest
from embodied_agent.gui.api.eai import EaiBoxEnvUpdateRequest, EaiBoxRequest
from embodied_agent.gui.api.motion import MotionConfigurationRequest
from embodied_agent.gui.api.motion_control import MotionJogRequest, MotionModuleRequest
from embodied_agent.gui.api.observation_sites import AddSubSiteRequest
from embodied_agent.gui.api.placement.correction import (
    PlacementSettingsRequest,
    PlacementStartRequest,
    SampleActivationRequest,
)
from embodied_agent.gui.api.step_payload import StepPayload
from embodied_agent.gui.api.zones import ZoneGotoRequest
from robot_protocol.waypoint_names import SOURCE_AREA_OBS

# 生产事实常量派生（优先级 ②）：主观察点默认取 source_main
_DEFAULT_BASE_SITE: str = SOURCE_MAIN_SITE_ID

# 必填无语义默认的字段（优先级 ③）：EaiBoxRequest.ip/user/password 用测试假值
_FAKE_SSH = {"ip": "1.2.3.4", "user": "u", "password": "p"}


def config_body(**data: object) -> dict:
    """POST /api/config 请求体：ConfigUpdateRequest.data 自由 dict，只单点化外层包裹。"""
    return ConfigUpdateRequest(data=data).model_dump()


def eai_box_env(**data: str) -> dict:
    """POST /api/eai_box/env 请求体：EaiBoxEnvUpdateRequest.data 自由 dict，只单点化外层包裹。"""
    return EaiBoxEnvUpdateRequest(data=data).model_dump()


def waypoint_create(name: str, **overrides: object) -> dict:
    """POST /api/waypoints/create 请求体（note 缺省派生模型默认 ""）。"""
    return {**WaypointCreateRequest(name=name).model_dump(), **overrides}


def waypoint_pin(name: str, pinned: bool, **overrides: object) -> dict:
    """POST /api/waypoints/pin 请求体。"""
    return {**WaypointPinRequest(name=name, pinned=pinned).model_dump(), **overrides}


def waypoint_clear(name: str, **overrides: object) -> dict:
    """POST /api/waypoints/clear 请求体。"""
    return {**WaypointClearRequest(name=name).model_dump(), **overrides}


def waypoint_goto(name: str, **overrides: object) -> dict:
    """POST /api/waypoints/goto 请求体。"""
    return {**WaypointGotoRequest(name=name).model_dump(), **overrides}


def text_command(text: str, **overrides: object) -> dict:
    """POST /api/text_command 请求体。"""
    return {**TextCommandRequest(text=text).model_dump(), **overrides}


def sub_site(site_id: str = _DEFAULT_BASE_SITE, **overrides: object) -> dict:
    """POST /api/observation-sites/sub 请求体（site_id 默认引 source_main 常量）。"""
    return {**AddSubSiteRequest(site_id=site_id).model_dump(), **overrides}


def zone_goto(key: str = SOURCE_AREA_OBS, **overrides: object) -> dict:
    """POST /api/zones/save|goto 请求体（key 默认引 SOURCE_AREA_OBS）。"""
    return {**ZoneGotoRequest(key=key).model_dump(), **overrides}


def calib_detect(
    color: str,
    waypoint: str | None = None,
    zone: str | None = None,
    **overrides: object,
) -> dict:
    """POST /api/calibration/detect 请求体。

    模型正统为 waypoint 形式（CalibDetectRequest.waypoint）；现存走 zone 兼容
    路径的测试经 zone 入参保持，行为语义不变。未传的 waypoint/zone 以模型默认
    None 落体，路由按模型既有逻辑解析。
    """
    return {**CalibDetectRequest(color=color, waypoint=waypoint, zone=zone).model_dump(), **overrides}


def eai_box_request(
    ip: str = _FAKE_SSH["ip"],
    user: str = _FAKE_SSH["user"],
    password: str = _FAKE_SSH["password"],
    **overrides: object,
) -> dict:
    """POST /api/eai_box/{status|start|stop|test} 请求体。

    package/force_models 走生产模型默认；ip/user/password 用测试假值。
    """
    return {**EaiBoxRequest(ip=ip, user=user, password=password).model_dump(), **overrides}


def placement_start(block_color: str, tray_color: str, scene_confirmed: bool, **overrides: object) -> dict:
    """POST /api/placement-correction/session/start 请求体。"""
    return {
        **PlacementStartRequest(
            block_color=block_color,
            tray_color=tray_color,
            scene_confirmed=scene_confirmed,
        ).model_dump(),
        **overrides,
    }


def sample_activation(active: bool, **overrides: object) -> dict:
    """POST /api/placement-correction/samples/{id}/activation 请求体。"""
    return {**SampleActivationRequest(active=active).model_dump(), **overrides}


def placement_settings(approach_margin_mm: float, **overrides: object) -> dict:
    """PUT /api/placement-correction/settings 请求体。"""
    return {**PlacementSettingsRequest(approach_margin_mm=approach_margin_mm).model_dump(), **overrides}


def motion_configuration(
    expected_revision: int,
    assignments: dict[str, str],
    confirmations: list[dict] | None = None,
    **overrides: object,
) -> dict:
    """PUT /api/motion/configuration 请求体（confirmations 缺省派生模型默认 []）。"""
    kwargs: dict = {"expected_revision": expected_revision, "assignments": assignments}
    if confirmations is not None:
        kwargs["confirmations"] = confirmations
    return {**MotionConfigurationRequest(**kwargs).model_dump(), **overrides}


def motion_module(module: str, force: bool = False, **overrides: object) -> dict:
    """POST /api/motion/activate|deactivate 请求体（issue #667 期 4a；force 派生模型默认 False）。"""
    return {**MotionModuleRequest(module=module, force=force).model_dump(), **overrides}


def motion_jog(module: str, axis: str, direction: int, **overrides: object) -> dict:
    """POST /api/motion/jog 请求体（步长派生模型默认：平移 10mm / 旋转 5°）。"""
    return {**MotionJogRequest(module=module, axis=axis, direction=direction).model_dump(), **overrides}


def step_payload(**fields: object) -> dict:
    """POST .../step/{step_id}/prepare|confirm 请求体（issue #704：四会话通用步骤载荷）。

    步骤语义字段（side/action/index）全可选，按调用点显式给；缺省产出空载荷
    （等价无 body 的确认语义）。
    """
    return StepPayload(**fields).model_dump(exclude_none=True)


def assembly_heights(
    expected_revision: int = 1,
    heights_mm: dict[str, float | None] | None = None,
    **overrides: object,
) -> dict:
    """PUT /api/assembly/heights 请求体（#1364）：完整九色，缺失键按未填写 null。

    ``heights_mm`` 给部分颜色即自动补齐完整九键（如 ``{"RED": 30.5}`` 其余为
    null）；要制造「缺色」非法载荷时用 ``heights_mm={}`` + overrides 显式覆盖。
    """
    full = {color: None for color in BLOCK_HEIGHT_COLORS}
    if heights_mm is not None:
        full.update(heights_mm)
    return {**AssemblyHeightsRequest(expected_revision=expected_revision, heights_mm=full).model_dump(), **overrides}
