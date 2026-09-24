# SPDX-License-Identifier: Apache-2.0
"""海康 MVS SDK 直连采图适配器。

厂商 Python 封装与动态库从已安装的 MVS SDK 加载，仓库不复制或分发厂商代码。
所有 SDK 调用和文件 I/O 都由 ``asyncio.to_thread`` 移出事件循环。
"""

from __future__ import annotations

import asyncio
import copy
import importlib
import os
import sys
import threading
from ctypes import POINTER, byref, cast, memset, sizeof
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from types import ModuleType
from uuid import uuid4

from embodied_agent.logging_utils import get_logger
from embodied_agent.vision.imaging_basis import WB_CHANNELS, ImagingBasis, ImagingBasisStore


class MvsError(RuntimeError):
    """MVS 采集链统一错误基类。"""


class MvsSdkNotAvailableError(MvsError):
    """本机未找到或无法加载 MVS SDK Python 封装。"""


class MvsDeviceSelectionError(MvsError):
    """枚举结果无法按显式规则唯一选出相机。"""


class MvsCaptureError(MvsError):
    """MVS SDK 操作失败，保留操作名与十六进制错误码。"""

    def __init__(self, operation: str, code: int):
        self.operation = operation
        self.code = int(code) & 0xFFFFFFFF
        super().__init__(f"MVS {operation} 失败（0x{self.code:08x}）")


@dataclass(frozen=True)
class MvsDevice:
    """MVS 枚举出的 GigE 设备描述。"""

    index: int
    model: str
    serial: str
    ip: str
    native: object = field(repr=False, compare=False)


def choose_mvs_device(devices: list[MvsDevice], *, serial: str = "", ip: str = "") -> MvsDevice:
    """按序列号/IP 唯一选择设备；无选择器时仅接受恰好一台。"""
    serial = serial.strip()
    ip = ip.strip()
    if not devices:
        raise MvsDeviceSelectionError("未发现 MVS GigE 相机")

    if not serial and not ip:
        if len(devices) != 1:
            raise MvsDeviceSelectionError(f"发现 {len(devices)} 台 MVS GigE 相机，请配置序列号或 IP")
        return devices[0]

    matches = [device for device in devices if (not serial or device.serial == serial) and (not ip or device.ip == ip)]
    if not matches:
        if serial and ip:
            raise MvsDeviceSelectionError(f"没有同时匹配序列号 {serial} 与 IP {ip} 的 MVS GigE 相机")
        selector = f"序列号 {serial}" if serial else f"IP {ip}"
        raise MvsDeviceSelectionError(f"没有匹配{selector}的 MVS GigE 相机")
    if len(matches) > 1:
        raise MvsDeviceSelectionError("设备选择器匹配到多台 MVS GigE 相机")
    return matches[0]


def _relative_change(previous: tuple[float, float], current: tuple[float, float]) -> float:
    """两组自动档输出的最大相对变化（分母取较大者，避免趋零放大）。"""
    changes = [
        abs(cur - prev) / max(abs(cur), abs(prev), 1e-6) for prev, cur in zip(previous, current, strict=True)
    ]
    return max(changes)

_IMPORT_LOCK = threading.Lock()

# 收敛判据（见 MvsSdkDriver.converge）：自动档每收到一帧就把曝光/增益推进一步，
# 步长随距离缩小。丢帧直到「自动档输出连续若干帧几乎不变」才算收敛——**不能按固定
# 帧数**：实机实证 22:06 收敛在 17183µs（画面亮、灰度 122），而 22:17 从锁定态切回
# 自动档后固定丢 6 帧就冻结，冻在中途值 3632µs（画面暗 4 倍，灰度 31）。
_CONVERGE_TOLERANCE = 0.02  # 相邻两帧曝光/增益相对变化 < 2% 视为不动
_CONVERGE_STABLE_FRAMES = 2  # 连续 N 次不动才算收敛（防单帧偶然）
_CONVERGE_MAX_FRAMES = 40  # 上限：约 40 帧仍不收敛即抛（场景不稳或相机行为异常）
# 收敛帧取图超时：只用于丢弃帧，短超时即可——拿不到即抛，不拖拍照
_CONVERGE_TIMEOUT_MS = 1000

_LOGGER = get_logger("vision")


