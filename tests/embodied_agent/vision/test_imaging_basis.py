# SPDX-License-Identifier: Apache-2.0
"""成像基准档案（issue #1926 需求 A）：落盘往返 + 缺失/损坏一律回自动档模式。"""

from __future__ import annotations

from pathlib import Path

import pytest

from embodied_agent.vision.imaging_basis import WB_CHANNELS, ImagingBasis, ImagingBasisStore


def _basis() -> ImagingBasis:
    return ImagingBasis.capture(
        exposure_us=8000.0, gain_db=3.5, white_balance={"Red": 1500, "Green": 1024, "Blue": 1800}
    )


class TestRoundTrip:
    def test_save_then_load_returns_same_basis(self, tmp_path: Path):
        store = ImagingBasisStore(tmp_path / "imaging_basis.json")

        store.save(_basis())

        loaded = store.load()
        assert loaded is not None
        assert loaded.exposure_us == 8000.0
        assert loaded.gain_db == 3.5
        assert loaded.white_balance == {"Red": 1500, "Green": 1024, "Blue": 1800}
        assert loaded.captured_at  # 标定时刻入库（现场要能看出是哪一次标的）

    def test_channels_is_single_source_of_truth(self):
        """读写的通道顺序共用 WB_CHANNELS，禁两侧各自硬编码。"""
        assert WB_CHANNELS == ("Red", "Green", "Blue")


class TestDegradesToAutoMode:
    """档案是「有则锁定、无则自动档」的开关式数据文件——缺失/损坏都回自动档。"""

    def test_missing_file_is_auto_mode(self, tmp_path: Path):
        assert ImagingBasisStore(tmp_path / "absent.json").load() is None

    def test_corrupt_json_is_auto_mode(self, tmp_path: Path):
        path = tmp_path / "imaging_basis.json"
        path.write_text("{ not json", encoding="utf-8")

        assert ImagingBasisStore(path).load() is None

    def test_incomplete_wb_channels_is_auto_mode(self, tmp_path: Path):
        path = tmp_path / "imaging_basis.json"
        path.write_text(
            '{"exposure_us": 1, "gain_db": 0, "white_balance": {"Red": 1}, "captured_at": "t"}', encoding="utf-8"
        )

        assert ImagingBasisStore(path).load() is None

    def test_from_dict_rejects_missing_channel(self):
        with pytest.raises(ValueError, match="白平衡通道不完整"):
            ImagingBasis.from_dict(
                {"exposure_us": 1, "gain_db": 0, "white_balance": {"Red": 1, "Green": 2}, "captured_at": "t"}
            )


class TestClear:
    def test_clear_removes_file(self, tmp_path: Path):
        store = ImagingBasisStore(tmp_path / "imaging_basis.json")
        store.save(_basis())

        assert store.clear() is True
        assert store.load() is None

    def test_clear_without_file_reports_false(self, tmp_path: Path):
        assert ImagingBasisStore(tmp_path / "absent.json").clear() is False


class _RecordingLogger:
    """按 AgentLogger 契约（module, action, data, level）记录的替身。

    实机踩过：VisionService 里按「绑定适配器」的三参口径调用会抛
    `AgentLogger.log() missing 1 required positional argument: 'data'`——
    标定本身已成功（落盘+锁定），却以失败告终，现场看到的就是这条 502。
    """

    def __init__(self) -> None:
        self.records: list[tuple[str, str, str, str]] = []

    def log(self, module: str, action: str, data: str, level: str = "info") -> None:
        self.records.append((module, action, data, level))


class _FakeBasisSource:
    """最小采图后端替身：只实现成像基准三件套 + 能力声明。"""

    imaging_basis_available = True

    def __init__(self) -> None:
        self._basis: ImagingBasis | None = None

    @property
    def imaging_basis(self) -> ImagingBasis | None:
        return self._basis

    async def capture_imaging_basis(self) -> ImagingBasis:
        self._basis = _basis()
        return self._basis

    async def clear_imaging_basis(self) -> bool:
        removed = self._basis is not None
        self._basis = None
        return removed


class TestVisionServiceWiring:
    """服务层接线：能力声明 + 日志按 AgentLogger 契约（4 参）调用。"""

    @staticmethod
    def _service():
        from unittest.mock import MagicMock

        from embodied_agent.vision.service import VisionService

        logger = _RecordingLogger()
        service = VisionService(vm=None, backend=MagicMock(), logger=logger, frame_source=_FakeBasisSource())
        return service, logger

    @pytest.mark.asyncio
    async def test_calibrate_reports_basis_and_logs(self):
        service, logger = self._service()
        assert service.imaging_basis_available() is True

        basis = await service.calibrate_imaging_basis()

        assert basis["exposure_us"] == 8000.0
        assert logger.records == [
            (
                "imaging_basis",
                "calibrate",
                "成像基准已标定并锁定：曝光 8000µs / 增益 3.50dB / 白平衡 R1500 G1024 B1800",
                "info",
            )
        ]

    @pytest.mark.asyncio
    async def test_clear_logs_and_returns_removed(self):
        service, logger = self._service()
        await service.calibrate_imaging_basis()
        logger.records.clear()

        removed = await service.clear_imaging_basis()

        assert removed is True
        assert logger.records[0][:2] == ("imaging_basis", "clear")

    def test_unsupported_backend_rejected(self):
        from unittest.mock import MagicMock

        from embodied_agent.vision.service import VisionService

        service = VisionService(vm=None, backend=MagicMock(), logger=None, frame_source=MagicMock(spec=[]))
        assert service.imaging_basis_available() is False
        with pytest.raises(RuntimeError, match="不支持成像基准标定"):
            service.imaging_basis()
