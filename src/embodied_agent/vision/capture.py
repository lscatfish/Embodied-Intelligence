# SPDX-License-Identifier: Apache-2.0
"""采图接缝：VM 与 MVS SDK 适配器共享的最小接口。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, runtime_checkable

from embodied_agent.config import AppConfig


@runtime_checkable
class FrameSource(Protocol):
    """有生命周期的单帧采集接口。"""

    @property
    def backend_name(self) -> str:
        """供日志与图片展示使用的稳定后端标识。"""
        ...

    @property
    def is_connected(self) -> bool:
        """当前是否持有可用设备连接。"""
        ...

    async def capture(self) -> str:
        """采集并落盘一帧，返回图片路径。"""
        ...

    async def probe(self) -> bool:
        """确认采集设备可用。"""
        ...

    def set_image_dir(self, image_dir: str) -> None:
        """热更新图片落盘目录。"""
        ...

    async def close(self) -> None:
        """释放采集设备及其底层资源。"""
        ...


class VmFrameSource:
    """把既有 VmClient 拍照能力适配到 FrameSource。"""

    backend_name = "vm"

    def __init__(self, client) -> None:
        self._client = client

    @property
    def is_connected(self) -> bool:
        return bool(self._client.is_connected)

    async def capture(self) -> str:
        return await self._client.capture_task_card()

    async def probe(self) -> bool:
        return await self._client.probe()

    def set_image_dir(self, image_dir: str) -> None:
        self._client.set_image_dir(image_dir)

    async def close(self) -> None:
        await self._client.close()


def _create_vm_source(config: AppConfig, vm_client) -> FrameSource:
    if vm_client is None:
        raise ValueError("VM 采图缺少 VmClient")
    return VmFrameSource(vm_client)


def _create_mvs_source(config: AppConfig, vm_client) -> FrameSource:
    if config.vision_backend == "vm":
        raise ValueError("VM 检测必须配合 VM 采图，不能与 MVS SDK 同时独占相机")
    from embodied_agent.vision.mvs import MvsFrameSource

    return MvsFrameSource(
        image_dir=config.image_dir,
        python_path=config.mvs_python_path,
        serial=config.mvs_camera_serial,
        ip=config.mvs_camera_ip,
        timeout_ms=config.mvs_capture_timeout_ms,
    )


FrameSourceFactory = Callable[[AppConfig, object | None], FrameSource]
FRAME_SOURCE_FACTORIES: dict[str, FrameSourceFactory] = {
    "vm": _create_vm_source,
    "mvs": _create_mvs_source,
}


def create_frame_source(config: AppConfig, *, vm_client=None) -> FrameSource:
    """按显式注册表装配采图适配器。"""
    factory = FRAME_SOURCE_FACTORIES[config.vision_capture_backend]
    return factory(config, vm_client)


__all__ = [
    "FRAME_SOURCE_FACTORIES",
    "FrameSource",
    "VmFrameSource",
    "create_frame_source",
]
