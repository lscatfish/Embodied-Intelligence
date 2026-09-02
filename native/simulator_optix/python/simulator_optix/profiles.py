# SPDX-License-Identifier: Apache-2.0
"""OptiX 渲染命名档（#924 / ADR 0025：四档白名单的唯一事实源）。

档位是渲染语义契约，不是自由参数：native 侧只接受这四组的
（width, height, samples, output），不提供 YAML 自由参数构造器。
`src/simulator/config/mount.py` 的 OPTIX_PROFILES 仅做 schema 白名单校验，
数值以本表为准。`full_resolution`（3072×2048 原分辨率直出，无 NIS）是
auto 首选默认档（#961；旧名 `reference` 已删除，不保留别名——v1.0.0
破坏性 schema 收口期）。
"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RenderProfile:
    """一档渲染配置：渲染分辨率/采样 + 固定输出 3072x2048。"""

    name: str
    width: int
    height: int
    samples: int
    output_width: int = 3072
    output_height: int = 2048

    @property
    def uses_nis(self) -> bool:
        """渲染分辨率低于输出分辨率时经 NIS 超分（full_resolution 直出）。"""
        return (self.width, self.height) != (self.output_width, self.output_height)


PROFILES = (
    RenderProfile("performance", 1536, 1024, 16),
    RenderProfile("balanced", 2048, 1365, 8),
    RenderProfile("quality", 2048, 1365, 16),
    RenderProfile(
        "full_resolution", 3072, 2048, 2
    ),  # #959：PBR+MIS 内核 ~3× + 持续负载热衰减，16→2 spp 保 200/220 红线
)

_BY_NAME = {profile.name: profile for profile in PROFILES}


def get_profile(name: str) -> RenderProfile:
    """按名取档；未知名直接 ValueError（不静默回落缺省）。"""
    try:
        return _BY_NAME[name]
    except KeyError:
        raise ValueError(f"未知 OptiX 渲染档 {name!r}（合法档位：{list(_BY_NAME)}）") from None
