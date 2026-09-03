# SPDX-License-Identifier: Apache-2.0
"""MVS SDK 采图适配器 L0/L1 测试；fake 只替代厂商 SDK I/O。"""

from __future__ import annotations

import ctypes
import threading
from pathlib import Path

import pytest

from embodied_agent import logging_utils
from embodied_agent.vision.mvs import (
    MvsCaptureError,
    MvsDevice,
    MvsDeviceSelectionError,
    MvsError,
    MvsFrameSource,
    MvsSdkDriver,
    choose_mvs_device,
)


class _FakeDriver:
    def __init__(self, *, fail_capture: bool = False, open_error: MvsError | None = None) -> None:
        self.fail_capture = fail_capture
        self.open_error = open_error
        self.connected = False
        self.open_calls = 0
        self.close_calls = 0
        self.capture_thread_ids: list[int] = []
        self.capture_timeouts: list[int] = []

    def open(self) -> None:
        if self.open_error is not None:
            raise self.open_error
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


@pytest.mark.asyncio
async def test_probe_failure_returns_false_and_logs_reason(tmp_path: Path) -> None:
    class _RecordingSink:
        def __init__(self) -> None:
            self.events: list[tuple[str, str, str, str]] = []

        def log(self, module: str, action: str, data: str, level: str = "info") -> None:
            self.events.append((module, action, data, level))

    sink = _RecordingSink()
    logging_utils.set_default_sink(sink)
    try:
        source = MvsFrameSource(
            image_dir=tmp_path,
            driver=_FakeDriver(open_error=MvsDeviceSelectionError("发现 2 台 MVS GigE 相机，请配置序列号或 IP")),
        )

        assert await source.probe() is False
    finally:
        logging_utils.set_default_sink(None)

    assert any(action == "mvs_probe_failed" and "2 台" in data for _, action, data, _ in sink.events)


# ─── 厂商 SDK ctypes 边界替身（只伪造 I/O，结构体与调用序列走生产代码路径）───


class _FakeGigEInfo(ctypes.Structure):
    _fields_ = [
        ("chModelName", ctypes.c_ubyte * 32),
        ("chSerialNumber", ctypes.c_ubyte * 16),
        ("nCurrentIp", ctypes.c_uint),
    ]


class _FakeSpecialInfo(ctypes.Union):
    _fields_ = [("stGigEInfo", _FakeGigEInfo)]


class _FakeDeviceInfo(ctypes.Structure):
    _fields_ = [("SpecialInfo", _FakeSpecialInfo)]


class _FakeSdk:
    """记录调用序列的最小厂商 SDK 替身；connected 由测试翻转以模拟断线。

    接口形状对齐生产调用点：``MvCamera`` 既被 ``sdk.MvCamera.MV_CC_Initialize()``
    类级调用也被 ``sdk.MvCamera()`` 无参实例化；``MV_CC_DEVICE_INFO_LIST()`` 为
    模块级可调用，返回已填充的设备列表。
    """

    MV_GIGE_DEVICE = 0x01000000
    MV_ACCESS_Exclusive = 1
    MV_TRIGGER_MODE_ON = 1
    MV_TRIGGER_SOURCE_SOFTWARE = 7
    MV_CC_DEVICE_INFO = _FakeDeviceInfo

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.connected = True
        self._device: _FakeDeviceInfo | None = None
        sdk = self

        class _MvCamera:
            def MV_CC_CreateHandle(self, native) -> int:  # noqa: N802
                sdk.calls.append("create_handle")
                return 0

            def MV_CC_OpenDevice(self, access, reserved) -> int:  # noqa: N802
                sdk.calls.append("open_device")
                return 0

            def MV_CC_GetOptimalPacketSize(self) -> int:  # noqa: N802
                return 9000

            def MV_CC_SetIntValue(self, key, value) -> int:  # noqa: N802
                return 0

            def MV_CC_SetEnumValue(self, key, value) -> int:  # noqa: N802
                return 0

            def MV_CC_StartGrabbing(self) -> int:  # noqa: N802
                sdk.calls.append("start_grabbing")
                return 0

            def MV_CC_StopGrabbing(self) -> int:  # noqa: N802
                sdk.calls.append("stop_grabbing")
                return 0

            def MV_CC_CloseDevice(self) -> int:  # noqa: N802
                sdk.calls.append("close_device")
                return 0

            def MV_CC_DestroyHandle(self) -> int:  # noqa: N802
                sdk.calls.append("destroy_handle")
                return 0

            def MV_CC_IsDeviceConnected(self) -> int:  # noqa: N802
                return 1 if sdk.connected else 0

        class MvCamera(_MvCamera):
            @staticmethod
            def MV_CC_Initialize() -> int:  # noqa: N802
                return 0

            @staticmethod
            def MV_CC_Finalize() -> int:  # noqa: N802
                return 0

            @staticmethod
            def MV_CC_EnumDevices(layer, device_list) -> int:  # noqa: N802
                return 0

        self.MvCamera = MvCamera

    def make_device(self, ip: int = 0xC0A82321) -> None:
        self._device = _FakeDeviceInfo()
        self._device.SpecialInfo.stGigEInfo.chSerialNumber[:1] = b"A"
        self._device.SpecialInfo.stGigEInfo.nCurrentIp = ip

    def MV_CC_DEVICE_INFO_LIST(self) -> object:  # noqa: N802
        class _DeviceInfoList:
            def __init__(self) -> None:
                self.nDeviceNum = 0
                self.pDeviceInfo: list[ctypes.POINTER(_FakeDeviceInfo)] = []

        listing = _DeviceInfoList()
        if self._device is not None:
            listing.nDeviceNum = 1
            listing.pDeviceInfo = [ctypes.pointer(self._device)]
        return listing


def test_reopen_releases_stale_session_before_reconnect(monkeypatch) -> None:
    sdk = _FakeSdk()
    sdk.make_device()
    monkeypatch.setattr("embodied_agent.vision.mvs.load_mvs_sdk", lambda python_path="": sdk)
    driver = MvsSdkDriver()

    driver.open()
    assert driver.is_connected()
    assert sdk.calls == ["create_handle", "open_device", "start_grabbing"]

    sdk.connected = False  # 相机断线：IsDeviceConnected 返回 0
    driver.open()
    sdk.connected = True  # 相机恢复可达，验证重连后连接状态有效

    assert sdk.calls.index("destroy_handle") < sdk.calls.index("create_handle", 1)
    assert sdk.calls.index("close_device") < sdk.calls.index("create_handle", 1)
    assert sdk.calls.count("create_handle") == 2
    assert sdk.calls.count("open_device") == 2
    assert driver.is_connected()
