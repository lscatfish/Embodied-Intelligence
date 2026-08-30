# SPDX-License-Identifier: Apache-2.0
"""吸盘工具标定会话：杯尖水平偏心双触测量（issue #735，从相机标定序列拆出）。

领域归属：双触测的是**吸盘（工具）的位置外参** w——与垂直度 ΔR（姿态外参）同为
工具外参的正交分量（任务二文档 §3.2/§3.3），不属于相机标定。ADR 0024 期暂留在
``HOMOGRAPHY_SEQUENCE`` 是务实复用同一 anchor 触摸；本模块按插拔架构独立成会话
（与 verticality 同级的工具标定域）。

流程 = 显式动作序列 ``TOOL_SEQUENCE``（单步 ``CupTipDualTouchStep``，可选可跳过）：

- start（旁路，不占序列步）：用户已用示教器把吸盘贴到标定块顶面中心，点开始即
  GETPOSE 记录 anchor F（z 校验复用 ``calibration/anchor.py`` 公共原语，与
  homography 同口径），不移动机器人；
- tip（可选）：prepare 带 ``{"side": "pos"|"neg"}``——抬 50mm 余量转观察位
  rz ±45° 的 ΔR 校正姿态后自动下降回 anchor 接触高度（该 z 本就是接触 z，
  issue #734 就地自动化语义不变），未贴合可 z 向点动修正（会话内 jog 仅本步放行，
  仅平移）；confirm 记录一侧触摸，双触齐即解算 w 并落盘发布（done=True）；
  守卫拒收则清空重触；
- skip：显式发布 w=None（置零缺省回退，语义与 ADR 0023「未测量 = 置零」一致）。

持久化与失效链：w 落 ``ToolCalibrationStore``（``tool/math.py``），confirm 落盘 /
skip 置零 / 删除后触发 ``on_change``（组合根接失效链：放置校正样本与补偿经验按
指纹第三键 ``cup_eccentricity`` 自动作废）。会话状态与序列游标由本服务对象持有
（引擎不持久化，重启丢会话，与 homography 同语义）；断线恢复 marker 不需要——
会话运动是短暂触摸就位，无 verticality 的「持块悬空」安全风险。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any

from embodied_agent.calibration.anchor import AnchorRejectedError, record_anchor
from embodied_agent.calibration.jog import is_valid_jog_step_mm
from embodied_agent.calibration.sequence import CalibrationStep, SequenceError, SequenceRunner
from embodied_agent.calibration.tool.math import (
    CupEccentricityError,
    ToolCalibrationStore,
    solve_cup_eccentricity,
)
from embodied_agent.config import AppConfig
from robot_protocol.compensation_math import RigidCorrection, apply_correction
from robot_protocol.pose import RobotPose, rpy_to_quaternion

# 双触就位姿态（issue #658）：两触摸姿态相对观察位 rz 各偏 45°（相对彼此 90°）——
# 现场物理约束：从观察位直接转 90° 会撞相机/机械臂
TIP_TOUCH_YAW_OFFSET_RAD = math.pi / 4.0
# 双触就位高度：anchor 块顶上方的安全余量（先抬余量旋转再直降，避免带着旋转蹭块）
TIP_TOUCH_CLEARANCE_M = 0.05
# 触摸确认的 z 窗口：与 anchor 块顶接触高度的容许差（宽松挡「没降下去」，严丝合缝
# 由 solve 的双触 z 一致性守卫兜底）
TIP_TOUCH_Z_WINDOW_M = 0.008


class ToolStage(Enum):
    """服务级生命周期（无 marker 恢复态——重启丢会话，同 homography 语义）。"""

    IDLE = "idle"
    SEQUENCING = "sequencing"  # 内部态：序列进行中（对外 stage 由游标派生为步骤 id）
    COMPLETE = "complete"


class ToolCalibrationError(Exception):
    """工具标定会话层错误：路由转换为 HTTPException（status_code + detail 保持 API 契约）。"""

    def __init__(self, detail: Any, status_code: int = 400):
        super().__init__(str(detail))
        self.detail = detail
        self.status_code = status_code


@dataclass
class ToolSession:
    """一次工具标定会话的全量状态（序列步骤间显式传递的唯一通道，规范 §2.2 硬条款 1）。"""

    lifecycle: ToolStage = ToolStage.IDLE
    waypoint: str = ""
    anchor: dict | None = None  # start 旁路记录的法兰位姿 F {"x","y","z"}（米）
    tip_touches: dict[str, RobotPose] = field(default_factory=dict)  # "pos"/"neg" → 触摸法兰位姿
    tip_eccentricity_xy: tuple[float, float] | None = None  # 双触解算的杯尖水平偏心 w（米）
    error: str | None = None


@dataclass(frozen=True)
class ToolStepDeps:
    """tool 序列步骤依赖束（会话级注入；统一构造签名使 TOOL_SEQUENCE 可逐类实例化）。

    持久化不在步骤内（会话服务负责持久化入口）——步骤只做运动就位与解算，
    产物写 ctx 显式字段，由服务在游标推进后统一落盘 + 触发失效链。
    """

    robot: Any  # RobotService（位姿 I/O）
    waypoints: Any  # 点位查询（观察位 rz 基准）
    motion: Any  # HomographyMotion（双触就位移动，move_sweep）
    verticality_correction_provider: Callable[[], RigidCorrection | None] | None
    log: Callable[[str, str], None]  # (action, message) 日志回调


def _eccentricity_mm(w: tuple[float, float] | None) -> list[float] | None:
    """w 的展示投影（毫米，3 位小数）——confirm/skip/view 三处同一形状。"""
    return None if w is None else [round(v * 1000.0, 3) for v in w]


class CupTipDualTouchStep(CalibrationStep):
    """杯尖偏心双触（可选）：prepare 就位（side=pos/neg），confirm 记录触摸。

    prepare 命令臂抬 50mm 余量转 rz ±45° 的 ΔR 校正姿态后自动下降回 start 记录的
    anchor 接触高度（该 z 本就是接触 z，不再要求人工 z 向点动；未贴合可点动修正后
    再 confirm）；就位姿态与生产抓取同姿态族，解出的偏心才能直接进抓取回退。
    双触齐即解算 w 写 ctx（done=True 自动推进，落盘由服务收尾）；守卫拒收则清空
    重触（本步不完成）。skip = 显式置零发布（服务收尾写 None）。
    """

    id = "tip"
    label = "杯尖双触"
    skippable = True

    def __init__(self, deps: ToolStepDeps):
        self._deps = deps

    @staticmethod
    def _side(payload: dict | None) -> str:
        side = (payload or {}).get("side")
        if side not in ("pos", "neg"):
            raise ToolCalibrationError("side 必须为 pos（+45°）或 neg（−45°）")
        return side

    async def prepare(self, session: ToolSession, payload: dict | None = None) -> dict:
        deps = self._deps
        side = self._side(payload)
        if deps.robot is None:
            raise ToolCalibrationError("机器人服务未注入", status_code=503)
        obs = deps.waypoints.get(session.waypoint)
        sign = 1.0 if side == "pos" else -1.0
        yaw = obs.rz + sign * TIP_TOUCH_YAW_OFFSET_RAD
        qw, qx, qy, qz = rpy_to_quaternion(obs.rx, obs.ry, yaw)
        anchor = session.anchor
        pose = RobotPose(
            x=anchor["x"],
            y=anchor["y"],
            z=anchor["z"] + TIP_TOUCH_CLEARANCE_M,
            qw=qw,
            qx=qx,
            qy=qy,
            qz=qz,
        )
        correction = (
            deps.verticality_correction_provider() if deps.verticality_correction_provider is not None else None
        )
        if correction is not None:
            pose = apply_correction(pose, correction)
        await deps.motion.move_sweep(pose)
        # 自动下降回 start 记录的 anchor 接触高度（issue #734：该 z 本就是接触 z，
        # 不再要求人工 z 向点动）；先抬 50mm 余量旋转再直降，避免带着旋转蹭块
        await deps.motion.move_sweep(replace(pose, z=anchor["z"]))
        deps.log(
            "tool_tip_prepare",
            f"杯尖双触就位（{'+45°' if side == 'pos' else '−45°'}）：已自动下降到 anchor 接触高度 "
            f"{anchor['z'] * 1000:.1f}mm，请确认触摸（未贴合可 z 向点动修正后确认）",
        )
        return {"ok": True, "step": self.id, "side": side}

    async def confirm(self, session: ToolSession, payload: dict | None = None) -> dict:
        deps = self._deps
        side = self._side(payload)
        if deps.robot is None:
            raise ToolCalibrationError("机器人服务未注入", status_code=503)
        pose = await deps.robot.get_pose()
        anchor_z = session.anchor["z"]
        if abs(pose.z - anchor_z) > TIP_TOUCH_Z_WINDOW_M:
            raise ToolCalibrationError(
                f"未触到标定块顶面：当前 z={pose.z * 1000:.1f}mm 与 anchor 接触高度 "
                f"{anchor_z * 1000:.1f}mm 差 {abs(pose.z - anchor_z) * 1000:.1f}mm"
                f"（限 ±{TIP_TOUCH_Z_WINDOW_M * 1000:.0f}mm）——请 z 向点动到接触后再确认"
            )
        session.tip_touches[side] = pose
        deps.log(
            "tool_tip_touch",
            f"杯尖触摸记录（{'+45°' if side == 'pos' else '−45°'}）: "
            f"法兰=({pose.x * 1000:.1f},{pose.y * 1000:.1f},{pose.z * 1000:.1f})mm",
        )
        done = set(session.tip_touches) == {"pos", "neg"}
        if done:
            try:
                w = solve_cup_eccentricity(session.tip_touches["pos"], session.tip_touches["neg"])
            except CupEccentricityError as exc:
                session.tip_touches = {}
                deps.log("tool_tip_rejected", f"杯尖偏心解算拒收：{exc}")
                raise ToolCalibrationError(f"杯尖偏心解算拒收：{exc}——两次触摸已清空，请重新双触") from exc
            session.tip_eccentricity_xy = w
            deps.log(
                "tool_tip_solved",
                f"杯尖水平偏心解算: w=({w[0] * 1000:+.2f},{w[1] * 1000:+.2f})mm，"
                f"|w|={math.hypot(*w) * 1000:.2f}mm（落盘后进失效链指纹第三键）",
            )
        return {
            "ok": True,
            "done": done,
            "step": self.id,
            "side": side,
            "tip_touches": sorted(session.tip_touches.keys()),
            "tip_eccentricity_xy": _eccentricity_mm(session.tip_eccentricity_xy),
        }

    async def skip(self, session: ToolSession) -> dict:
        """跳过双触（可选步）：显式置零发布由服务收尾（store.save(None)）。"""
        self._deps.log(
            "tool_tip_skipped",
            "未测量杯尖偏心：发布置零缺省（吸盘明显偏心时抓取会带旋转性偏移，建议完成双触测量）",
        )
        return {
            "ok": True,
            "skipped": True,
            "step": self.id,
            "tip_eccentricity_xy": None,
        }

    def view(self, session: ToolSession) -> dict:
        return {
            "jog_allowed": True,
            "skippable": self.skippable,
            "tip_touches": sorted(session.tip_touches.keys()),
            "tip_eccentricity_xy": _eccentricity_mm(session.tip_eccentricity_xy),
        }


# 序列即数据（issue #672 期 3）：tool 流程的唯一声明——单步杯尖双触（可选；
# 领域归并垂直度等其它工具标定能力时在此追加步骤）。
TOOL_SEQUENCE: tuple[type[CalibrationStep], ...] = (CupTipDualTouchStep,)


class ToolCalibrationService:
    """杯尖偏心工具标定深模块（序列引擎形态）；REST adapter 只做请求校验和错误转换。

    会话状态（含 ``SequenceRunner`` 游标）由本服务对象持有：start 建会话并旁路记录
    anchor；序列推进经 ``prepare_step`` / ``confirm_step`` / ``skip_step``；旁路操作
    start / jog / cancel / end / delete_stored_eccentricity 不进序列（#672 裁决 4）。
    对外 ``stage`` 字段 = SEQUENCING 时游标派生（= 当前步骤 id tip），否则生命周期值。
    持久化入口集中在本服务（步骤零 I/O 持久化）：confirm 双触齐 / skip 置零 / 删除
    三条路径统一落盘 + 刷新缓存 + 锁外触发 ``on_change``（失效链）。
    """

    def __init__(
        self,
        *,
        robot=None,
        waypoints=None,
        store: ToolCalibrationStore,
        config: AppConfig,
        motion=None,
        is_task_busy: Callable[[], bool],
        verticality_correction_provider: Callable[[], RigidCorrection | None] | None = None,
        on_change: Callable[[], None] | None = None,
        logger=None,
    ) -> None:
        self._robot = robot
        self._waypoints = waypoints
        self._store = store
        self._config = config
        self._motion_manager = motion
        self._motion = None  # HomographyMotion：双触就位移动
        self._jog_motion = None  # PlacementMotion：会话内平移点动（z 向贴合修正）
        self._is_task_busy = is_task_busy
        # 垂直度校正提供者（issue #658）：双触就位姿态须与生产抓取同族（ΔR 右乘），
        # 解出的杯尖偏心才能直接进抓取回退；未注入/未标定按单位校正（与无 ΔR 生产一致）
        self._verticality_correction_provider = verticality_correction_provider
        self._on_change = on_change
        self._logger = logger
        # 热路径只读内存快照（同 verticality current_correction 惯例），发布/删除后刷新
        self._cached_record = self._store.load_record()
        self._session = ToolSession()
        self._runner: SequenceRunner | None = None
        self._lock = asyncio.Lock()

    # ─── 内部 ───

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("calibration", action, message)

    def _stage_value(self) -> str:
        """对外 stage 字段：序列进行中 = 游标派生（当前步骤 id），否则生命周期值。"""
        if self._session.lifecycle is ToolStage.SEQUENCING and self._runner is not None:
            return self._runner.current_id or "done"
        return self._session.lifecycle.value

    def _require_sequencing(self) -> ToolSession:
        if self._session.lifecycle is not ToolStage.SEQUENCING or self._runner is None or self._runner.current is None:
            raise ToolCalibrationError("当前不在工具标定会话中", status_code=409)
        return self._session

    def _build_sequence(self) -> tuple[CalibrationStep, ...]:
        """按 TOOL_SEQUENCE 实例化本会话步骤（会话级依赖 motion 随会话注入）。"""
        deps = ToolStepDeps(
            robot=self._robot,
            waypoints=self._waypoints,
            motion=self._motion,
            verticality_correction_provider=self._verticality_correction_provider,
            log=self._log,
        )
        return tuple(step_cls(deps) for step_cls in TOOL_SEQUENCE)

    def _aggregate(self, view: dict[str, Any]) -> dict[str, Any]:
        """就地补齐序列聚合（sequence/current/view）——runner 与会话同生命周期。"""
        if self._runner is None:
            view["sequence"] = []
            view["current"] = None
            view["view"] = {}
            return view
        aggregate = self._runner.view(self._session)
        view["sequence"] = aggregate["sequence"]
        view["current"] = aggregate["current"]
        view["view"] = aggregate["view"]
        return view

    def _teardown(self) -> None:
        """清会话（含序列游标）与运动引用——cancel / end 共用。"""
        self._session = ToolSession()
        self._runner = None
        self._motion = None
        self._jog_motion = None

    async def _publish(self, w: tuple[float, float] | None) -> None:
        """持久化入口：落盘 + 刷新缓存（失效链 on_change 由调用方在锁外触发）。"""
        await asyncio.to_thread(self._store.save, w)
        self._cached_record = self._store.load_record()
        self._session.lifecycle = ToolStage.COMPLETE
        self._motion = None
        self._jog_motion = None

    # ─── 状态出口 ───

    def _session_view_fields(self) -> dict[str, Any]:
        """会话字段（序列聚合前）：生命周期 + 双触进度。"""
        session = self._session
        return {
            "stage": self._stage_value(),
            "error": session.error,
            "active": session.lifecycle is ToolStage.SEQUENCING,
            "waypoint": session.waypoint or None,
            "anchor": session.anchor,
            "tip_touches": sorted(session.tip_touches.keys()),
            "tip_eccentricity_xy": _eccentricity_mm(session.tip_eccentricity_xy),
        }

    def session_view(self) -> dict[str, Any]:
        """会话视图 + 序列聚合（与 verticality ``/session`` 契约对齐）。"""
        return self._aggregate(self._session_view_fields())

    def status_view(self) -> dict[str, Any]:
        """状态全量（根 GET /tool）：会话字段 + 全局已落盘偏心状态（平铺）。"""
        record = self._cached_record
        w = (record or {}).get("cup_eccentricity_xy")
        view = self._session_view_fields()
        view.update(
            {
                "calibrated": w is not None,
                "stored_eccentricity_xy": (None if w is None else [round(float(v) * 1000.0, 3) for v in w]),
                "measured_at": (record or {}).get("measured_at"),
            }
        )
        return self._aggregate(view)

    def is_active(self) -> bool:
        return self._session.lifecycle is ToolStage.SEQUENCING

    # ─── 会话生命周期 ───

    async def start(self, *, waypoint: str) -> dict[str, Any]:
        """开始工具标定会话并旁路记录 anchor（不移动机器人）。

        用户已用示教器把吸盘贴到标定块顶面中心：点开始即 GETPOSE 记录当前法兰位为
        anchor F（双触的接触点基准），z 校验（比观察位低 anchor_min_drop_m）复用
        ``calibration/anchor.py`` 公共原语（与 homography 同口径），不过拒绝开始。
        """
        async with self._lock:
            if self._session.lifecycle is not ToolStage.IDLE:
                raise ToolCalibrationError("请先结束当前工具标定会话", status_code=409)
            if self._is_task_busy():
                raise ToolCalibrationError("任务进行中，无法标定", status_code=409)
            obs = self._waypoints.get(waypoint)
            if obs is None:
                raise ToolCalibrationError(f"点位 {waypoint} 未示教，请先在点位与校核页示教")
            if self._robot is None:
                raise ToolCalibrationError("机器人服务未注入", status_code=503)
            try:
                anchor = await record_anchor(self._robot, obs, min_drop_m=self._config.anchor_min_drop_m)
            except AnchorRejectedError as exc:
                self._log("tool_anchor_rejected", f"anchor 拒绝: {exc}")
                raise ToolCalibrationError(str(exc)) from exc
            if self._motion_manager is None:
                raise ToolCalibrationError("运动管理器未注入", status_code=503)
            self._session = ToolSession(lifecycle=ToolStage.SEQUENCING, waypoint=waypoint, anchor=anchor)
            try:
                # 双触就位移动走 HomographyMotion.move_sweep（与 homography 同族）；
                # 会话内平移点动走 PlacementMotion.jog_translation（z 向贴合修正），
                # start 时一并建立，cancel/完成发布释放
                self._motion = await self._motion_manager.start_homography()
                self._jog_motion = await self._motion_manager.start_placement()
            except Exception as exc:
                # 运动建立失败须对称清理（issue #758）：会话已置上，不清则悬挂
                self._teardown()
                raise ToolCalibrationError(f"运动会话建立失败：{exc}", status_code=503) from exc
            self._runner = SequenceRunner(self._build_sequence())
            self._log(
                "tool_start",
                f"工具标定开始: {waypoint}，anchor 记录 标定块世界=({anchor['x'] * 1000:.1f},"
                f"{anchor['y'] * 1000:.1f})mm，块顶接触高度={anchor['z']:.4f}m（未移动机器人）",
            )
        return self.status_view()

    # ─── 序列驱动（通用步骤端点的服务面）───

    async def prepare_step(self, step_id: str, payload: dict | None = None) -> dict[str, Any]:
        """当前步骤就位（tip 双触的 side 就位）；不推进游标。"""
        async with self._lock:
            session = self._require_sequencing()
            try:
                await self._runner.prepare_step(session, step_id, payload)
            except SequenceError as exc:
                raise ToolCalibrationError(str(exc)) from exc
            return self.status_view()

    async def confirm_step(self, step_id: str, payload: dict | None = None) -> dict[str, Any]:
        """确认推进：tip 步双触齐即解算 w（done=True）→ 落盘发布 + 失效链。

        收尾顺序：步骤内解算写 ctx → 服务落盘刷缓存 → COMPLETE（终态保留会话与
        runner，供结果展示与 end 收口）；失效链回调在锁外触发（verticality 同序）。
        """
        published: tuple[float, float] | None = None
        async with self._lock:
            session = self._require_sequencing()
            try:
                await self._runner.confirm_step(session, step_id, payload)
            except SequenceError as exc:
                raise ToolCalibrationError(str(exc)) from exc
            if self._runner.completed:
                published = session.tip_eccentricity_xy
                await self._publish(published)
            view = self.status_view()
        if self._runner is not None and self._session.lifecycle is ToolStage.COMPLETE and published is not None:
            if self._on_change is not None:
                self._on_change()  # 失效链：放置校正样本与补偿经验按指纹第三键作废
            self._log(
                "tool_eccentricity_published",
                f"杯尖偏心已落盘: w=({published[0] * 1000:+.2f},{published[1] * 1000:+.2f})mm，"
                "放置校正样本与补偿经验已按指纹作废",
            )
        return view

    async def skip_step(self, step_id: str) -> dict[str, Any]:
        """跳过当前可选步骤：显式发布 w=None（置零缺省回退）+ 失效链。"""
        skipped = False
        async with self._lock:
            session = self._require_sequencing()
            try:
                await self._runner.skip_step(session, step_id)
            except SequenceError as exc:
                raise ToolCalibrationError(str(exc)) from exc
            if self._runner.completed:
                skipped = True
                await self._publish(None)
            view = self.status_view()
        if skipped:
            if self._on_change is not None:
                self._on_change()
            self._log("tool_eccentricity_published", "杯尖偏心已置零发布（跳过双触），相关样本与经验按指纹作废")
        return view

    # ─── 旁路操作（不进序列）───

    async def jog(self, *, axis: str, direction: int, translation_step_mm: float) -> dict[str, Any]:
        """会话内平移点动：仅 tip 步骤放行（z 向下降即双触贴合修正）。

        运动走 PlacementMotion.jog_translation（与就位移动 ``_motion`` 分离，照
        plane/homography 同路径）；仅平移（axis x/y/z），步长须在步长表首尾闭区间内；
        返回当前位姿供前端回显。**jog 唯一入口为统一端点
        ``POST /api/motion/jog {module: "tool"}``**（hub.require 闸在端点层）。
        """
        async with self._lock:
            self._require_sequencing()
            if self._runner.current_id != "tip":
                raise ToolCalibrationError("当前步骤禁止点动：仅杯尖双触（tip）阶段可点动修正")
            if direction not in (-1, 1):
                raise ToolCalibrationError("direction 必须为 -1 或 1")
            if axis not in ("x", "y", "z"):
                raise ToolCalibrationError("axis 必须为 x/y/z（会话内点动仅平移）")
            if not is_valid_jog_step_mm(translation_step_mm):
                raise ToolCalibrationError("无效的平移步长")
            if self._jog_motion is None:
                raise ToolCalibrationError("运动会话未建立", status_code=409)
            if self._robot is None:
                raise ToolCalibrationError("机器人服务未注入", status_code=503)
            step_m = direction * translation_step_mm / 1000.0
            deltas = {"x": 0.0, "y": 0.0, "z": 0.0}
            deltas[axis] = step_m
            await self._jog_motion.jog_translation(deltas["x"], deltas["y"], deltas["z"])
            pose = await self._robot.get_pose()  # 当前位姿（GETPOSE）供前端回显
            self._log(
                "tool_jog",
                f"会话内点动 {axis} {direction:+d} × {translation_step_mm:.1f}mm（stage={self._stage_value()}）",
            )
            return {
                "ok": True,
                "stage": self._stage_value(),
                "pose": {"x": pose.x, "y": pose.y, "z": pose.z},
            }

    async def cancel(self) -> dict[str, Any]:
        """丢弃会话；未发布任何测量（已落盘的 w 不动）。"""
        async with self._lock:
            if self._session.lifecycle is ToolStage.IDLE:
                return self.status_view()
            self._teardown()
            self._log("tool_cancel", "工具标定已取消")
        return self.status_view()

    async def end(self) -> dict[str, Any]:
        """完成态收口（结果展示后离开页面）。"""
        async with self._lock:
            if self._session.lifecycle is not ToolStage.COMPLETE:
                raise ToolCalibrationError("当前会话不在完成态", status_code=409)
            self._teardown()
        return self.status_view()

    # ─── 已落盘数据删除 ───

    async def delete_stored_eccentricity(self, *, confirmed: bool) -> dict[str, Any]:
        """删除已保存的杯尖偏心；缓存与失效链一并刷新（二次确认 + 会话空闲守卫）。"""
        async with self._lock:
            if not confirmed:
                raise ToolCalibrationError("永久删除杯尖偏心需要二次确认", status_code=409)
            if self.is_active():
                raise ToolCalibrationError("会话进行中，无法删除杯尖偏心", status_code=409)
            await asyncio.to_thread(self._store.delete)
            self._cached_record = None
        if self._on_change is not None:
            self._on_change()  # 指纹键缺省化：相关样本与经验按指纹作废
        self._log("tool_eccentricity_deleted", "杯尖偏心已删除")
        return self.status_view()


__all__ = [
    "TOOL_SEQUENCE",
    "TIP_TOUCH_CLEARANCE_M",
    "TIP_TOUCH_YAW_OFFSET_RAD",
    "TIP_TOUCH_Z_WINDOW_M",
    "CupTipDualTouchStep",
    "ToolCalibrationError",
    "ToolCalibrationService",
    "ToolSession",
    "ToolStage",
    "ToolStepDeps",
]
