# SPDX-License-Identifier: Apache-2.0
"""OptiX 后端能力探测（#925 / ADR 0025：消费 PR-B wheel 的公开 probe_runtime）。

`optix_available()` 是 selection（render/selection.py）的默认 OptiX 探测入口：

- 未安装 sidecar wheel（`simulator_optix` 不可发现）→ `not_installed`（预期环境
  缺失，auto 链可降级）；
- 已安装则调用公开 `probe_runtime()`，按**结构字段**分类（不匹配 reason 措辞，
  native 调整文案不影响分类）：
  - `cuda_driver_api` 为空 = cuInit 未通过（无 NVIDIA 驱动）→ `no_driver`；
  - `compute_capability` 为空 = cuDeviceGet 未通过（无 CUDA 设备）→ `no_device`；
  - compute capability 非 12.0 → `unsupported_arch`（首期唯一认证架构 sm_120）；
  - driver CUDA 接口主版本 < 12（静态链接 CUDA 12.9 运行时的小版本兼容下限）
    → `driver_too_old`；
- 包已安装但 import/`_native` DLL 加载失败、probe 抛异常、返回缺键/类型错/
  自相矛盾（available=True 而 compute capability 非 12.0）的数据 → **抛
  `SimulatorError`**（坏 wheel/ABI 属后端故障，不得转成 unavailable 降级）。

纪律（工单）：不构造 renderer、不吞异常、不读 `OPTIX_ROOT`/`CUDA_PATH`（运行期
只依赖 NVIDIA 驱动，见 native/simulator_optix）。
"""

from __future__ import annotations

from importlib import import_module
from importlib.util import find_spec

from simulator.render.availability import (
    CODE_DRIVER_TOO_OLD,
    CODE_NO_DEVICE,
    CODE_NO_DRIVER,
    CODE_NOT_INSTALLED,
    CODE_UNSUPPORTED_ARCH,
    Availability,
)
from simulator.world.errors import SimulatorError

# probe_runtime 返回契约（PR-B bindings 锁定）：available 必为 bool，其余必为 str
_PROBE_FIELDS = ("available", "gpu", "cuda_runtime", "cuda_driver_api", "compute_capability", "optix", "reason")

# 静态链接 CUDA 12.9 运行时对 driver CUDA 接口的下限（小版本兼容：driver ≥ 12.0）
_REQUIRED_DRIVER_API_MAJOR = 12
# 首期唯一认证架构（ADR 0025；native 侧同口径）
_CERTIFIED_COMPUTE_CAPABILITY = "12.0"


def optix_available() -> Availability:
    """探测 OptiX 运行期能力（预期缺失 → unavailable；坏 wheel/异常 → 抛错）。"""
    if find_spec("simulator_optix") is None:
        return Availability.unavailable(
            CODE_NOT_INSTALLED,
            "未安装 OptiX sidecar wheel（embodied-simulator-optix）："
            "uv sync --extra speech --extra dev --extra vision --extra webgl --extra optix",
        )
    try:
        probe = dict(import_module("simulator_optix").probe_runtime())
    except Exception as exc:  # noqa: BLE001 - 坏 wheel/ABI/DLL 缺失统一定性为后端故障
        raise SimulatorError(f"simulator_optix 已安装但无法运行（扩展 ABI/DLL 损坏或依赖缺失）：{exc}") from exc
    _validate_probe(probe)
    details = {key: probe[key] for key in _PROBE_FIELDS if key != "available"}
    if not probe["available"]:
        return _classify_unavailable(probe, details)
    # native 判可用后仍验 driver / OptiX runtime / sm_120（工单验收三要素）
    if probe["compute_capability"] != _CERTIFIED_COMPUTE_CAPABILITY:
        raise SimulatorError(
            f"probe_runtime 返回非法数据：available=True 而 compute capability = {probe['compute_capability']!r}"
            f"（认证架构仅 {_CERTIFIED_COMPUTE_CAPABILITY}）"
        )
    driver_major = _version_major(probe["cuda_driver_api"], "cuda_driver_api")
    if driver_major < _REQUIRED_DRIVER_API_MAJOR:
        return Availability.unavailable(
            CODE_DRIVER_TOO_OLD,
            f"NVIDIA 驱动 CUDA 接口 {probe['cuda_driver_api']} 低于下限 "
            f"{_REQUIRED_DRIVER_API_MAJOR}.0（CUDA 12.9 静态运行时的小版本兼容要求），请升级显卡驱动",
            details,
        )
    return Availability.ok(details)


def _validate_probe(probe: dict) -> None:
    """结构校验：缺键/类型错 → SimulatorError（native 契约被破坏 = 坏 wheel）。"""
    missing = [key for key in _PROBE_FIELDS if key not in probe]
    if missing:
        raise SimulatorError(f"probe_runtime 返回非法数据：缺少键 {missing}（坏 wheel 或版本错配）")
    if not isinstance(probe["available"], bool):
        raise SimulatorError(f"probe_runtime 返回非法数据：available 必须是 bool，得到 {probe['available']!r}")
    for key in _PROBE_FIELDS[1:]:
        if not isinstance(probe[key], str):
            raise SimulatorError(f"probe_runtime 返回非法数据：{key} 必须是字符串，得到 {probe[key]!r}")
    if probe["available"] and probe["reason"]:
        raise SimulatorError(f"probe_runtime 返回非法数据：available=True 而 reason 非空（{probe['reason']!r}）")
    _version_major(probe["optix"], "optix")


def _version_major(version: str, field: str) -> int:
    """版本串 "主.次[.补]" → 主版本（格式错 = 非法数据）。"""
    parts = version.split(".")
    if not parts or not all(part.isdigit() for part in parts) or not version:
        raise SimulatorError(f"probe_runtime 返回非法数据：{field} 版本串格式非法（{version!r}）")
    return int(parts[0])


def _classify_unavailable(probe: dict, details: dict) -> Availability:
    """按结构字段分类 native 判定的不可用（见模块 docstring 的三段映射）。"""
    reason = probe["reason"]
    if not probe["cuda_driver_api"]:
        return Availability.unavailable(CODE_NO_DRIVER, f"无可用 NVIDIA 驱动（cuInit 未通过）：{reason}", details)
    if not probe["compute_capability"]:
        return Availability.unavailable(CODE_NO_DEVICE, f"无 CUDA 设备（cuDeviceGet 未通过）：{reason}", details)
    if probe["compute_capability"] != _CERTIFIED_COMPUTE_CAPABILITY:
        return Availability.unavailable(CODE_UNSUPPORTED_ARCH, reason, details)
    raise SimulatorError(f"probe_runtime 返回未知的不可用原因（坏 wheel 或未分类 native 错误）：{reason!r}")
