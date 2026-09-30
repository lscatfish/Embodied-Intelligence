# SPDX-License-Identifier: Apache-2.0
"""MVS SDK 采图适配器 L0/L1 测试；fake 只替代厂商 SDK I/O。"""

from __future__ import annotations

import ctypes
import threading
from pathlib import Path

import pytest

from embodied_agent import logging_utils
from embodied_agent.vision.imaging_basis import ImagingBasis, ImagingBasisStore  # noqa: E402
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
        self.converge_calls = 0
        self.call_order: list[str] = []
        self.applied_basis: list = []
        self.auto_locked = False
        self.auto_restored = False

    def open(self) -> None:
        if self.open_error is not None:
            raise self.open_error
        if self.connected:
            return
        self.open_calls += 1
        self.connected = True

    def is_connected(self) -> bool:
        return self.connected

    def converge(self) -> None:
        self.converge_calls += 1
        self.call_order.append("converge")

    def lock_auto_basis(self) -> None:
        self.call_order.append("lock_auto")
        self.auto_locked = True

    def read_imaging_basis(self):
        self.call_order.append("read_basis")
        return ImagingBasis.capture(exposure_us=8000.0, gain_db=3.5, white_balance={"Red": 12, "Green": 34, "Blue": 56})

    def apply_imaging_basis(self, basis) -> None:
        self.applied_basis.append(basis)

    def restore_auto_basis(self) -> None:
        self.auto_restored = True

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
def _basis_store(tmp_path: Path) -> ImagingBasisStore:
    return ImagingBasisStore(tmp_path / "imaging_basis.json")


@pytest.mark.asyncio
async def test_capture_calibrates_basis_after_converge(tmp_path: Path) -> None:
    """现场标定：先收敛再读回、落盘、立即锁定（读回不能在收敛前，否则锁到中间态）。"""
    driver = _FakeDriver()
    store = _basis_store(tmp_path)
    source = MvsFrameSource(image_dir=tmp_path, driver=driver, basis_store=store)

    basis = await source.capture_imaging_basis()

    # 冻结必须在读回之前：白平衡自动运行时 BalanceRatio 子树不可访问（实机 0x80000106）
    assert driver.call_order == ["converge", "lock_auto", "read_basis"]
    assert basis.exposure_us == 8000.0
    assert store.load() == basis  # 落盘可复用
    assert driver.applied_basis == [basis]  # 标定完立即锁定


@pytest.mark.asyncio
async def test_locked_basis_skips_converge_and_is_reapplied_on_connect(tmp_path: Path) -> None:
    """已有基准档案：取图不再收敛（固定值即准则），但连接建立后必须重新套用
    （重开会丢相机侧设参）。"""
    driver = _FakeDriver()
    store = _basis_store(tmp_path)
    store.save(
        ImagingBasis.capture(exposure_us=8000.0, gain_db=3.5, white_balance={"Red": 12, "Green": 34, "Blue": 56})
    )
    source = MvsFrameSource(image_dir=tmp_path, driver=driver, basis_store=store)

    await source.capture()

    assert driver.converge_calls == 0
    assert [b.exposure_us for b in driver.applied_basis] == [8000.0]


@pytest.mark.asyncio
async def test_clear_basis_returns_to_auto_mode(tmp_path: Path) -> None:
    """删除基准档案：文件消失 + 已连接的相机立即解锁定回自动档（否则本次会话仍按
    锁死值拍照）。"""
    driver = _FakeDriver()
    store = _basis_store(tmp_path)
    store.save(
        ImagingBasis.capture(exposure_us=8000.0, gain_db=3.5, white_balance={"Red": 12, "Green": 34, "Blue": 56})
    )
    source = MvsFrameSource(image_dir=tmp_path, driver=driver, basis_store=store)
    await source.capture()  # 相机已连接

    removed = await source.clear_imaging_basis()

    assert removed is True
    assert store.load() is None
    assert driver.auto_restored is True


