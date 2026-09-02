# SPDX-License-Identifier: Apache-2.0
"""optix_available 能力探测分类测试（#925）：缺包/无驱动/无设备/非 sm_120/驱动过老
→ unavailable；坏 wheel/异常/非法数据 → SimulatorError。

CI 安全：经 monkeypatch 注入 fake `simulator_optix` 模块与 find_spec 替身（真
probe_runtime 只在本机 optix 冒烟里跑，tests/simulator/render/optix/ 另有
wheel 门控的 renderer/params 测试）。
"""

from __future__ import annotations

import sys
import types

import pytest

import simulator.render.optix.available as available_module
from simulator.render.availability import (
    CODE_DRIVER_TOO_OLD,
    CODE_NO_DEVICE,
    CODE_NO_DRIVER,
    CODE_NOT_INSTALLED,
    CODE_UNSUPPORTED_ARCH,
)
from simulator.world.errors import SimulatorError


def _probe_result(**overrides) -> dict:
    """probe_runtime 契约形态的可用结果（RTX 5060 Laptop 实测值形态）。"""
    result = {
        "available": True,
        "gpu": "NVIDIA GeForce RTX 5060 Laptop GPU",
        "cuda_runtime": "12.9",
        "cuda_driver_api": "12.9",
        "compute_capability": "12.0",
        "optix": "9.1.0",
        "reason": "",
    }
    result.update(overrides)
    return result


@pytest.fixture()
def fake_wheel(monkeypatch):
    """注入 fake simulator_optix 包（probe 结果由用例定制）；find_spec 报告已安装。"""

    def install(probe=None, import_error: Exception | None = None) -> None:
        module = types.ModuleType("simulator_optix")

        def probe_runtime():
            if import_error is not None:
                raise import_error
            return probe if probe is not None else _probe_result()

        module.probe_runtime = probe_runtime
        monkeypatch.setitem(sys.modules, "simulator_optix", module)
        monkeypatch.setattr(available_module, "find_spec", lambda name: object() if name == "simulator_optix" else None)

    return install


class TestUnavailableClassification:
    def test_not_installed_when_wheel_missing(self, monkeypatch):
        monkeypatch.setattr(available_module, "find_spec", lambda name: None)
        result = available_module.optix_available()
        assert not result.available
        assert result.code == CODE_NOT_INSTALLED
        assert "uv sync" in result.reason

    def test_no_driver_when_cuinit_failed(self, fake_wheel):
        fake_wheel(probe=_probe_result(available=False, cuda_driver_api="", reason="cuInit 失败：CUDA 未安装"))
        result = available_module.optix_available()
        assert result.code == CODE_NO_DRIVER
        assert "cuInit" in result.reason

    def test_no_device_when_cudeviceget_failed(self, fake_wheel):
        fake_wheel(probe=_probe_result(available=False, compute_capability="", reason="cuDeviceGet 失败：无设备"))
        result = available_module.optix_available()
        assert result.code == CODE_NO_DEVICE

    def test_unsupported_arch_when_not_sm120(self, fake_wheel):
        fake_wheel(
            probe=_probe_result(
                available=False, compute_capability="8.9", reason="compute capability 8.9 不在认证范围（仅 sm_120）"
            )
        )
        result = available_module.optix_available()
        assert result.code == CODE_UNSUPPORTED_ARCH
        assert "sm_120" in result.reason

    def test_driver_too_old_when_driver_api_below_12(self, fake_wheel):
        fake_wheel(probe=_probe_result(cuda_driver_api="11.8"))
        result = available_module.optix_available()
        assert result.code == CODE_DRIVER_TOO_OLD
        assert "11.8" in result.reason


class TestAvailable:
    def test_ok_carries_probe_evidence(self, fake_wheel):
        fake_wheel(probe=_probe_result())
        result = available_module.optix_available()
        assert result.available
        assert result.code == "ok"
        assert result.details["gpu"].startswith("NVIDIA")
        assert result.details["compute_capability"] == "12.0"
        assert result.details["optix"] == "9.1.0"


class TestBrokenWheelRaises:
    def test_import_failure_raises_simulator_error(self, fake_wheel):
        fake_wheel(import_error=ImportError("DLL load failed while importing _native"))
        with pytest.raises(SimulatorError, match="ABI/DLL 损坏"):
            available_module.optix_available()

    def test_probe_exception_raises(self, fake_wheel):
        fake_wheel(import_error=RuntimeError("native 崩溃"))
        with pytest.raises(SimulatorError, match="无法运行"):
            available_module.optix_available()

    @pytest.mark.parametrize(
        "probe",
        [
            _probe_result(gpu=None),  # 类型错
            {key: value for key, value in _probe_result().items() if key != "optix"},  # 缺键
            _probe_result(available="yes"),  # available 非 bool
            _probe_result(reason="自相矛盾：可用但仍带原因"),  # available=True 且 reason 非空
            _probe_result(optix="九点一点零"),  # 版本串格式非法
            _probe_result(available=True, compute_capability="8.9"),  # 可用与非 sm_120 矛盾
            _probe_result(available=False, compute_capability="12.0", reason="未知新失败模式"),  # 未分类 native 错误
        ],
        ids=["类型错", "缺键", "available非bool", "矛盾reason", "版本串非法", "矛盾cc", "未知原因"],
    )
    def test_illegal_probe_data_raises(self, fake_wheel, probe):
        fake_wheel(probe=probe)
        with pytest.raises(SimulatorError, match="非法数据|未知的不可用原因"):
            available_module.optix_available()
