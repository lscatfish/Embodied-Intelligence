# SPDX-License-Identifier: Apache-2.0
"""采图接口与 VM 采图适配器 L1 测试。"""

from __future__ import annotations

import inspect

import pytest

from embodied_agent.config import AppConfig
from embodied_agent.vision.capture import FrameSource, VmFrameSource, create_frame_source
from embodied_agent.vision.mvs import MvsFrameSource


class _FakeVmClient:
    def __init__(self) -> None:
        self.is_connected = True
        self.calls: list[object] = []

    async def capture_task_card(self) -> str:
        self.calls.append("capture")
        return "data/images/00_vm.jpeg"

    async def probe(self) -> bool:
        self.calls.append("probe")
        return True

    async def close(self) -> None:
        self.calls.append("close")

    def set_image_dir(self, image_dir: str) -> None:
        self.calls.append(("image_dir", image_dir))


def test_frame_source_protocol_is_runtime_checkable() -> None:
    source = VmFrameSource(_FakeVmClient())

    assert isinstance(source, FrameSource)
    assert inspect.signature(FrameSource.capture) == inspect.signature(VmFrameSource.capture)


@pytest.mark.asyncio
async def test_vm_frame_source_delegates_public_lifecycle() -> None:
    client = _FakeVmClient()
    source = VmFrameSource(client)

    assert source.backend_name == "vm"
    assert source.is_connected is True
    assert await source.capture() == "data/images/00_vm.jpeg"
    assert await source.probe() is True
    source.set_image_dir("other/images")
    await source.close()

    assert client.calls == ["capture", "probe", ("image_dir", "other/images"), "close"]


def test_frame_source_factory_registers_vm_and_mvs(tmp_path) -> None:
    client = _FakeVmClient()
    vm_config = AppConfig(_env_file=None, vision_capture_backend="vm")
    mvs_config = AppConfig(
        _env_file=None,
        vision_capture_backend="mvs",
        image_dir=str(tmp_path),
    )

    assert isinstance(create_frame_source(vm_config, vm_client=client), VmFrameSource)
    assert isinstance(create_frame_source(mvs_config), MvsFrameSource)


def test_vm_capture_rejects_mvs_combination() -> None:
    """VM 采图客户端与 MVS 采图互斥（两程序不得同时独占相机，#1333 采图侧守卫）。"""
    config = AppConfig(_env_file=None, vision_capture_backend="mvs")

    with pytest.raises(ValueError, match="VM 采图与 MVS SDK 互斥"):
        create_frame_source(config, vm_client=_FakeVmClient())
