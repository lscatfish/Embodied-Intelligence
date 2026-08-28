# SPDX-License-Identifier: Apache-2.0
"""confirm_placed 空检出双帧确认回归（issue #193）。

放置确认与托盘检测共用的检测器不稳健：单帧漏检会把"放置失败"误判为成功
（带块上移/空中掉落场景的复检盲区）。治理：首帧空检出时重拍一帧复核，
两帧皆空才判成功；首帧即检出（失败路径）不多拍。
"""

from __future__ import annotations

import pytest
from color_testkit import ZH_YELLOW

from embodied_agent.vision.models import VisionObject
from embodied_agent.vision.service import VisionService
from robot_protocol.pose import RobotPose
from robot_protocol.waypoint_names import TARGET_AREA_OBS


class _Vm:
    @property
    def is_connected(self):
        return True


class _ScriptedBackend:
    """按脚本逐帧返回检出数量，记录 detect 调用次数（每次 detect = 一帧）。"""

    def __init__(self, frames: list[int]):
        self._frames = list(frames)
        self.calls = 0

    async def detect(self, color, waypoint, capture_pose, *, plane=None):
        self.calls += 1
        count = self._frames.pop(0) if self._frames else 0
        return [VisionObject(x=0.3, y=0.4, z=0.0, angle=0.0) for _ in range(count)]

    def reload(self):
        pass

    def remove(self):
        pass


def _service(backend) -> VisionService:
    return VisionService(_Vm(), backend)


_POSE = RobotPose(x=0.0, y=0.0, z=0.2, qw=1.0)


@pytest.mark.asyncio
async def test_both_frames_empty_is_placed():
    """两帧皆空 = 放置成功（托盘被遮挡的既有语义不变），且确实拍了复核帧。"""
    backend = _ScriptedBackend([0, 0])
    ok = await _service(backend).confirm_placed(ZH_YELLOW, _POSE, waypoint=TARGET_AREA_OBS)
    assert ok is True
    assert backend.calls == 2


@pytest.mark.asyncio
async def test_single_frame_miss_does_not_fake_success():
    """首帧漏检为空、复核帧检出托盘 = 维持失败结论，不被单帧漏检误判成功。"""
    backend = _ScriptedBackend([0, 1])
    ok = await _service(backend).confirm_placed(ZH_YELLOW, _POSE, waypoint=TARGET_AREA_OBS)
    assert ok is False
    assert backend.calls == 2


@pytest.mark.asyncio
async def test_visible_first_frame_fails_without_extra_capture():
    """首帧即检出托盘（未放上）= 失败，不多拍复核帧（失败路径零额外耗时）。"""
    backend = _ScriptedBackend([1])
    ok = await _service(backend).confirm_placed(ZH_YELLOW, _POSE, waypoint=TARGET_AREA_OBS)
    assert ok is False
    assert backend.calls == 1
