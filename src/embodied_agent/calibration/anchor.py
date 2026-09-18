# SPDX-License-Identifier: Apache-2.0
"""anchor 触摸点记录公共原语（issue #735）：homography 与 tool 两标定会话共用。

anchor = 标定块顶面接触点的法兰位姿 F（xy = 块世界坐标、z = 块顶接触高度）。
用户先用示教器把吸盘贴到标定块顶面任意位置（无需对心，issue #1863 起由斜角
自检自动消除对心偏差），会话 start 旁路 GETPOSE 记录当前法兰位（不移动机器人）；
issue #190 校验链：当前 z 须比观察位 z 至少低 ``anchor_min_drop_m``
（默认 50mm），否则拒绝开始（臂还在观察位附近，等于没贴块）。

原实现在 ``homography/sweep.py`` 的 ``_start`` 内联（issue #734）；杯尖双触拆分为
独立工具标定会话后两域共用，抽为本模块单点实现（同一功能禁止重复实现）。
"""

from __future__ import annotations

from typing import Any


class AnchorRejectedError(ValueError):
    """anchor z 校验拒绝：当前位姿未比观察位低够 min_drop（吸盘未贴到块顶）。"""


async def record_anchor(robot: Any, obs: Any, *, min_drop_m: float) -> dict[str, float]:
    """GETPOSE 记录当前法兰位为 anchor F；z 校验不过抛 ``AnchorRejectedError``。

    robot/obs 由调用方保证已就位（robot 未注入的 503 守卫、点位未示教的 400
    守卫是各会话自己的错误词表，留在调用方）。返回 ``{"x", "y", "z"}``（米）。
    """
    pose = await robot.get_pose()
    if obs.z - pose.z < min_drop_m:
        raise AnchorRejectedError(
            f"臂还在观察位附近（当前 z={pose.z * 1000:.0f}mm，观察位 z={obs.z * 1000:.0f}mm）。"
            f"请先用示教器把吸盘贴到标定块顶面任意位置（无需对心，z 至少比观察位低"
            f" {min_drop_m * 1000:.0f}mm；对心偏差由标定后的斜角自检自动消除，issue #1863），再点开始"
        )
    return {"x": pose.x, "y": pose.y, "z": pose.z}


__all__ = ["AnchorRejectedError", "record_anchor"]
