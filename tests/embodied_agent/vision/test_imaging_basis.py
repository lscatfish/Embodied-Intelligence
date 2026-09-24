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