@pytest.mark.asyncio
async def test_capture_runs_off_event_loop_and_atomically_publishes_jpeg(tmp_path: Path) -> None:
    driver = _FakeDriver()
    source = MvsFrameSource(image_dir=tmp_path, timeout_ms=1234, driver=driver, basis_store=_basis_store(tmp_path))
    event_loop_thread = threading.get_ident()

    image_path = Path(await source.capture())

    assert image_path.parent == tmp_path
    assert image_path.name.startswith("00_")
    assert image_path.suffix == ".jpeg"
    assert image_path.read_bytes() == b"fake-jpeg"
    assert driver.open_calls == 1
    assert driver.converge_calls == 1  # 真帧前先让成像基准在当前场景收敛
    assert driver.capture_timeouts == [1234]
    assert driver.capture_thread_ids != [event_loop_thread]
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_failed_capture_removes_temporary_file(tmp_path: Path) -> None:
    source = MvsFrameSource(
        image_dir=tmp_path, driver=_FakeDriver(fail_capture=True), basis_store=_basis_store(tmp_path)
    )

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


class _FakeFloatValue(ctypes.Structure):
    """MVCC_FLOATVALUE 替身：fCurValue 由测试注入。"""

    _fields_ = [("fCurValue", ctypes.c_float), ("fMax", ctypes.c_float), ("fMin", ctypes.c_float)]


class _FakeIntValue(ctypes.Structure):
    """MVCC_INTVALUE 替身。"""

    _fields_ = [("nCurValue", ctypes.c_ulong), ("nMax", ctypes.c_ulong), ("nMin", ctypes.c_ulong)]


class _FakeFrameOut(ctypes.Structure):
    """MV_FRAME_OUT 最小替身：预热只读 pBufAddr 判「拿到帧」。"""

    _fields_ = [("pBufAddr", ctypes.c_void_p), ("stFrameInfo", ctypes.c_byte * 64)]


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
    # 自动模式枚举取厂商 SDK 实际值（#1925）：三节点序号不一致——曝光/增益为
    # OFF=0/ONCE=1/CONTINUOUS=2，白平衡为 OFF=0/CONTINUOUS=1/ONCE=2
    MV_EXPOSURE_AUTO_MODE_OFF = 0
    MV_EXPOSURE_AUTO_MODE_ONCE = 1
    MV_EXPOSURE_AUTO_MODE_CONTINUOUS = 2
    MV_GAIN_MODE_OFF = 0
    MV_GAIN_MODE_ONCE = 1
    MV_GAIN_MODE_CONTINUOUS = 2
    MV_BALANCEWHITE_AUTO_OFF = 0
    MV_BALANCEWHITE_AUTO_CONTINUOUS = 1
    MV_BALANCEWHITE_AUTO_ONCE = 2
    MVCC_FLOATVALUE = _FakeFloatValue
    MVCC_INTVALUE = _FakeIntValue
    MV_FRAME_OUT = _FakeFrameOut
    MV_CC_DEVICE_INFO = _FakeDeviceInfo

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.enum_settings: dict[str, int] = {}
        self.warmup_frames = 0
        self.order: list[str] = []
        self.selector: str | None = None
        self.float_writes: dict[str, float] = {}
        self.int_writes: dict[tuple[str, str | None], int] = {}
        self.read_floats = {"ExposureTime": 8000.0, "Gain": 3.5}
        # 收敛脚本：每取一帧弹出一个 (ExposureTime, Gain)；空则沿用 read_floats
        self.exposure_script: list[tuple[float, float]] = []
        self.read_ints = {
            ("BalanceRatio", "Red"): 1500,
            ("BalanceRatio", "Green"): 1024,
            ("BalanceRatio", "Blue"): 1800,
        }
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

            def MV_CC_SetEnumValue(self, key, value) -> int:  # noqa: N802
                sdk.enum_settings[key] = value
                sdk.order.append(f"enum:{key}={value}")
                return 0

            def MV_CC_SetEnumValueByString(self, key, value) -> int:  # noqa: N802
                if key == "BalanceRatioSelector":
                    sdk.selector = value
                sdk.order.append(f"select:{value}")
                return 0

            def MV_CC_GetFloatValue(self, key, st_value) -> int:  # noqa: N802
                st_value.fCurValue = sdk.read_floats[key]
                return 0

            def MV_CC_SetFloatValue(self, key, value) -> int:  # noqa: N802
                sdk.float_writes[key] = value
                sdk.order.append(f"float:{key}")
                return 0

            def MV_CC_GetIntValue(self, key, st_value) -> int:  # noqa: N802
                st_value.nCurValue = sdk.read_ints[(key, sdk.selector)]
                return 0

            def MV_CC_SetIntValue(self, key, value) -> int:  # noqa: N802
                sdk.int_writes[(key, sdk.selector)] = value
                sdk.order.append(f"int:{key}@{sdk.selector}")
                return 0

            def MV_CC_SetCommandValue(self, key) -> int:  # noqa: N802
                return 0

            def MV_CC_GetImageBuffer(self, frame, timeout) -> int:  # noqa: N802
                frame.pBufAddr = 1  # 非空句柄：收敛只关心「拿到帧」
                sdk.warmup_frames += 1
                if sdk.exposure_script:
                    exposure, gain = sdk.exposure_script.pop(0)
                    sdk.read_floats["ExposureTime"] = exposure
                    sdk.read_floats["Gain"] = gain
                return 0

            def MV_CC_FreeImageBuffer(self, frame) -> int:  # noqa: N802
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


