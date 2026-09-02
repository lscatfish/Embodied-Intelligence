# SPDX-License-Identifier: Apache-2.0
"""MVS SDK 采图适配器 L0/L1 测试；fake 只替代厂商 SDK I/O。"""

from __future__ import annotations

import threading
from pathlib import Path

import pytest

from embodied_agent.vision.mvs import (
    MvsCaptureError,
    MvsDevice,
    MvsDeviceSelectionError,
    MvsFrameSource,
    choose_mvs_device,
)


class _FakeDriver:
    def __init__(self, *, fail_capture: bool = False) -> None:
        self.fail_capture = fail_capture
        self.connected = False
        self.open_calls = 0
        self.close_calls = 0
        self.capture_thread_ids: list[int] = []
        self.capture_timeouts: list[int] = []

    def open(self) -> None:
        if self.connected:
            return
        self.open_calls += 1
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected

    def capture_jpeg(self, path: Path, timeout_ms: int) -> None:
        self.capture_thread_ids.append(threading.get_ident())
        self.capture_timeouts.append(timeout_ms)
        path.write_bytes(b"fake-jpeg")
        if self.fail_capture:
            raise MvsCaptureError("get_frame", 0x80000007)

    def close(self) -> None:
        self.close_calls += 1
        self.connected = False


def _device(index: int, *, serial: str, ip: str) -> MvsDevice:
    return MvsDevice(index=index, model=f"camera-{index}", serial=serial, ip=ip, native=object())


def test_choose_single_device_without_selector() -> None:
    only = _device(0, serial="A", ip="192.168.1.10")

    assert choose_mvs_device([only]) is only


def test_multiple_devices_require_selector() -> None:
    devices = [
        _device(0, serial="A", ip="192.168.1.10"),
        _device(1, serial="B", ip="192.168.1.11"),
    ]

    with pytest.raises(MvsDeviceSelectionError, match="发现 2 台"):
        choose_mvs_device(devices)


def test_selector_must_match_same_device() -> None:
    devices = [
        _device(0, serial="A", ip="192.168.1.10"),
        _device(1, serial="B", ip="192.168.1.11"),
    ]

    assert choose_mvs_device(devices, serial="B").index == 1
    assert choose_mvs_device(devices, ip="192.168.1.10").index == 0
    with pytest.raises(MvsDeviceSelectionError, match="没有同时匹配"):
        choose_mvs_device(devices, serial="A", ip="192.168.1.11")


@pytest.mark.asyncio
async def test_capture_runs_off_event_loop_and_atomically_publishes_jpeg(tmp_path: Path) -> None:
    driver = _FakeDriver()
    source = MvsFrameSource(image_dir=tmp_path, timeout_ms=1234, driver=driver)
    event_loop_thread = threading.get_ident()

    image_path = Path(await source.capture())

    assert image_path.parent == tmp_path
    assert image_path.name.startswith("00_")
    assert image_path.suffix == ".jpeg"
    assert image_path.read_bytes() == b"fake-jpeg"
    assert driver.open_calls == 1
    assert driver.capture_timeouts == [1234]
    assert driver.capture_thread_ids != [event_loop_thread]
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_failed_capture_removes_temporary_file(tmp_path: Path) -> None:
    source = MvsFrameSource(image_dir=tmp_path, driver=_FakeDriver(fail_capture=True))

    with pytest.raises(MvsCaptureError, match="get_frame"):
        await source.capture()

    assert list(tmp_path.iterdir()) == []


@pytest.mark.asyncio
async def test_probe_open_close_and_image_dir_update(tmp_path: Path) -> None:
    driver = _FakeDriver()
    source = MvsFrameSource(image_dir=tmp_path / "old", driver=driver)

    assert await source.probe() is True
    assert source.is_connected is True
    source.set_image_dir(tmp_path / "new")
    image_path = Path(await source.capture())
    await source.close()

    assert image_path.parent == tmp_path / "new"
    assert source.is_connected is False
    assert driver.open_calls == 1
    assert driver.close_calls == 1