def resolve_mvs_python_path(configured: str | Path = "") -> Path:
    """解析厂商 ``MvImport`` 目录；空配置时从 MVCAM_COMMON_RUNENV 推导。"""
    if str(configured).strip():
        path = Path(configured).expanduser()
    else:
        runtime = os.environ.get("MVCAM_COMMON_RUNENV", "").strip()
        if not runtime:
            raise MvsSdkNotAvailableError("未配置 MVS_PYTHON_PATH，且环境变量 MVCAM_COMMON_RUNENV 不存在")
        path = Path(runtime) / "Samples" / "Python" / "MvImport"
    path = path.resolve()
    if not (path / "MvCameraControl_class.py").is_file():
        raise MvsSdkNotAvailableError(f"MVS Python 封装目录无效：{path}")
    return path


def load_mvs_sdk(python_path: str | Path = "") -> ModuleType:
    """从 MVS 安装目录加载厂商 Python 封装。"""
    path = resolve_mvs_python_path(python_path)
    with _IMPORT_LOCK:
        path_text = str(path)
        if path_text not in sys.path:
            sys.path.insert(0, path_text)
        importlib.invalidate_caches()
        try:
            module = importlib.import_module("MvCameraControl_class")
        except (ImportError, OSError) as exc:
            raise MvsSdkNotAvailableError(f"无法加载 MVS SDK：{exc}") from exc
    return module


