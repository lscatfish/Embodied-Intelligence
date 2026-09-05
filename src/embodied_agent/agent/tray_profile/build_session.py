# SPDX-License-Identifier: Apache-2.0
"""静态托盘构型档案的 GUI 受控建档会话服务（issue #1401，sub #1383）。

入口形态：GUI 标定页「托盘建档」卡（仅调试阶段）——确认空托盘 → start（无任务
运行中 / 机械臂在线）→ capture(waypoint)（运动到托盘观察位后采帧，经
``VisionService.detect_trays_with_evidence`` 逐色得槽观测并累计，六槽可跨多次
采帧集齐）→ commit(model_id)（恰六槽 → ``TrayProfileBuilder.build_from_observations``
局部化并保存新 revision 档案；缺任一槽拒绝、失败不落盘不改旧档案）→ cancel
随时丢弃会话。

模式限制：**只允许调试阶段使用**——服务以「任务运行中」判据（与 verticality /
tool 标定服务同款 ``is_task_busy`` 回调，正式评审 = 任务执行期）拒绝建档期间的
start/capture/commit（409 ``task_busy``；cancel 允许，供任务运行中急停丢弃会话）；
**不接受部分槽**（commit 六槽闸）；**失败不覆盖旧 revision**
（builder 受控建档语义 + store 单调 revision 与旧档案不可变）；正式运行只读取
静态构型档案（``observation/explorer.bootstrap_tray`` 消费 store），不经本服务。

复用边界：检测数学归 ``VisionService.detect_trays_with_evidence``；运动归
``motion.manual().goto_named``（统一运动流程，不经 RobotService 直调）；局部化/
指纹/构建归 ``agent/tray_profile``（builder/models）——本服务只做会话状态编排与
守卫，不复制任何检测/几何实现。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from embodied_agent.agent.tray_profile.builder import TrayProfileBuilder
from embodied_agent.agent.tray_profile.models import TRAY_PROFILE_SLOT_IDS
from embodied_agent.agent.tray_profile.store import TrayProfileStore
from embodied_agent.robot.waypoint import pose_is_taught
from robot_protocol.workspace_keys import TRAY_KEY_PREFIX, constellation_key

# 六色英文检测色（与六色槽键序一致）：constellation_key("tray", color) 的逆运算
# （kinds 前缀由 robot_protocol 单点拥有，不另写字面量）
_TRAY_COLORS_EN: tuple[str, ...] = tuple(slot_id.removeprefix(TRAY_KEY_PREFIX) for slot_id in TRAY_PROFILE_SLOT_IDS)


def _log_module(module: str, action: str, data: str) -> None:
    """缺省日志出口（未注入 log 时走模块 logging.Logger 的 info 级，arg 名对齐 AgentLogger.log）。"""
    logging.getLogger(__name__).info(data)


class TrayProfileBuildError(RuntimeError):
    """托盘受控建档可展示业务错误（REST adapter 只做错误码翻译）。"""

    def __init__(self, detail: str, *, status_code: int = 400, reason: str = "invalid_operation") -> None:
        self.detail = detail
        self.status_code = status_code
        self.reason = reason
        super().__init__(detail)


@dataclass
class TrayProfileBuildSession:
    """一次建档会话：跨采帧累计的槽观测与图像证据（会话级唯一传递通道）。

    ``observations`` 为 slot_id → 世界系槽观测 (x_m, y_m, direction_deg|None)；
    同一槽重复采帧以最新为准（允许换观察位提高某一槽观测质量）。
    """

    observations: dict[str, tuple[float, float, float | None]] = field(default_factory=dict)
    evidence_ids: list[str] = field(default_factory=list)
    captured_waypoints: list[str] = field(default_factory=list)
    last_capture_waypoint: str | None = None


class TrayProfileBuildService:
    """GUI 受控建档会话服务：start/capture/commit/cancel 四操作 + 状态视图。

    构造注入 builder 与 store（组合根唯一实例，路由层不自建）；robot/vision/
    motion/waypoints 与既有 GUI 标定服务同形态（verticality/tool 先例）。会话
    状态由本服务对象持有（不持久化）；``status_view`` 为同步视图（读盘 + 校验，
    调用方一律经 ``asyncio.to_thread`` 出线程池，禁在事件循环内同步扫盘，
    先例 gui/api/verticality.py）；会话操作经 ``asyncio.Lock`` 串行化。
    """

    def __init__(
        self,
        *,
        builder: TrayProfileBuilder,
        store: TrayProfileStore,
        robot: Any,
        vision: Any,
        motion: Any,
        waypoints: Any,
        is_task_busy: Callable[[], bool],
        log: Callable[[str, str, str], None] | None = None,
    ) -> None:
        self._builder = builder
        self._store = store
        self._robot = robot
        self._vision = vision
        self._motion = motion
        self._waypoints = waypoints
        self._is_task_busy = is_task_busy
        self._log = log or _log_module
        self._session: TrayProfileBuildSession | None = None
        self._lock = asyncio.Lock()

    # ─── 内部 ───

    def _require_session(self) -> TrayProfileBuildSession:
        if self._session is None:
            raise TrayProfileBuildError("当前无建档会话", status_code=409, reason="session_not_active")
        return self._session

    def _require_task_idle(self) -> None:
        """任务运行中（正式评审任务执行期）拒绝：建档仅限调试阶段。"""
        if self._is_task_busy():
            raise TrayProfileBuildError(
                "任务运行中（正式评审任务执行期），禁止建档", status_code=409, reason="task_busy"
            )

    def _world_slots(self, session: TrayProfileBuildSession) -> list[tuple[str, float, float, float | None]]:
        """把会话累计观测按六色槽键序展开为 builder 的 world_slots 输入。"""
        return [
            (slot_id, *session.observations[slot_id])
            for slot_id in TRAY_PROFILE_SLOT_IDS
            if slot_id in session.observations
        ]

    # ─── 视图（字段名单一事实来源 = gui/api/tray_profile.py 的 Pydantic 响应模型） ───

    def _session_view(self) -> dict[str, Any]:
        session = self._session
        if session is None:
            return {
                "stage": "idle",
                "collected_slots": [],
                "missing_slots": list(TRAY_PROFILE_SLOT_IDS),
                "evidence_ids": [],
                "captured_waypoints": [],
                "last_capture_waypoint": None,
            }
        collected = [
            {"slot_id": slot_id, "x_m": observation[0], "y_m": observation[1], "direction_deg": observation[2]}
            for slot_id, observation in session.observations.items()
        ]
        return {
            "stage": "collecting",
            "collected_slots": collected,
            "missing_slots": [slot_id for slot_id in TRAY_PROFILE_SLOT_IDS if slot_id not in session.observations],
            "evidence_ids": list(session.evidence_ids),
            "captured_waypoints": list(session.captured_waypoints),
            "last_capture_waypoint": session.last_capture_waypoint,
        }

    def _profile_view(self, profile) -> dict[str, Any]:
        return {
            "revision": profile.revision,
            "profile_id": profile.profile_id,
            "model_id": profile.model_id,
            "created_at": profile.created_at,
            "geometry_digest": profile.geometry_digest,
            "evidence_ids": list(profile.evidence_ids),
            "slots": [
                {
                    "slot_id": slot.slot_id,
                    "x_m": slot.x_m,
                    "y_m": slot.y_m,
                    "direction_deg": slot.direction_deg,
                }
                for slot in profile.slots
            ],
        }

    def status_view(self) -> dict[str, Any]:
        """全量状态：最新档案（无档案为 null）+ 会话视图。

        读盘经组合根唯一 store 实例（与 explorer/bootstrap_tray 共享），损坏时
        抛 RuntimeConfigError 由路由层显式 500，不静默兜底。
        """
        profile = self._store.load()
        return {
            "profile": self._profile_view(profile) if profile is not None else None,
            "session": self._session_view(),
        }

    # ─── 会话生命周期 ───

    async def start(self) -> dict[str, Any]:
        """开始建档会话：无任务运行中 + 机械臂在线；重复开启 409。"""
        async with self._lock:
            if self._session is not None:
                raise TrayProfileBuildError("建档会话进行中，请先提交或取消", status_code=409, reason="session_active")
            self._require_task_idle()
            if not await self._robot.probe():
                raise TrayProfileBuildError("机械臂不在线", status_code=409, reason="robot_unavailable")
            self._session = TrayProfileBuildSession()
            self._log("tray_profile", "tray_profile_session_start", "静态托盘构型建档会话开始（仅调试阶段）")
        return await asyncio.to_thread(self.status_view)

    async def capture(self, waypoint: str) -> dict[str, Any]:
        """移动到指定托盘观察位 → 采帧 → 逐色检测得槽观测，累计到会话。

        返回累计后的全量状态（已集齐槽位清单 + 图像证据）；任务运行中 /
        观察位未示教 / 检测未就绪显式拒绝；同一槽重复采帧以最新为准。
        """
        from embodied_agent.robot.client import RobotCommandError
        from embodied_agent.vision.opencv.backend import CalibrationNotReadyError

        async with self._lock:
            session = self._require_session()
            self._require_task_idle()
            if not waypoint:
                raise TrayProfileBuildError("观察位必填", status_code=400, reason="waypoint_missing")
            # 未示教判据全仓库单一实现（pose_is_taught，四元数范数）：内设占位点
            # （全零四元数）存在但未示教同样拒绝，避免 goto_named 在机器侧以 500 兜底
            if not pose_is_taught(self._waypoints.get(waypoint)):
                raise TrayProfileBuildError(
                    f"观察位 {waypoint} 未示教，请先在点位与校核页示教", status_code=409, reason="waypoint_missing"
                )
            try:
                # 运动统一走 motion flow（与 gui.robot_goto_waypoint 同路径，不直调 RobotService）
                manual = await self._motion.manual()
                await manual.goto_named(waypoint)
                pose = await self._robot.get_pose()
            except (ConnectionError, RobotCommandError) as exc:
                raise TrayProfileBuildError(
                    f"机械臂未连接，无法采帧: {exc}", status_code=503, reason="robot_unavailable"
                ) from exc
            try:
                for color in _TRAY_COLORS_EN:
                    batch = await self._vision.detect_trays_with_evidence(color, pose, waypoint=waypoint)
                    if not batch.objects:
                        continue
                    obj = batch.objects[0]
                    session.observations[constellation_key("tray", color)] = (obj.x, obj.y, obj.angle)
                    session.evidence_ids.append(Path(batch.image_path).name)
            except CalibrationNotReadyError as exc:
                raise TrayProfileBuildError(str(exc), status_code=400, reason=exc.reason) from exc
            if waypoint not in session.captured_waypoints:
                session.captured_waypoints.append(waypoint)
            session.last_capture_waypoint = waypoint
            self._log(
                "tray_profile",
                "tray_profile_capture",
                f"托盘观察位 {waypoint} 采帧：已集齐 {len(session.observations)}/6 槽，证据 {len(session.evidence_ids)} 张",
            )
        return await asyncio.to_thread(self.status_view)

    async def commit(self, model_id: str) -> dict[str, Any]:
        """六槽齐提交：build_from_observations 局部化保存新 revision 档案。

        缺任一槽 409 拒绝（部分槽不接受）；构建/几何非法（共线等）400 且
        会话保留（可继续采帧），旧档案与新 revision 均不受影响；成功清会话。
        """
        async with self._lock:
            session = self._require_session()
            self._require_task_idle()
            if not model_id:
                raise TrayProfileBuildError("托盘型号必填", status_code=400, reason="model_id_missing")
            world_slots = self._world_slots(session)
            if len(world_slots) != len(TRAY_PROFILE_SLOT_IDS):
                missing = ", ".join(slot_id for slot_id in TRAY_PROFILE_SLOT_IDS if slot_id not in session.observations)
                raise TrayProfileBuildError(
                    f"六槽未集齐（缺 {missing}），不接受部分槽建档", status_code=409, reason="incomplete_slots"
                )
            try:
                # builder 与 store 为同步文件 I/O（保存新 revision），不得在事件循环内阻塞
                profile = await asyncio.to_thread(
                    self._builder.build_from_observations,
                    world_slots,
                    model_id=model_id,
                    evidence_ids=tuple(session.evidence_ids),
                )
            except ValueError as exc:
                raise TrayProfileBuildError(str(exc), status_code=400, reason="invalid_observations") from exc
            self._session = None
            self._log("tray_profile", "tray_profile_committed", f"静态托盘构型档案已保存：revision {profile.revision}")
        return await asyncio.to_thread(self.status_view)

    async def cancel(self) -> dict[str, Any]:
        """丢弃会话（不产生任何档案/证据变更，任务运行中亦允许急停）；无会话 409。"""
        async with self._lock:
            self._require_session()
            self._session = None
            self._log("tray_profile", "tray_profile_cancel", "静态托盘构型建档会话已取消")
        return await asyncio.to_thread(self.status_view)


__all__ = ["TrayProfileBuildError", "TrayProfileBuildService", "TrayProfileBuildSession"]
