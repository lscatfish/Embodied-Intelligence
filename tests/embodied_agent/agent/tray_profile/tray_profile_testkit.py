# SPDX-License-Identifier: Apache-2.0
"""tray_profile 测试数据单一事实源（issue #1376）。

- ``grid_world_slots``：2×3 网格（间距 85mm）世界系六槽，方向角在局部
  [-45°, 45°) 内（受控建档与局部化测试输入）；
- ``digest_slots``：坐标全落在 5mm 量化格点且远离 2.5mm 平局点的六槽（digest
  量化稳定性用例输入——平局点按 banker's rounding 会翻转，不宜作稳定性基准）；
- ``make_profile``：档案工厂，指纹经生产 ``compute_geometry_digest`` 计算
  （替身复刻生产数学被禁止，本直接消费生产函数）。
"""

from __future__ import annotations

from uuid import uuid4

from embodied_agent.agent.tray_profile import (
    TRAY_PROFILE_SLOT_IDS,
    TrayConstellationProfile,
    TraySlotLocal,
    compute_geometry_digest,
)

# 2×3 网格（间距 85mm）：列 x ∈ {-0.085, 0, 0.085}，行 y ∈ {0, 0.085}
_GRID_X = (-0.085, 0.0, 0.085)
_GRID_Y = (0.0, 0.085)
# 六槽方向角（局部系，窗口内）：验证 mod 90 折叠与旋转不变性
_GRID_DIRECTIONS = (0.0, 10.0, -20.0, 30.0, 40.0, -40.0)


def grid_world_slots():
    """世界系六槽（2×3 网格，x 列间距 85mm、y 行间距 85mm，带方向角）。"""
    result = []
    for index, slot_id in enumerate(TRAY_PROFILE_SLOT_IDS):
        row, column = divmod(index, 3)
        result.append((slot_id, _GRID_X[column], _GRID_Y[row], _GRID_DIRECTIONS[index]))
    return result


def grid_local_slots() -> tuple[TraySlotLocal, ...]:
    """同网格的局部系槽对象（store 持久化往返的合成档案输入）。"""
    return tuple(
        TraySlotLocal(slot_id=slot_id, x_m=x_m, y_m=y_m, direction_deg=direction_deg)
        for slot_id, x_m, y_m, direction_deg in grid_world_slots()
    )


def digest_slots() -> tuple[TraySlotLocal, ...]:
    """digest 用例专用六槽：坐标全在 5mm 格点且远离 2.5mm 平局点。"""
    xs = (0.015, 0.1, 0.185, 0.015, 0.1, 0.185)
    ys = (0.02, 0.02, 0.02, 0.105, 0.105, 0.105)
    return tuple(TraySlotLocal(slot_id, x, y, 0.0) for slot_id, x, y in zip(TRAY_PROFILE_SLOT_IDS, xs, ys))


def make_profile(
    *, revision: int = 1, model_id: str = "TEST_TRAY", slots=None, **overrides
) -> TrayConstellationProfile:
    """档案工厂：digest 经生产 compute_geometry_digest 计算（不手写指纹）。

    ``overrides`` 可覆盖其余字段（如 profile_id/created_at/evidence_ids）。
    """
    resolved_slots = slots if slots is not None else grid_local_slots()
    kwargs = {
        "profile_id": uuid4().hex,
        "revision": revision,
        "model_id": model_id,
        "slots": resolved_slots,
        "created_at": "2026-09-04T00:00:00+00:00",
        "evidence_ids": (),
        "geometry_digest": compute_geometry_digest(resolved_slots),
    }
    kwargs.update(overrides)
    return TrayConstellationProfile(**kwargs)