def _decode_chars(value) -> str:
    raw = memoryview(value).tobytes().split(b"\x00", 1)[0]
    for encoding in ("utf-8", "gbk", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _ip_text(value: int) -> str:
    return ".".join(str((value >> shift) & 0xFF) for shift in (24, 16, 8, 0))


def _check(code: int, operation: str) -> None:
    if int(code) != 0:
        raise MvsCaptureError(operation, int(code))


class MvsSdkDriver:
    """MVS SDK 同步驱动：隐藏枚举、独占打开、软触发、取帧与释放顺序。"""

    def __init__(self, *, python_path: str = "", serial: str = "", ip: str = "") -> None:
        self._python_path = python_path
        self._serial = serial
        self._ip = ip
        self._sdk: ModuleType | None = None
        self._camera = None
        self._initialized = False
        self._handle_created = False
        self._opened = False
        self._grabbing = False

    def open(self) -> None:
        if self.is_connected():
            return
        if self._camera is not None or self._initialized:
            # 断线重连：先完整释放旧会话（停流/关设备/毁句柄/Finalize）再重建，
            # 否则旧句柄与设备独占状态泄漏
            self._cleanup(raise_on_error=False)
        sdk = load_mvs_sdk(self._python_path)
        self._sdk = sdk
        try:
            _check(sdk.MvCamera.MV_CC_Initialize(), "initialize")
            self._initialized = True
            devices = self._enumerate_devices(sdk)
            selected = choose_mvs_device(devices, serial=self._serial, ip=self._ip)

            camera = sdk.MvCamera()
            self._camera = camera
            _check(camera.MV_CC_CreateHandle(selected.native), "create_handle")
            self._handle_created = True
            _check(camera.MV_CC_OpenDevice(sdk.MV_ACCESS_Exclusive, 0), "open_device")
            self._opened = True

            packet_size = int(camera.MV_CC_GetOptimalPacketSize())
            if 0 < packet_size < 0x80000000:
                _check(camera.MV_CC_SetIntValue("GevSCPSPacketSize", packet_size), "set_packet_size")

            _check(camera.MV_CC_SetEnumValue("TriggerMode", sdk.MV_TRIGGER_MODE_ON), "set_trigger_mode")
            _check(
                camera.MV_CC_SetEnumValue("TriggerSource", sdk.MV_TRIGGER_SOURCE_SOFTWARE),
                "set_trigger_source",
            )
            self._set_auto_basis_continuous(sdk, camera)
            _check(camera.MV_CC_StartGrabbing(), "start_grabbing")
            self._grabbing = True
        except Exception:
            self._cleanup(raise_on_error=False)
            raise

    def _set_auto_basis_continuous(self, sdk: ModuleType, camera) -> None:
        """成像基准回到**自动档**：三个自动档都取连续自动，配 `converge` 每次取图前
        在本机位场景收敛——源区/板区/补充机位光照本就不同，不把某一处的值锁死。

        必须取 SDK 常量而非字面量（issue #1925）：三节点枚举序号不一致——
        ExposureAuto/GainAuto 为 OFF=0/ONCE=1/CONTINUOUS=2，BalanceWhiteAuto 为
        OFF=0/CONTINUOUS=1/ONCE=2，写死 2 会让白平衡落在「单次」而不是连续。
        设参失败不阻断启动（老固件可能无对应节点），单节点失败跳过——自动档是相机的
        既有默认行为，不是我们额外建立的前提。
        """
        auto_settings = (
            ("ExposureAuto", sdk.MV_EXPOSURE_AUTO_MODE_CONTINUOUS),
            ("GainAuto", sdk.MV_GAIN_MODE_CONTINUOUS),
            ("BalanceWhiteAuto", sdk.MV_BALANCEWHITE_AUTO_CONTINUOUS),
        )
        for key, value in auto_settings:
            try:
                camera.MV_CC_SetEnumValue(key, value)
            except Exception:  # noqa: BLE001 - 单节点失败跳过
                pass

    def restore_auto_basis(self) -> None:
        """解锁定回自动档（删除基准档案时调用）。"""
        sdk = self._sdk
        camera = self._camera
        if sdk is None or camera is None:
            raise MvsError("MVS 相机未初始化")
        self._set_auto_basis_continuous(sdk, camera)

    def _discard_frame(self, sdk: ModuleType, camera) -> None:
        """软件触发取一帧并立即释放（收敛用，不保存）。"""
        _check(camera.MV_CC_SetCommandValue("TriggerSoftware"), "software_trigger")
        frame = sdk.MV_FRAME_OUT()
        memset(byref(frame), 0, sizeof(frame))
        code = int(camera.MV_CC_GetImageBuffer(frame, _CONVERGE_TIMEOUT_MS))
        if code != 0 or not frame.pBufAddr:
            raise MvsCaptureError("get_frame", code)
        _check(camera.MV_CC_FreeImageBuffer(frame), "free_frame")

    def _auto_exposure_signature(self, sdk: ModuleType, camera) -> tuple[float, float]:
        """自动档当前输出（曝光时间 µs、增益 dB）——收敛判据的观测量。

        只读浮点节点，不碰 `BalanceRatio` 子树（白平衡自动运行时那棵子树不可访问，
        见 `lock_auto_basis`；曝光/增益节点本身始终可读）。
        """
        return self._read_float(sdk, camera, "ExposureTime"), self._read_float(sdk, camera, "Gain")

    @staticmethod
    def _read_float(sdk: ModuleType, camera, key: str) -> float:
        value = sdk.MVCC_FLOATVALUE()
        memset(byref(value), 0, sizeof(value))
        _check(camera.MV_CC_GetFloatValue(key, value), f"read_{key}")
        return float(value.fCurValue)

    def converge(self) -> None:
        """取图前让成像基准在**当前场景**收敛：丢帧直到自动档输出不再变化。

        自动曝光/增益/白平衡按「收到帧」逐帧推进，而本驱动是软件触发按需单帧、平时
        不产帧，故不收敛时取到的可能是黑帧或中途态。实机实证：
        - 开机/切回自动档后前 4 张全图灰度 3.8 / 11.7 / 0.0 / 18.0 → 之后稳定 ~124
          （现场「开始几张全黑、越点越亮」）；
        - **固定帧数等收敛是错的**：22:17 从锁定态切回自动档后按固定 6 帧冻结，冻在
          中途值 3632µs（正确值 17183µs），画面暗 4 倍——故改为闭环判据（连续
          `_CONVERGE_STABLE_FRAMES` 帧曝光/增益相对变化 < `_CONVERGE_TOLERANCE`）。

        仅在**自动档模式**（无成像基准档案）下由取图与标定流程调用；套用了固定基准
        就不再收敛（见 `apply_imaging_basis`）。必须在当前机位做，不在开机时锁一次：
        开机时相机不一定对着台面，各机位光照也不同。

        拿不到帧即抛；上限帧数内仍不收敛也抛（不静默取一张没收敛的图）。
        """
        sdk = self._sdk
        camera = self._camera
        if sdk is None or camera is None:
            raise MvsError("MVS 相机未初始化")
        previous: tuple[float, float] | None = None
        stable = 0
        for _ in range(_CONVERGE_MAX_FRAMES):
            self._discard_frame(sdk, camera)
            current = self._auto_exposure_signature(sdk, camera)
            if previous is not None and _relative_change(previous, current) < _CONVERGE_TOLERANCE:
                stable += 1
                if stable >= _CONVERGE_STABLE_FRAMES:
                    return
            else:
                stable = 0
            previous = current
        raise MvsError(
            f"自动档在 {_CONVERGE_MAX_FRAMES} 帧内未收敛（曝光/增益持续变化，"
            f"末值 {previous}）——检查现场光照是否稳定"
        )

    def read_imaging_basis(self) -> ImagingBasis:
        """读回当前成像基准（曝光时间/增益/白平衡三通道增益）。

        调用前必须已 `lock_auto_basis()` 冻结自动档——白平衡自动运行时 BalanceRatio
        子树不可访问（实机实测 0x80000106）。

        节点名用 GenICam SFNC 标准名（`ExposureTime`/`Gain`/`BalanceRatio` 与
        `BalanceRatioSelector`）、分量用符号名选择（Red/Green/Blue）——SDK 头文件只有
        枚举无节点表，符号名比序号稳。读不到即抛：标定动作是用户主动触发的，必须
        明确失败而不是存一份残缺基准。
        """
        sdk = self._sdk
        camera = self._camera
        if sdk is None or camera is None:
            raise MvsError("MVS 相机未初始化")

        white_balance: dict[str, int] = {}
        for channel in WB_CHANNELS:
            _check(camera.MV_CC_SetEnumValueByString("BalanceRatioSelector", channel), f"select_{channel}")
            value = sdk.MVCC_INTVALUE()
            memset(byref(value), 0, sizeof(value))
            _check(camera.MV_CC_GetIntValue("BalanceRatio", value), f"read_BalanceRatio_{channel}")
            white_balance[channel] = int(value.nCurValue)

        return ImagingBasis.capture(
            exposure_us=self._read_float(sdk, camera, "ExposureTime"),
            gain_db=self._read_float(sdk, camera, "Gain"),
            white_balance=white_balance,
        )

    def lock_auto_basis(self) -> None:
        """关掉三档自动、冻结当前收敛值。

        必须在**读回**曝光/增益/白平衡之前调用：白平衡自动运行时，相机会把
        `BalanceRatioSelector`/`BalanceRatio` 子树置为不可访问，连选择器都写不进去
        ——实机标定实测报 `MVS select_Red 失败（0x80000106）`，即
        `MV_E_GC_ACCESS`（节点访问条件有误），不是节点不存在。关掉自动档后子树
        恢复可访问，且当前值就是刚收敛的值，读到的正是要锁的基准。

        关不掉即抛（该抛就抛）：自动档还在跑时读回的值会在下一帧被覆盖，
        存下来就是假基准。
        """
        sdk = self._sdk
        camera = self._camera
        if sdk is None or camera is None:
            raise MvsError("MVS 相机未初始化")
        auto_off = (
            ("ExposureAuto", sdk.MV_EXPOSURE_AUTO_MODE_OFF),
            ("GainAuto", sdk.MV_GAIN_MODE_OFF),
            ("BalanceWhiteAuto", sdk.MV_BALANCEWHITE_AUTO_OFF),
        )
        for key, value in auto_off:
            _check(camera.MV_CC_SetEnumValue(key, value), f"lock_{key}")

    def apply_imaging_basis(self, basis: ImagingBasis) -> None:
        """套用成像基准并锁死：先关三个自动档（见 `lock_auto_basis`），再写回曝光/
        增益/白平衡。

        顺序不能反（自动档开着时手动值会被覆盖，白平衡子树甚至会拒绝访问）；
        白平衡按分量符号名选择。任一节点写失败即抛——套不上还继续跑等于用错基准拍照。
        """
        self.lock_auto_basis()
        camera = self._camera
        _check(camera.MV_CC_SetFloatValue("ExposureTime", float(basis.exposure_us)), "set_ExposureTime")
        _check(camera.MV_CC_SetFloatValue("Gain", float(basis.gain_db)), "set_Gain")
        for channel in WB_CHANNELS:
            _check(camera.MV_CC_SetEnumValueByString("BalanceRatioSelector", channel), f"select_{channel}")
            _check(camera.MV_CC_SetIntValue("BalanceRatio", int(basis.white_balance[channel])), f"set_{channel}")

    def _enumerate_devices(self, sdk: ModuleType) -> list[MvsDevice]:
        device_list = sdk.MV_CC_DEVICE_INFO_LIST()
        _check(sdk.MvCamera.MV_CC_EnumDevices(sdk.MV_GIGE_DEVICE, device_list), "enum_devices")
        devices: list[MvsDevice] = []
        for index in range(int(device_list.nDeviceNum)):
            native = cast(device_list.pDeviceInfo[index], POINTER(sdk.MV_CC_DEVICE_INFO)).contents
            native = copy.copy(native)
            info = native.SpecialInfo.stGigEInfo
            devices.append(
                MvsDevice(
                    index=index,
                    model=_decode_chars(info.chModelName),
                    serial=_decode_chars(info.chSerialNumber),
                    ip=_ip_text(int(info.nCurrentIp)),
                    native=native,
                )
            )
        return devices

    def is_connected(self) -> bool:
        return bool(self._camera is not None and self._opened and self._camera.MV_CC_IsDeviceConnected())

    def capture_jpeg(self, path: Path, timeout_ms: int) -> None:
        self.open()
        sdk = self._sdk
        camera = self._camera
        if sdk is None or camera is None:
            raise MvsError("MVS 相机未初始化")
        try:
            str(path).encode("ascii")
        except UnicodeEncodeError as exc:
            raise MvsError(f"MVS SDK 4.8 仅支持 ASCII 存图路径：{path}") from exc

        _check(camera.MV_CC_SetCommandValue("TriggerSoftware"), "software_trigger")
        frame = sdk.MV_FRAME_OUT()
        memset(byref(frame), 0, sizeof(frame))
        code = camera.MV_CC_GetImageBuffer(frame, int(timeout_ms))
        if int(code) != 0 or not frame.pBufAddr:
            raise MvsCaptureError("get_frame", int(code))
        primary_error: BaseException | None = None
        try:
            info = frame.stFrameInfo
            image = sdk.MV_CC_IMAGE()
            memset(byref(image), 0, sizeof(image))
            image.nWidth = int(info.nExtendWidth or info.nWidth)
            image.nHeight = int(info.nExtendHeight or info.nHeight)
            image.enPixelType = info.enPixelType
            image.pImageBuf = frame.pBufAddr
            image.nImageBufSize = int(info.nFrameLenEx or info.nFrameLen)
            image.nImageLen = int(info.nFrameLenEx or info.nFrameLen)

            save = sdk.MV_CC_SAVE_IMAGE_PARAM()
            memset(byref(save), 0, sizeof(save))
            save.enImageType = sdk.MV_Image_Jpeg
            save.nQuality = 95
            save.iMethodValue = 1
            _check(camera.MV_CC_SaveImageToFileEx2(image, save, str(path)), "save_jpeg")
        except BaseException as exc:
            primary_error = exc
            raise
        finally:
            free_code = int(camera.MV_CC_FreeImageBuffer(frame))
            if free_code != 0 and primary_error is None:
                raise MvsCaptureError("free_frame", free_code)

    def close(self) -> None:
        self._cleanup(raise_on_error=True)

    def _cleanup(self, *, raise_on_error: bool) -> None:
        failures: list[MvsError] = []

        def run(operation: str, call) -> None:
            try:
                code = int(call())
                if code != 0:
                    failures.append(MvsCaptureError(operation, code))
            except Exception as exc:
                failures.append(MvsError(f"MVS {operation} 清理失败：{exc}"))

        if self._camera is not None and self._grabbing:
            run("stop_grabbing", self._camera.MV_CC_StopGrabbing)
        self._grabbing = False
        if self._camera is not None and self._opened:
            run("close_device", self._camera.MV_CC_CloseDevice)
        self._opened = False
        if self._camera is not None and self._handle_created:
            run("destroy_handle", self._camera.MV_CC_DestroyHandle)
        self._handle_created = False
        self._camera = None
        if self._sdk is not None and self._initialized:
            run("finalize", self._sdk.MvCamera.MV_CC_Finalize)
        self._initialized = False
        self._sdk = None
        if raise_on_error and failures:
            raise failures[0]


class MvsFrameSource:
    """MVS SDK 单帧采集服务对象；连接惰性建立并跨拍照复用。"""

    backend_name = "mvs"

    def __init__(
        self,
        *,
        image_dir: str | Path,
        python_path: str = "",
        serial: str = "",
        ip: str = "",
        timeout_ms: int = 3000,
        driver=None,
        basis_store: ImagingBasisStore | None = None,
    ) -> None:
        if int(timeout_ms) <= 0:
            raise ValueError("MVS 拍照超时必须大于 0ms")
        self._image_dir = Path(image_dir)
        self._timeout_ms = int(timeout_ms)
        self._driver = driver or MvsSdkDriver(python_path=python_path, serial=serial, ip=ip)
        self._basis_store = basis_store or ImagingBasisStore()
        self._lock = asyncio.Lock()
        self._connected = False

    # 成像基准能力（VisionService 据此判可用；VM 采图后端无对应节点）
    imaging_basis_available = True

    @property
    def is_connected(self) -> bool:
        return self._connected

    @property
    def imaging_basis(self) -> ImagingBasis | None:
        """当前生效的成像基准；None = 自动档模式。"""
        return self._basis_store.load()

    async def capture_imaging_basis(self) -> ImagingBasis:
        """现场标定成像基准：在当前机位让相机自动档收敛后读回并落盘。

        用户主动触发的一次性动作（标定页按钮）：此刻相机应对着台面白纸/板面。
        收敛复用 `converge`（丢弃帧），保证读回的是收敛后的稳定值而不是中间态。
        """
        async with self._lock:
            return await asyncio.to_thread(self._capture_basis_sync)

    def _capture_basis_sync(self) -> ImagingBasis:
        self._ensure_connected()
        # 顺序：收敛 → 冻结 → 读回 → 落盘 → 写回
        # 收敛：先让自动档在本机位场景跑到位，否则读到的是黑帧那张的中间态曝光
        #   （实机实测中间态对应全图灰度 3.8~18），锁下来就锁错了
        # 冻结：必须先把三档自动关掉——白平衡自动运行时 BalanceRatio 子树不可访问，
        #   连选择器都写不进去（实机实测 0x80000106 MV_E_GC_ACCESS）
        self._driver.converge()
        self._driver.lock_auto_basis()
        basis = self._driver.read_imaging_basis()
        self._basis_store.save(basis)
        # 标定完立即锁定：后续取图直接用这份固定值（不必再等收敛）
        self._driver.apply_imaging_basis(basis)
        return basis

    async def clear_imaging_basis(self) -> bool:
        """删除基准档案并解锁定回自动档（自动档 + 每拍收敛）。"""
        async with self._lock:
            removed = self._basis_store.clear()
            if self._driver.is_connected():
                await asyncio.to_thread(self._driver.restore_auto_basis)
            return removed

    async def capture(self) -> str:
        async with self._lock:
            return await asyncio.to_thread(self._capture_sync)

    def _capture_sync(self) -> str:
        self._ensure_connected()
        image_dir = self._image_dir
        image_dir.mkdir(parents=True, exist_ok=True)
        filename = f"00_{datetime.now().strftime('%Y%m%d%H%M%S%f')}.jpeg"
        destination = image_dir / filename
        temporary = image_dir / f".{filename}.{uuid4().hex}.tmp"
        try:
            # 自动档模式（无基准档案）取图前先在本场景收敛（丢弃帧），再取真帧：
            # 软件触发下平时不产帧，不收敛则本次取图可能是黑帧/中间态
            # （见 MvsSdkDriver.converge）；已锁定基准时不收敛（固定值即准则）
            if self._basis_store.load() is None:
                self._driver.converge()
            self._driver.capture_jpeg(temporary, self._timeout_ms)
            if not temporary.is_file() or temporary.stat().st_size == 0:
                raise MvsError("MVS SDK 返回成功但未生成有效图片")
            temporary.replace(destination)
            return str(destination)
        finally:
            temporary.unlink(missing_ok=True)

    async def probe(self) -> bool:
        async with self._lock:
            try:
                return await asyncio.to_thread(self._probe_sync)
            except MvsError as exc:
                # 布尔探活契约不变；失败原因必须落日志，操作员才能区分
                # SDK 缺失 / 无相机 / 多相机未指定等场景（issue #1323 验收）
                _LOGGER.log("mvs_probe_failed", str(exc), level="warning")
                return False

    def _probe_sync(self) -> bool:
        self._ensure_connected()
        return self._connected

    def _ensure_connected(self) -> None:
        # 未连接才重开：重开会丢掉相机侧设参，故开机后必须重新套用基准档案
        was_connected = bool(self._driver.is_connected())
        self._connected = False
        self._driver.open()
        if not was_connected:
            basis = self._basis_store.load()
            if basis is not None:
                self._driver.apply_imaging_basis(basis)
        self._connected = bool(self._driver.is_connected())

    def set_image_dir(self, image_dir: str | Path) -> None:
        self._image_dir = Path(image_dir)

    async def close(self) -> None:
        async with self._lock:
            try:
                await asyncio.to_thread(self._driver.close)
            finally:
                self._connected = False


__all__ = [
    "MvsCaptureError",
    "MvsDevice",
    "MvsDeviceSelectionError",
    "MvsError",
    "MvsFrameSource",
    "MvsSdkDriver",
    "MvsSdkNotAvailableError",
    "choose_mvs_device",
    "load_mvs_sdk",
    "resolve_mvs_python_path",
]
