# SPDX-License-Identifier: Apache-2.0
"""平面标定会话服务（issue #649 模块 2；#660/#661 全触摸化；#672 期 3 序列引擎形态；
issue #1332 平面基准直触化）：盘面 + 台面触摸标定。

前置：模块 1（相机模型）已发布——会话启动时校验，未发布明确报「请先完成相机模型标定」。

平面基准语义（issue #1332 / ADR 0030）：裸工作台面与托盘槽面**各自单点一次直接
接触**建立平面基准（台面足够平整，不要求空间多点拟合或同点重复三次）；不存在
「标定块顶面接触 − 块高」的推导——标定块高度不定，触点只作相机模型参考锚。这两个
接触值是固定场景平面基准，不代表任何物块实例高度；方块高度一律由多目逐实例测量
（vision/multiview.py）。

流程 = 显式动作序列 ``PLANE_SEQUENCE``（issue #672 期 3 PR-B，序列即数据）：
``slot`` 盘面步（必需多点步）→ ``table`` 台面步（必需多点步）。步骤 id 与旧
phase 值一致（slot/table），游标派生 phase 保持前端语义连续。多点步 confirm
载荷 ``{"action": "touch"}`` 承载触摸入账（唯一子动作；拍照/网格扫交叉校验已随
单目估高链退役，issue #1333 裁决见 #1332）；缺省 confirm = 阶段完成确认
（slot 步即盘面确认、table 步即台面确认：sanity 台面 ≥ 盘面 − 3mm 只警告不阻断，
``store.update_plane_archives`` 写入并热更新，沿 publish 既有通知机制，指纹变化
一次失效链触发一次）。

会话状态与序列游标由 ``PlaneCalibrationService`` 持有（引擎不持久化，重启丢会话，
#672 裁决 4/6）；旁路操作 start / jog / cancel / status 不进序列（裁决 3/4）。
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np

from embodied_agent.calibration.jog import is_valid_jog_step_mm
from embodied_agent.calibration.plane.collector import PlaneSampleCollector
from embodied_agent.calibration.plane.errors import PlaneCalibrationError
from embodied_agent.calibration.sequence import CalibrationStep, SequenceError, SequenceRunner
from embodied_agent.camera.store import CameraModelStore, PlaneArchives, StoredCameraModel
from embodied_agent.config import AppConfig
from robot_protocol.pose import RobotPose, quaternion_angle_deg
from robot_protocol.waypoint_names import SOURCE_AREA_OBS, TARGET_AREA_OBS

# 台面 sanity 余量（米）：台面 ≥ 盘面 − 3mm 即警告「托盘还没撤走/不在源区台面」
SANITY_TABLE_MARGIN_M = 0.003


@dataclass
class PlaneCalibrationSession:
    """一次平面标定会话的全量状态（序列步骤间的唯一传递通道，规范 §2.2 硬条款 1）。

    阶段由序列游标派生（当前步骤 id = slot/table，完成即 done），不再落显式字段。
    """

    stored: StoredCameraModel  # 模块 1 已发布模型的不可变快照（reference_pose 取自这里）
    slot_waypoint: str = TARGET_AREA_OBS  # 阶段 A 观察位（= 模块 1 标定观察位，按 reference_pose 反查，会话内一致）
    table_waypoint: str = SOURCE_AREA_OBS  # 阶段 B 观察位（源区台面）
    slot_touch_samples: list[float] = field(default_factory=list)  # 盘面触摸 z（米，issue #660/#1332 存档来源）
    table_touch_samples: list[float] = field(default_factory=list)  # 裸台面触摸 z（米，直接接触）
    warnings: list[str] = field(default_factory=list)
    # 计算结果
    slot_floor_touch_z: float | None = None
    table_touch_z: float | None = None

    def view(self) -> dict:
        return {
            "active": True,
            "slot_touch_count": len(self.slot_touch_samples),
            "table_touch_count": len(self.table_touch_samples),
            "warnings": list(self.warnings),
            "slot_floor_touch_z": self.slot_floor_touch_z,
            "table_touch_z": self.table_touch_z,
        }


@dataclass
class PlaneStepDeps:
    """plane 序列步骤共享依赖束（会话级：collector 随会话重建注入）。

    统一构造签名使 ``PLANE_SEQUENCE`` 可被逐类实例化（序列即数据）；步骤零会话
    状态——全部会话状态在 ``PlaneCalibrationSession``（ctx）上。
    """

    robot: Any  # RobotService（位姿 I/O）
    waypoints: Any  # 点位查询
    config: AppConfig  # anchor_min_drop 触摸入账校验
    store: CameraModelStore  # 全局相机模型存储（组合根唯一实例）
    collector: "PlaneSampleCollector"  # 触摸入账协作者（单点实现）
    log: Callable[[str, str], None]  # (action, message) 日志回调


class PlaneStep(CalibrationStep):
    """plane 序列步骤基类：统一持依赖束（构造签名一致，序列可按类实例化）。"""

    def __init__(self, deps: PlaneStepDeps):
        self._deps = deps


class PlanePhaseStep(PlaneStep):
    """阶段步（必需多点步）：confirm 载荷 ``{"action"}`` 分派子动作逐次推进。

    - ``touch``：触摸入账（存档唯一来源，issue #660/#661/#1332 直触基准）；
    - 缺省（无 action）：阶段完成确认（``_finish_phase``，done=True 推进游标）。

    子动作 done=False（多点步逐次推进，不推进游标）；阶段身份 ``phase`` 由
    子类声明，作为采样协作者的显式参数（非会话隐式状态）。
    """

    phase: str = ""  # "slot" | "table"——阶段身份（采样判据）

    async def confirm(self, session: PlaneCalibrationSession, payload: dict | None = None) -> dict:
        action = (payload or {}).get("action")
        if action is None:
            result = await self._finish_phase(session)
        elif action == "touch":
            result = await self._deps.collector.touch(session, self.phase)
        else:
            raise PlaneCalibrationError(
                f"未知子动作: {action}（当前仅支持: touch；缺省为阶段完成确认——拍照/网格扫已随单目估高退役，issue #1332）"
            )
        result.setdefault("done", False)
        result["step"] = self.id
        return result

    async def _finish_phase(self, session: PlaneCalibrationSession) -> dict:
        raise NotImplementedError  # 子类实现（slot/table 阶段完成语义）


class SlotBottomStep(PlanePhaseStep):
    """盘面步（阶段 A，必需多点步）：触摸入账存档，缺省确认 = 盘面确认。

    确认语义：盘面 = 触摸中位（单点一次接触即合法，多点取中位吸收单次误触）。
    无触摸样本时显式拒绝（触摸是唯一存档来源，本步不完成、游标不动）。
    """

    id = "slot"
    label = "盘面标定"
    phase = "slot"
    skippable = False

    async def _finish_phase(self, session: PlaneCalibrationSession) -> dict:
        deps = self._deps
        if not session.slot_touch_samples:
            raise PlaneCalibrationError("还没有任何盘面触摸样本，请点动下降轻触盘面任意空位后「记录触摸」")
        slot_floor = float(np.median(session.slot_touch_samples))
        session.slot_floor_touch_z = slot_floor
        deps.log(
            "plane_calibration_confirm_slots",
            f"盘面确认: {slot_floor:.4f}m（{len(session.slot_touch_samples)} 次触摸），进入阶段 B（撤走托盘，轻触裸台面）",
        )
        return {"ok": True, "done": True, "step": self.id, **session.view()}

    def view(self, session: PlaneCalibrationSession) -> dict:
        return {
            "jog_allowed": True,
            "skippable": self.skippable,
            "slot_touch_count": len(session.slot_touch_samples),
        }


class TableStep(PlanePhaseStep):
    """台面步（阶段 B，必需多点步）：直接触摸裸台面，缺省确认 = 台面确认并发布。

    确认语义（issue #1332）：台面 = 裸台面触摸中位**直接存档**——不再经由
    「标定块顶面触摸 − 块高」推导（标定块高度不定，块高语义已归多目测量）；
    单点一次接触即合法。sanity（台面 ≥ 盘面 −3mm）警告不阻断；
    ``store.update_plane_archives`` 写入并热更新（沿 publish 既有通知机制，
    指纹变化一次失效链触发一次）。无触摸样本时显式拒绝（本步不完成、游标
    不动）；写盘失败同样不完成（会话保留可重试）。发布成功后会话由服务
    teardown（终态）。
    """

    id = "table"
    label = "台面标定"
    phase = "table"
    skippable = False

    async def _finish_phase(self, session: PlaneCalibrationSession) -> dict:
        deps = self._deps
        if not session.table_touch_samples:
            raise PlaneCalibrationError("还没有任何台面触摸样本，请撤走托盘、点动下降轻触裸台面后「记录触摸」")
        table_touch = float(np.median(session.table_touch_samples))
        session.table_touch_z = table_touch
        if table_touch >= session.slot_floor_touch_z - SANITY_TABLE_MARGIN_M:
            session.warnings.append(
                f"台面 {table_touch * 1000:.1f}mm 高于盘面 −3mm（盘面 {session.slot_floor_touch_z * 1000:.1f}mm），"
                "台面高于盘面，托盘可能还没撤走/未接触裸台面"
            )
        archives = PlaneArchives(
            slot_floor_touch_z=session.slot_floor_touch_z,
            table_touch_z=table_touch,
        )
        try:
            stored = await asyncio.to_thread(deps.store.update_plane_archives, archives)
        except ValueError as exc:
            raise PlaneCalibrationError(str(exc)) from exc
        deps.log(
            "plane_calibration_confirm_table",
            f"平面存档已发布: 盘面 {session.slot_floor_touch_z:.4f}m，台面 {table_touch:.4f}m"
            f"（已热更新，指纹 {stored.fingerprint[:8]}…）",
        )
        return {
            "ok": True,
            "done": True,
            "step": self.id,
            "published": True,
            "fingerprint": stored.fingerprint,
            "slot_floor_touch_z": session.slot_floor_touch_z,
            "table_touch_z": table_touch,
            "warnings": session.warnings,
        }

    def view(self, session: PlaneCalibrationSession) -> dict:
        return {
            "jog_allowed": True,
            "skippable": self.skippable,
            "table_touch_count": len(session.table_touch_samples),
            "slot_floor_touch_z": session.slot_floor_touch_z,
        }


# 序列即数据（issue #672 期 3 PR-B）：plane 流程的唯一声明——盘面步 → 台面步，
# 删/换一步只改本元组；两步均必需（触摸是存档唯一来源，无可选增强件）。
PLANE_SEQUENCE: tuple[type[PlanePhaseStep], ...] = (
    SlotBottomStep,
    TableStep,
)


class PlaneCalibrationService:
    """平面标定深模块（序列引擎形态，issue #672 期 3 PR-B）；REST adapter 只做请求校验和错误转换。

    会话状态（含 ``SequenceRunner`` 游标）由本服务对象持有：start 建会话并按
    ``PLANE_SEQUENCE`` 实例化步骤；序列推进经 ``prepare_step`` / ``confirm_step``
    / ``skip_step``。旁路操作（start/cancel/jog）不进序列，留在本服务（裁决 3/4）。
    ``phase`` 字段语义由游标派生（= 当前步骤 id slot/table，序列完成为 done），
    步骤 id 与旧 phase 值一致，前端语义连续。

    依赖经构造注入：robot、waypoints（源区观察位取值）、config（触摸入账校验）、
    motion（运动管理器——会话运动会话建立）、logger（None 则静默）、
    camera_model_store（必填——issue #401 实例归一，发布后的热更新经 store
    订阅机制驱动）。
    """

    def __init__(
        self,
        *,
        robot,
        waypoints,
        config: AppConfig | None = None,
        motion=None,
        logger=None,
        camera_model_store: CameraModelStore,
    ):
        self._robot = robot
        self._waypoints = waypoints
        self._config = config
        self._motion_manager = motion
        self._motion = None  # HomographyMotion：会话运动（jog 建立用）
        self._jog_motion = None  # PlacementMotion：平移点动
        self._logger = logger
        self._store = camera_model_store
        self._session: PlaneCalibrationSession | None = None
        self._runner: SequenceRunner | None = None
        self._operation_lock = asyncio.Lock()

    # ─── 内部 ───

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    def _require_session(self) -> PlaneCalibrationSession:
        if self._session is None:
            raise PlaneCalibrationError("未开始平面标定会话")
        return self._session

    def _current_step_id(self) -> str | None:
        """当前步骤 id（会话存活期间 runner 与会话同建同清）。"""
        if self._runner is None:
            return None
        return self._runner.current_id

    def _build_sequence(self) -> tuple[PlaneStep, ...]:
        """按 PLANE_SEQUENCE 实例化本会话步骤（会话级依赖 collector 随会话注入）。"""
        deps = PlaneStepDeps(
            robot=self._robot,
            waypoints=self._waypoints,
            config=self._config,
            store=self._store,
            collector=PlaneSampleCollector(
                robot=self._robot,
                waypoints=self._waypoints,
                config=self._config,
                log=self._log,
            ),
            log=self._log,
        )
        return tuple(step_cls(deps) for step_cls in PLANE_SEQUENCE)

    def _aggregate_view(self, session: PlaneCalibrationSession, result: dict | None = None) -> dict:
        """聚合游标派生字段（phase/sequence/current/view）——前端步骤条与相位语义连续。

        result 为 None 时基于 ``session.view()`` 新建；否则原地补齐并返回。
        """
        if result is None:
            result = session.view()
        result["phase"] = self._current_step_id() or "done"
        aggregate = self._runner.view(session)
        result["sequence"] = aggregate["sequence"]
        result["current"] = aggregate["current"]
        result["view"] = aggregate["view"]
        return result

    def _decorate(self, result: dict) -> dict:
        """补游标派生字段（phase/sequence/current/view）——前端步骤条与相位语义连续。"""
        return self._aggregate_view(self._session, result)

    def _teardown(self) -> None:
        """清会话（含序列游标）与运动引用——序列完成（台面发布）/ cancel 共用。"""
        self._session = None
        self._runner = None
        self._motion = None
        self._jog_motion = None

    def _find_observation_waypoint(self, target: RobotPose) -> str | None:
        """按位姿反查示教点位名（模块 1 标定观察位，供阶段 A 触摸校验用）。

        reference_pose 落盘时四元数被归一化，与示教原始位姿存在微小浮点差，故容差
        比较；非默认观察位标定时不落到默认 waypoint 的档案。
        """
        if not hasattr(self._waypoints, "list_all"):
            return None
        for name in self._waypoints.list_all():
            pose = self._waypoints.get(name)
            if pose is None:
                continue
            if self._pose_close(pose, target):
                return name
        return None

    @staticmethod
    def _pose_close(pose: RobotPose, target: RobotPose) -> bool:
        """位姿接近（1mm / 1° 容差）：reference_pose 与示教观察位同源比对。"""
        if max(abs(pose.x - target.x), abs(pose.y - target.y), abs(pose.z - target.z)) >= 1e-3:
            return False
        return quaternion_angle_deg(pose.quaternion, target.quaternion) < 1.0

    # ─── 会话 ───

    def session_view(self) -> dict:
        """会话全量状态（前端切页恢复用；无会话时 active=False）。

        含序列聚合（sequence/current/view，#672 期 3）与游标派生 phase。
        """
        if self._session is None:
            return {"active": False}
        return self._aggregate_view(self._session)

    async def start(self, *, force: bool = False) -> dict:
        """开始平面标定会话（不移动机器人）。

        前置校验：模块 1 相机模型已发布（store.load() 非 None），否则明确报
        「请先完成相机模型标定」——这是前置缺失，不是兜底。
        """
        async with self._operation_lock:
            if self._session is not None and not force:
                raise PlaneCalibrationError(
                    {"message": "已有进行中的平面标定会话", "session": self.session_view()}, status_code=409
                )
            stored = await asyncio.to_thread(self._store.load)
            if stored is None:
                raise PlaneCalibrationError("请先完成相机模型标定（模块 1），再开始平面标定")
            if self._motion_manager is None:
                raise PlaneCalibrationError("运动管理器未注入", status_code=503)
            self._motion = await self._motion_manager.start_homography()
            self._jog_motion = await self._motion_manager.start_placement()
            # 阶段 A 观察位 = 模块 1 标定观察位（按 reference_pose 反查示教点位）
            slot_waypoint = self._find_observation_waypoint(stored.model.reference_pose) or TARGET_AREA_OBS
            self._session = PlaneCalibrationSession(
                stored=stored,
                slot_waypoint=slot_waypoint,
            )
            self._runner = SequenceRunner(self._build_sequence())
            self._log(
                "plane_calibration_start",
                "平面标定开始: 阶段 A 盘面（请撤走托盘上所有物块，轻触盘面任意空位）→ 阶段 B 裸台面",
            )
            return {"ok": True, "phase": "slot"}

    # ─── 序列驱动（issue #672 期 3：通用步骤端点的服务面）───

    async def prepare_step(self, step_id: str, payload: dict | None = None) -> dict:
        """当前步骤就位（plane 两步均为人工点动就位，基类缺省无操作）；不推进游标。

        会话守卫在锁内（issue #1053）：与 cancel 的 teardown 同临界区。
        """
        async with self._operation_lock:
            session = self._require_session()
            try:
                result = await self._runner.prepare_step(session, step_id, payload)
            except SequenceError as exc:
                raise PlaneCalibrationError(str(exc)) from exc
            result = self._decorate(result)
            return result

    async def confirm_step(self, step_id: str, payload: dict | None = None) -> dict:
        """确认推进（多点步载荷 action 分派子动作、缺省为阶段完成确认）；序列完成（台面发布）时清会话。

        会话守卫在锁内（issue #1053），理由同 ``prepare_step``。
        """
        async with self._operation_lock:
            session = self._require_session()
            try:
                result = await self._runner.confirm_step(session, step_id, payload)
            except SequenceError as exc:
                raise PlaneCalibrationError(str(exc)) from exc
            result = self._decorate(result)
            if self._runner.completed:
                self._teardown()
            return result

    async def skip_step(self, step_id: str) -> dict:
        """跳过当前可选步骤（plane 两步均必需，基类拒绝）。"""
        async with self._operation_lock:
            session = self._require_session()
            try:
                result = await self._runner.skip_step(session, step_id)
            except SequenceError as exc:
                raise PlaneCalibrationError(str(exc)) from exc
            result = self._decorate(result)
            if self._runner.completed:
                self._teardown()
            return result

    # ─── 旁路操作（#672 裁决 3/4：不进序列）───

    async def jog(self, *, axis: str, direction: int, translation_step_mm: float) -> dict:
        """平移点动（仅 x/y/z，复用垂直度尖点平移步长表；旋转不提供，朝向锁死）。

        两阶段（slot/table）均放行：触摸就位依赖人工点动下降（z 向）与换位（x/y 向）。
        """
        async with self._operation_lock:
            self._require_session()
            if direction not in (-1, 1):
                raise PlaneCalibrationError("direction 必须为 -1 或 1")
            if axis not in ("x", "y", "z"):
                raise PlaneCalibrationError("axis 必须为 x/y/z（平面标定点动仅平移）")
            if not is_valid_jog_step_mm(translation_step_mm):
                raise PlaneCalibrationError("无效的平移步长")
            if self._jog_motion is None:
                raise PlaneCalibrationError("运动会话未建立", status_code=409)
            step_m = direction * translation_step_mm / 1000.0
            deltas = {"x": 0.0, "y": 0.0, "z": 0.0}
            deltas[axis] = step_m
            await self._jog_motion.jog_translation(deltas["x"], deltas["y"], deltas["z"])
            self._log("plane_calibration_jog", f"点动 {axis} {direction:+d} × {translation_step_mm:.1f}mm")
            return {"ok": True, "phase": self._current_step_id() or "done"}

    async def cancel(self) -> dict:
        """等待在途原子操作结束后丢弃会话；不写入任何存档。"""
        async with self._operation_lock:
            if self._session is None:
                return {"ok": True, "active": False}
            self._teardown()
            self._log("plane_calibration_cancel", "平面标定已取消")
            return {"ok": True, "active": False}


__all__ = [
    "PLANE_SEQUENCE",
    "PlaneCalibrationError",
    "PlaneCalibrationService",
    "PlaneCalibrationSession",
    "PlanePhaseStep",
    "PlaneStep",
    "PlaneStepDeps",
    "SlotBottomStep",
    "TableStep",
]