def test_auto_basis_defaults_to_continuous(monkeypatch) -> None:
    """自动档模式取各节点自己的「连续」常量（#1925）：三节点枚举序号不一致，
    共用一个字面量会让白平衡落成「单次」、与曝光/增益不一致。"""
    sdk = _FakeSdk()
    sdk.make_device()
    monkeypatch.setattr("embodied_agent.vision.mvs.load_mvs_sdk", lambda python_path="": sdk)

    MvsSdkDriver().open()

    assert sdk.enum_settings["ExposureAuto"] == sdk.MV_EXPOSURE_AUTO_MODE_CONTINUOUS
    assert sdk.enum_settings["GainAuto"] == sdk.MV_GAIN_MODE_CONTINUOUS
    assert sdk.enum_settings["BalanceWhiteAuto"] == sdk.MV_BALANCEWHITE_AUTO_CONTINUOUS


def _open_driver(monkeypatch) -> tuple[_FakeSdk, MvsSdkDriver]:
    sdk = _FakeSdk()
    sdk.make_device()
    monkeypatch.setattr("embodied_agent.vision.mvs.load_mvs_sdk", lambda python_path="": sdk)
    driver = MvsSdkDriver()
    driver.open()
    return sdk, driver


def test_read_imaging_basis_reads_each_wb_channel(monkeypatch) -> None:
    """读回成像基准：曝光/增益取 float 节点，白平衡按分量符号名逐通道读。"""
    sdk, driver = _open_driver(monkeypatch)

    basis = driver.read_imaging_basis()

    assert basis.exposure_us == 8000.0
    assert basis.gain_db == 3.5
    assert basis.white_balance == {"Red": 1500, "Green": 1024, "Blue": 1800}
    assert [entry for entry in sdk.order if entry.startswith("select:")][-3:] == [
        "select:Red",
        "select:Green",
        "select:Blue",
    ]


def test_lock_auto_basis_turns_three_autos_off(monkeypatch) -> None:
    """冻结：三档自动关掉，让刚收敛的值停在原地（读回前置条件）。"""
    sdk, driver = _open_driver(monkeypatch)

    driver.lock_auto_basis()

    assert sdk.enum_settings["ExposureAuto"] == sdk.MV_EXPOSURE_AUTO_MODE_OFF
    assert sdk.enum_settings["GainAuto"] == sdk.MV_GAIN_MODE_OFF
    assert sdk.enum_settings["BalanceWhiteAuto"] == sdk.MV_BALANCEWHITE_AUTO_OFF


