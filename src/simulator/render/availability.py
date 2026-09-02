# SPDX-License-Identifier: Apache-2.0
"""渲染后端能力探测结果值对象（#925 / ADR 0025：启动期分级后端选择）。

`Availability` 是 optix/WebGL 两类能力探测的统一返回形态：`available` + 结构化
`code`（不可用原因机器可读码）+ 人类可读 `reason` + 任意 `details`（GPU 名、
renderer 字符串、版本号等证据）。只描述环境能力——**判定可用之后的构造/prepare/
出图失败属于后端故障，必须原样抛错，不得伪装成能力不可用降级**（ADR 0025
决策 2）。

code 白名单（不可用码为封闭集合，新增须同步 selection 矩阵与文档）：

- OptiX 侧（`render/optix/available.py` 产出）：`not_installed`（sidecar wheel
  未安装）/ `no_driver`（CUDA driver 缺失）/ `no_device`（无 CUDA 设备）/
  `unsupported_arch`（非 sm_120）/ `driver_too_old`（driver CUDA 接口 < 12.0，
  不满足静态链接 CUDA 12.9 运行时的小版本兼容下限）；
- WebGL 侧（`render/webgl/available.py` 产出）：`edge_missing`（Edge 可执行
  缺失——已装 Edge 的拉起故障属后端故障按 SimulatorError 抛，不判此码，
  #1095）/ `playwright_missing`（未安装 webgl extra——与 optix 的
  not_installed 同性质的依赖缺失码，工单最低清单之外按同一口径补充）/
  `webgl2_missing`（上下文级 WebGL2 不可用）/ `pathtrace_unsupported`
  （WebGL2 可用但浮点渲染目标/浮点线性过滤缺失，或 SwiftShader 等软件渲染器
  ——路径追踪物理排除软件渲染，SwiftShader 只进 raster）；
- `ok`：可用（details 携带证据）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Mapping

# 可用码（available=True 时的 code）
CODE_OK = "ok"
# OptiX 不可用码
CODE_NOT_INSTALLED = "not_installed"
CODE_NO_DRIVER = "no_driver"
CODE_NO_DEVICE = "no_device"
CODE_UNSUPPORTED_ARCH = "unsupported_arch"
CODE_DRIVER_TOO_OLD = "driver_too_old"
# WebGL 不可用码
CODE_EDGE_MISSING = "edge_missing"
CODE_WEBGL2_MISSING = "webgl2_missing"
CODE_PATHTRACE_UNSUPPORTED = "pathtrace_unsupported"
# WebGL 依赖缺失码（工单最低清单之外，与 not_installed 同口径）
CODE_PLAYWRIGHT_MISSING = "playwright_missing"

# 全部合法 code（白名单校验与测试枚举单一来源）
AVAILABILITY_CODES = (
    CODE_OK,
    CODE_NOT_INSTALLED,
    CODE_NO_DRIVER,
    CODE_NO_DEVICE,
    CODE_UNSUPPORTED_ARCH,
    CODE_DRIVER_TOO_OLD,
    CODE_EDGE_MISSING,
    CODE_WEBGL2_MISSING,
    CODE_PATHTRACE_UNSUPPORTED,
    CODE_PLAYWRIGHT_MISSING,
)


@dataclass(frozen=True)
class Availability:
    """能力探测结果（冻结值对象：available/code/reason/details）。"""

    available: bool
    code: str
    reason: str
    details: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.code not in AVAILABILITY_CODES:
            raise ValueError(f"未知 Availability code：{self.code!r}（合法值：{AVAILABILITY_CODES}）")
        if self.available and self.code != CODE_OK:
            raise ValueError(f"available=True 时 code 必须是 {CODE_OK!r}，得到 {self.code!r}")
        if not self.available and self.code == CODE_OK:
            raise ValueError("available=False 时 code 不得为 ok")
        # 冻结 details：调用方改动不污染探测结果
        object.__setattr__(self, "details", MappingProxyType(dict(self.details)))

    @classmethod
    def ok(cls, details: Mapping[str, object] | None = None) -> Availability:
        """可用结果（details 携带 GPU/renderer 等证据）。"""
        return cls(available=True, code=CODE_OK, reason="", details=details or {})

    @classmethod
    def unavailable(cls, code: str, reason: str, details: Mapping[str, object] | None = None) -> Availability:
        """不可用结果（code 必须是不可用码，reason 人类可读）。"""
        return cls(available=False, code=code, reason=reason, details=details or {})
