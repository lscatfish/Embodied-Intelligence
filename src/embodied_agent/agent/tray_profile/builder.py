# SPDX-License-Identifier: Apache-2.0
"""静态托盘构型档案的受控建档服务（#1339 W1 / issue #1376）。

**受控建档语义**：本服务的 ``build_from_observations`` 只被「空托盘完整六槽
观测」的受控校准流程调用——完整六槽、无遮挡、托盘处于已知初始姿态。运行时
（托盘被移动/部分遮挡/局中重摆）**禁止**调用本方法学习或覆盖档案：静态档案
修改只能产生新 revision 且旧档案保留（store 单调 revision + 旧档案不可变），
每局动态基线属于后续批次，不由本服务维护。
"""

from __future__ import annotations

import logging
import math
from collections.abc import Sequence
from uuid import uuid4

from embodied_agent.agent.height.models import utc_now_iso
from embodied_agent.agent.tray_profile.models import (
    TRAY_PROFILE_SLOT_IDS,
    TrayConstellationProfile,
    compute_geometry_digest,
    localize_world_slots,
    pca_minor_axis_std,
)
from embodied_agent.agent.tray_profile.store import TrayProfileStore

# 次轴标准差下限（米）：低于此值视为六槽构型共线/退化（两轴间距无法分辨）
TRAY_PROFILE_MIN_SPREAD_M = 0.005


def _log_module(module: str, action: str, message: str) -> None:
    """缺省日志出口（未注入 callable 时）：走模块 logging.Logger 的 info 级。

    与 height/service.py `_log_module` 同口径——内部一律按 callable 风格
    ``self._log("agent", action, message)`` 打日志，兼容 AgentLogger.log。
    """
    logging.getLogger(__name__).info(message)


class TrayProfileBuilder:
    """静态托盘构型档案的受控建档服务（消费六槽观测 → 新 revision 档案）。

    构造注入唯一 ``TrayProfileStore``（组合根收敛，禁止自建读盘实例）。详见
    模块 docstring 的受控建档语义：运行时**禁止**调用本服务学习/覆盖档案。
    """

    def __init__(self, store: TrayProfileStore, *, log=None) -> None:
        self._store = store
        self._log = log or _log_module

    @staticmethod
    def _validate_slots(world_slots: Sequence[tuple[str, float, float, float | None]]) -> None:
        """非法六槽集合显式失败：恰六条、六色槽键无重复、坐标有限。"""
        if len(world_slots) != len(TRAY_PROFILE_SLOT_IDS):
            raise ValueError(f"六槽构型必须恰六条，收到 {len(world_slots)} 条（完整空托盘观测才可建档）")
        slot_ids = [slot[0] for slot in world_slots]
        if len(set(slot_ids)) != len(slot_ids):
            duplicates = sorted(slot_id for slot_id in set(slot_ids) if slot_ids.count(slot_id) > 1)
            raise ValueError(f"六槽构型 slot_id 重复: {duplicates}")
        if set(slot_ids) != set(TRAY_PROFILE_SLOT_IDS):
            raise ValueError(f"六槽构型 slot_id 集合必须恰为六色槽键，收到 {sorted(set(slot_ids))}")
        for slot_id, x_m, y_m, direction_deg in world_slots:
            if not (math.isfinite(x_m) and math.isfinite(y_m)):
                raise ValueError(f"槽 {slot_id} 坐标必须为有限数，收到 ({x_m}, {y_m})")
            if direction_deg is not None and not math.isfinite(direction_deg):
                raise ValueError(f"槽 {slot_id} 方向必须为有限数或 None，收到 {direction_deg!r}")

    def build_from_observations(
        self,
        world_slots: Sequence[tuple[str, float, float, float | None]],
        *,
        model_id: str,
        evidence_ids: Sequence[str] = (),
    ) -> TrayConstellationProfile:
        """受控建档：空托盘完整六槽观测 → 局部化 → 新 revision 静态档案。

        流程：1) 校验恰六槽/六色槽键/无重复/坐标有限（违规抛 ValueError）；
        2) PCA 次轴标准差 < ``TRAY_PROFILE_MIN_SPREAD_M`` 抛
        ``ValueError("六槽构型共线/退化，拒绝建档")``；3) ``localize_world_slots``
        局部化 → ``compute_geometry_digest``；4) revision = store 最新 + 1 →
        ``store.save``（不可覆盖旧档案）→ 返回档案。

        受控建档语义：只被空托盘完整六槽观测的受控校准流程调用；运行时（托盘
        被移动/部分遮挡）**禁止**调用本方法学习/覆盖档案——静态档案修改只能
        产生新 revision 且旧档案保留。
        """
        self._validate_slots(world_slots)
        if (
            pca_minor_axis_std([(x_m, y_m) for _slot_id, x_m, y_m, _direction in world_slots])
            < TRAY_PROFILE_MIN_SPREAD_M
        ):
            raise ValueError("六槽构型共线/退化，拒绝建档")
        slots_local = localize_world_slots(world_slots)
        revision = self._store.latest_revision() + 1
        profile = TrayConstellationProfile(
            profile_id=uuid4().hex,
            revision=revision,
            model_id=model_id,
            slots=slots_local,
            created_at=utc_now_iso(),
            evidence_ids=tuple(evidence_ids),
            geometry_digest=compute_geometry_digest(slots_local),
        )
        self._store.save(profile)
        self._log(
            "agent",
            "tray_profile_built",
            f"静态托盘构型档案建档成功：模型 {model_id}，revision {revision}，证据 {len(evidence_ids)} 条",
        )
        return profile


__all__ = ["TRAY_PROFILE_MIN_SPREAD_M", "TrayProfileBuilder"]