def test_apply_imaging_basis_locks_auto_before_writing(monkeypatch) -> None:
    """锁定顺序：先关三个自动档再写值（自动档开着时手动值会被覆盖），白平衡逐通道写。"""
    sdk, driver = _open_driver(monkeypatch)
    basis = driver.read_imaging_basis()

    driver.apply_imaging_basis(basis)

    assert sdk.enum_settings["ExposureAuto"] == sdk.MV_EXPOSURE_AUTO_MODE_OFF
    assert sdk.enum_settings["GainAuto"] == sdk.MV_GAIN_MODE_OFF
    assert sdk.enum_settings["BalanceWhiteAuto"] == sdk.MV_BALANCEWHITE_AUTO_OFF
    assert sdk.float_writes == {"ExposureTime": 8000.0, "Gain": 3.5}
    assert sdk.int_writes[("BalanceRatio", "Red")] == 1500
    assert sdk.int_writes[("BalanceRatio", "Blue")] == 1800
    assert sdk.order.index("enum:BalanceWhiteAuto=0") < sdk.order.index("float:ExposureTime")
    assert sdk.order.index("enum:BalanceWhiteAuto=0") < sdk.order.index("int:BalanceRatio@Red")


def test_restore_auto_basis_returns_to_continuous(monkeypatch) -> None:
    """删除基准档案后回自动档：三档重新取连续常量。"""
    sdk, driver = _open_driver(monkeypatch)
    driver.apply_imaging_basis(driver.read_imaging_basis())

    driver.restore_auto_basis()

    assert sdk.enum_settings["ExposureAuto"] == sdk.MV_EXPOSURE_AUTO_MODE_CONTINUOUS
    assert sdk.enum_settings["BalanceWhiteAuto"] == sdk.MV_BALANCEWHITE_AUTO_CONTINUOUS


def test_converge_discards_until_exposure_stops_moving(monkeypatch) -> None:
    """收敛判据是闭环的（#1925）：丢帧直到自动档输出不再变化。

    固定帧数等收敛是错的——实机 22:17 从锁定态切回自动档后按固定 6 帧冻结，冻在
    中途值 3632µs（正确 17183µs），画面暗 4 倍。脚本：321→642→1284→17183（爬升）
    →17183→17183（连续两次不动即返回），共丢 6 帧。"""
    sdk, driver = _open_driver(monkeypatch)
    script = [(321.0, 0.0), (642.0, 0.0), (1284.0, 0.0), (17183.0, 0.0), (17183.0, 0.0)]
    sdk.exposure_script = list(script)
    sdk.read_floats["ExposureTime"] = 160.0  # 起始（相当于相机自动档默认起步值）

    driver.converge()

    # 4 帧爬升 + 2 帧确认不动 = 6；收敛帧全部丢弃、不进生产图
    assert sdk.warmup_frames == len(script) + 1
    assert sdk.read_floats["ExposureTime"] == 17183.0  # 停在收敛值，不是中途值


def test_converge_raises_when_never_settles(monkeypatch) -> None:
    """上限帧数内不收敛即抛：不静默取一张没收敛的图（现场光照不稳要看得见）。"""
    sdk, driver = _open_driver(monkeypatch)
    # 每帧都在动：曝光按 1.5 倍持续增长，永远达不到 2% 以内
    # CONVERGE_MAX_FRAMES=40 为生产私有上限，测试侧用带注释字面量（不锁私有名）
    converge_max_frames = 40
    sdk.exposure_script = [(1000.0 * (1.5**i), 0.0) for i in range(converge_max_frames + 1)]

    with pytest.raises(MvsError, match="未收敛"):
        driver.converge()

    assert sdk.warmup_frames == converge_max_frames


def test_open_does_not_lock_imaging_basis(monkeypatch) -> None:
    """开机不锁基准：相机开机时不一定对着台面，源区/板区/补充机位光照也不同——
    锁在开机那一刻的场景值，对后续机位是错的。故 open 只开流不产帧。"""
    sdk = _FakeSdk()
    sdk.make_device()
    monkeypatch.setattr("embodied_agent.vision.mvs.load_mvs_sdk", lambda python_path="": sdk)

    MvsSdkDriver().open()

    assert sdk.warmup_frames == 0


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
