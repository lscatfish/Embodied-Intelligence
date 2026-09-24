# SPDX-License-Identifier: Apache-2.0
"""现场成像基准档案（issue #1926 需求 A）：一次性标定、固定锁定、全机位共用。

现场痛点：相机自动曝光/增益/白平衡按「收到帧」逐帧自适应，软件触发下平时不产帧
——开机后头几次取图落在收敛过程中（实机实测全图灰度 3.8/11.7/0.0/18.0，第 5 张
起稳定 ~124，即现场看到的「开始几张全黑、越点越亮」）；而逐帧自适应又让同一色块
在不同帧、不同机位落到不同的 S/V 上，颜色档案反复失效、标定变成拉锯。

本模块把「成像基准」从逐帧估计搬到一次性标定：现场在能拍到台面白纸的机位点一次
标定 → 让相机自动档收敛后读回曝光时间/增益/白平衡三通道增益 → 存成这份档案 →
之后相机自动档关闭、全程套用固定值。换场地/换灯只需再点一次。

一份文件、全机位共用（不是每个观察位一套）：要的是「统一」——所有帧、所有机位、
跨天用同一套成像基准，颜色档案才能长期有效。文件缺失即「自动档模式」（相机自身
连续自动 + 每次取图前收敛），不是错误状态。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# 现场标定数据，随 runtime_config 走（gitignore，每台机器一份）
IMAGING_BASIS_PATH = Path("runtime_config/calibration/imaging_basis.json")
# 白平衡三通道顺序唯一来源（读写两侧共用，禁各自硬编码）
WB_CHANNELS = ("Red", "Green", "Blue")


@dataclass(frozen=True)
class ImagingBasis:
    """一次成像基准标定的结果：相机锁定用的曝光/增益/白平衡三通道增益。"""

    exposure_us: float
    gain_db: float
    white_balance: dict[str, int]
    captured_at: str

    def to_dict(self) -> dict:
        return {
            "exposure_us": self.exposure_us,
            "gain_db": self.gain_db,
            "white_balance": dict(self.white_balance),
            "captured_at": self.captured_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> ImagingBasis:
        """解析档案；缺通道/类型不符即抛（数据文件损坏要显式暴露，不静默取默认值）。"""
        white_balance = data["white_balance"]
        if not isinstance(white_balance, dict) or set(white_balance) != set(WB_CHANNELS):
            raise ValueError(f"成像基准白平衡通道不完整: {white_balance!r}")
        return cls(
            exposure_us=float(data["exposure_us"]),
            gain_db=float(data["gain_db"]),
            white_balance={channel: int(white_balance[channel]) for channel in WB_CHANNELS},
            captured_at=str(data["captured_at"]),
        )

    @classmethod
    def capture(cls, exposure_us: float, gain_db: float, white_balance: dict[str, int]) -> ImagingBasis:
        """标定时刻即打时间戳（档案里要能看出是哪次现场标的）。"""
        return cls(
            exposure_us=float(exposure_us),
            gain_db=float(gain_db),
            white_balance={channel: int(white_balance[channel]) for channel in WB_CHANNELS},
            captured_at=datetime.now().isoformat(timespec="seconds"),
        )


class ImagingBasisStore:
    """成像基准档案读写。load 对损坏/缺失一律返回 None（= 自动档模式）。"""

    def __init__(self, path: Path | str = IMAGING_BASIS_PATH) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> ImagingBasis | None:
        if not self._path.exists():
            return None
        try:
            return ImagingBasis.from_dict(json.loads(self._path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError):
            return None

    def save(self, basis: ImagingBasis) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(basis.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    def clear(self) -> bool:
        """删除档案（回自动档模式）。返回是否真的删掉了文件。"""
        if not self._path.exists():
            return False
        self._path.unlink()
        return True


__all__ = ["IMAGING_BASIS_PATH", "WB_CHANNELS", "ImagingBasis", "ImagingBasisStore"]
