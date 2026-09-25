# SPDX-License-Identifier: Apache-2.0
"""仿真机械臂运动执行器（issue #481，deep module）。

容纳从 `net/robot_server` 迁出的全部运动语义：五档运动档案与时长模型、插值步进
（位置线性 + 四元数 slerp）、碰撞钳制回退、STOP 与运动串行锁、`time_scale`/
`step_hz` 构造参数。TCP 服务端（`net/robot_server`）变薄为 adapter：解析命令后调
`MotionExecutor.move_to`，把 `MotionOutcome` 映射回协议串；GRIP/RELEASE/LIGHT/
GETPOSE 等非运动语义不进本模块。后续 issue #457（Web 面板机械臂按钮）复用本
执行器，与 TCP 通道共用同一运动语义。

关键语义：

- `time_scale`（构造参数，默认 1.0 = 真机速度）：时间加速因子，运动墙钟时长除以
  它，供测试/调试加速；不影响距离/速度表语义，只压缩墙钟时长。
- 插值：位置线性；姿态 slerp（最短路径）。transform/ 与 robot_protocol.pose 均无
  现成四元数球面插值，本模块写最小实现（见 `_slerp` 注释）。
- **碰撞钳制（issue #444 票 06）**：运动插值每步写入 move_flange 后调
  SimWorld.check_motion_collision 判定引擎接触——发生碰撞（吸盘/被吸方块 vs
  方块/板/台面的非预期穿透；正常轴向下探被方块顶住/放置块底触板由弹簧吸收豁免）
  则回退到**碰撞前最后无穿透位姿**（截停点）并以 `status="clamped"` 返回；TCP
  层按到位语义回 OK（协议零改动、永不回错误码，ADR 0019 决策 5）。超限（穿透/
  力超 simulator.yaml `collision` 节阈值）由调用方决定落日志位置（net/robot_server
  保留现有 sim 内部日志，不进任何协议响应）。
- STOP：`stop()` 取消在途运动——在途 `move_to` 回 `status="stopped"`；运动外调用
  幂等，且不影响后续运动（下一次 move_to 开始时清除 STOP 事件）。
- 工作半径预检：越界在启动运动前失败（`status="out_of_radius"`，真机 IK_FAIL
  不动机械臂）；直线插值路径在半径球内是凸的，端点合法即全程合法。
- **端点执行误差（实机对齐，2026-09-25）**：`execution_error_sigma_m > 0` 时每次
  运动末端落点附加零均值高斯散布（平移三轴独立，专用种子可复现）。实测依据：
  9/24–9/25 实机日志 652 对命令/GETPOSE 端点差 |ΔXY|≤0.141mm、零均值无漂移
  （日志 0.1mm 量化位下界），σ=0.03mm/轴复现实测分布；σ=0（默认）恒等——CI/
  物理锁测试的精确到位口径不变，验证 rig 显式开启。

并发模型：运动命令由锁串行化（后到者排队），STOP 经共享事件打断在途运动，
不需要任务取消。场景级重建/重摆（rematerialize、载入布局、随机、重置）经
`exclusive_window` 独占同一把锁——「无在途运动」由持锁事实保证，「查 busy →
await 让位 → 重建」之间的 await 缝隙从执行器源上闭合（issue #1098）。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import random
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Literal

from robot_protocol.pose import RobotPose
from simulator.world.world import WORK_RADIUS, MotionCollision, SimWorld

logger = logging.getLogger(__name__)

# 五档运动档案：(挡位, 关节速度, 关节加速度, 末端速度, 末端加速度)，数值沿用冒烟服务
MOTION_PROFILES: tuple[tuple[str, float, float, float, float], ...] = (
    ("VERY_SLOW", 0.05, 0.075, 0.025, 0.05),
    ("SLOW", 0.10, 0.15, 0.05, 0.10),
    ("MEDIUM", 0.20, 0.30, 0.10, 0.20),
    ("FAST", 0.40, 0.60, 0.20, 0.40),
    ("VERY_FAST", 0.80, 1.20, 0.40, 0.80),
)
_PROFILE_BY_GEAR = {name: (joint_v, joint_a, end_v, end_a) for name, joint_v, joint_a, end_v, end_a in MOTION_PROFILES}

# 插值步进频率（仿真时间轴，Hz）：步进数 = ceil(仿真时长 × step_hz)
DEFAULT_STEP_HZ = 20.0


class _MotionStoppedError(Exception):
    """在途运动被 STOP 取消。"""


def normalize_quaternion(q: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """归一化四元数；零四元数非法（调用方按协议映射 BAD_ARGS）。"""
    norm = math.sqrt(sum(c * c for c in q))
    if norm < 1e-12:
        raise ValueError("归一化四元数模长为零")
    return (q[0] / norm, q[1] / norm, q[2] / norm, q[3] / norm)


def _slerp(
    q0: tuple[float, float, float, float], q1: tuple[float, float, float, float], t: float
) -> tuple[float, float, float, float]:
    """四元数球面线性插值（最短路径）。

    transform/ 与 robot_protocol.pose 均无现成 slerp，此处为最小实现：点积为负时翻转
    q1 取最短弧；近乎同向（sinθ→0）退化为线性插值后归一化，避免数值爆炸。
    输入必须已归一化；t∈[0,1]，端点直接返回原值保证到位精确。
    """
    if t <= 0.0:
        return q0
    if t >= 1.0:
        return q1
    dot = sum(a * b for a, b in zip(q0, q1, strict=True))
    if dot < 0.0:
        q1 = (-q1[0], -q1[1], -q1[2], -q1[3])
        dot = -dot
    if dot > 0.9995:
        return normalize_quaternion(tuple(a + t * (b - a) for a, b in zip(q0, q1, strict=True)))
    theta = math.acos(min(dot, 1.0))
    sin_theta = math.sin(theta)
    wa = math.sin((1.0 - t) * theta) / sin_theta
    wb = math.sin(t * theta) / sin_theta
    return (wa * q0[0] + wb * q1[0], wa * q0[1] + wb * q1[1], wa * q0[2] + wb * q1[2], wa * q0[3] + wb * q1[3])


def _quaternion_angle(q0: tuple[float, float, float, float], q1: tuple[float, float, float, float]) -> float:
    """两单位四元数间的旋转夹角（弧度，最短路径）。"""
    dot = abs(sum(a * b for a, b in zip(q0, q1, strict=True)))
    return 2.0 * math.acos(min(dot, 1.0))


@dataclass(frozen=True)
class MotionOutcome:
    """一次 move_to 的最终结果（值对象）。

    - status：completed（到位）/ stopped（STOP 打断）/ clamped（碰撞钳制截停）/
      out_of_radius（工作半径越界，未启动运动）；
    - final_pose：结束时世界法兰位姿（clamped = 碰撞前最后无穿透位姿，截停点；
      stopped/out_of_radius = 当前法兰，未变位到目标）；
    - collision：clamped 时携带碰撞信息（含是否超限），其余状态为 None。
    """

    status: Literal["completed", "stopped", "clamped", "out_of_radius"]
    final_pose: RobotPose
    collision: MotionCollision | None = None


class MotionExecutor:
    """仿真机械臂运动执行器：插值运动到目标位姿的单一实现（deep module）。

    `time_scale`（默认 1.0 = 真机速度）：时间加速因子，运动墙钟时长除以它；
    `step_hz` 为插值步进频率（仿真时间轴）。世界由调用方注入（与 net/robot_server /
    未来面板共用同一 SimWorld 实例）。
    """

    def __init__(
        self,
        world: SimWorld,
        time_scale: float = 1.0,
        *,
        step_hz: float = DEFAULT_STEP_HZ,
        execution_error_sigma_m: float = 0.0,
        execution_error_seed: int = 0,
    ) -> None:
        if time_scale <= 0:
            raise ValueError(f"time_scale 必须为正: {time_scale}")
        if step_hz <= 0:
            raise ValueError(f"step_hz 必须为正: {step_hz}")
        if execution_error_sigma_m < 0:
            raise ValueError(f"execution_error_sigma_m 不能为负: {execution_error_sigma_m}")
        self._world = world
        self._time_scale = time_scale
        self._step_hz = step_hz
        # 端点执行误差（模块 docstring「实机对齐」节）：专用 RNG 序列，种子固定
        # 则误差序列随执行序确定（同配置可比/可复现）
        self._execution_error_sigma_m = execution_error_sigma_m
        self._execution_rng = random.Random(execution_error_seed)
        # 运动串行化锁与 STOP 事件：运动命令排队执行，STOP 打断在途那一个
        self._motion_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()

    @property
    def time_scale(self) -> float:
        """时间加速因子（供启动日志等读取，单一数据源）。"""
        return self._time_scale

    @property
    def busy(self) -> bool:
        """运动锁占用中为 True（issue #469）：在途运动正在写引擎，或场景写入正经
        `exclusive_window` 独占（issue #1098）——两者都意味着引擎场景不可重建。

        供工具头安装参数调参等端点做「运动中拒调」快速失败判定（409）；正确性
        由 `exclusive_window` 的持锁事实保证（快照检查与获锁之间无调度点）。
        只读属性、只增不改——运动串行化/STOP 语义不受影响，TCP 协议零改动。
        """
        return self._motion_lock.locked()

    @contextlib.asynccontextmanager
    async def exclusive_window(self) -> AsyncIterator[None]:
        """场景写入独占窗口：持运动锁执行引擎场景重建/重摆（rematerialize、载入
        布局、随机、重置，issue #1098）。

        消费者旧写法「查 busy → await 让位（停 yaw 动画等）→ 重建」在让位处让出
        事件循环，TCP 运动可在窗口内获锁启动插值，重建抽掉其脚下状态——本窗口把
        「无在途运动」变成持锁事实：窗口内新 `move_to` 在锁外排队不启动，窗口
        释放后从重建后的世界取起点续跑；busy 快照检查与本窗口获锁之间无调度点
        （锁空闲时 acquire 同步完成），检查通过后不可能再撞入新运动。

        窗口内调用方自行令 yaw 动画让位（`YawAnimator.stop_and_wait`；锁序
        motion → anim 单向，无死锁）；**窗口内不得再调 `move_to` 或本窗口**
        （同任务重入本锁即死锁）。
        """
        async with self._motion_lock:
            yield

    async def move_to(self, target: RobotPose, gear: str) -> MotionOutcome:
        """插值运动到目标位姿，返回最终结果（值对象）。

        碰撞钳制（issue #444 票 06）：每步插值写入 move_flange 后调
        SimWorld.check_motion_collision 判定非预期接触。发生碰撞则回退到**碰撞前
        最后无穿透位姿**（上一步已提交且通过判定的插值位姿 = 截停点）并以
        status="clamped" 返回——TCP 层按到位语义回 OK（ADR 0019 决策 5，永不回
        错误码）；超限（穿透/力超阈值）由调用方决定落日志。正常轴向下探（弹簧
        行程内）由豁免不触发钳制。
        """
        # 工作半径预检：越界应在启动运动前失败（真机 IK_FAIL 不动机械臂）；
        # 直线插值路径在半径球内是凸的，端点合法即全程合法，最终校验仍以
        # SimWorld.move_flange 为准（每步都过它的校验）
        if math.sqrt(target.x**2 + target.y**2 + target.z**2) > WORK_RADIUS:
            return MotionOutcome(status="out_of_radius", final_pose=self._world.toolhead.flange)
        async with self._motion_lock:
            self._stop_event.clear()
            start = self._world.toolhead.flange
            # 实际落点 = 命令 + 端点执行误差（σ=0 时恒等）；路径沿命令直线、
            # 落点带散布——GETPOSE/世界簿记读实际落点，与实机控制器口径一致
            settled = self._settled_target(target)
            try:
                joint_velocity, _, end_velocity, _ = _PROFILE_BY_GEAR[gear]
            except KeyError as exc:
                raise ValueError(f"未知运动挡位: {gear}") from exc
            distance = math.dist((start.x, start.y, start.z), (settled.x, settled.y, settled.z))
            angle = _quaternion_angle(normalize_quaternion(start.quaternion), settled.quaternion)
            # 时长模型：线距离/末端速度 与 姿态变化/关节速度 取大者；time_scale 只压缩墙钟
            sim_duration = max(distance / end_velocity, angle / joint_velocity)
            wall_duration = sim_duration / self._time_scale
            steps = max(1, math.ceil(sim_duration * self._step_hz))
            step_wall = wall_duration / steps
            q0 = normalize_quaternion(start.quaternion)
            q1 = settled.quaternion
            # 碰撞前最后无穿透位姿（截停回退目标）：每步通过钳制判定后更新
            prev_pose = start
            try:
                for i in range(1, steps + 1):
                    if self._stop_event.is_set():
                        raise _MotionStoppedError
                    if i < steps and step_wall > 0:
                        # 用事件等待代替 sleep：STOP 立即唤醒，不用等满一个步进
                        try:
                            await asyncio.wait_for(self._stop_event.wait(), timeout=step_wall)
                        except TimeoutError:
                            pass
                        else:
                            raise _MotionStoppedError
                    t = i / steps
                    qw, qx, qy, qz = _slerp(q0, q1, t)
                    pose = RobotPose(
                        x=start.x + (settled.x - start.x) * t,
                        y=start.y + (settled.y - start.y) * t,
                        z=start.z + (settled.z - start.z) * t,
                        qw=qw,
                        qx=qx,
                        qy=qy,
                        qz=qz,
                    )
                    self._world.move_flange(pose)
                    collision = self._world.check_motion_collision()
                    if collision is not None:
                        # 钳制截停：回退到碰撞前最后无穿透位姿，按到位语义（TCP 层回 OK）
                        self._world.move_flange(prev_pose)
                        return MotionOutcome(status="clamped", final_pose=prev_pose, collision=collision)
                    prev_pose = pose
            except _MotionStoppedError:
                return MotionOutcome(status="stopped", final_pose=self._world.toolhead.flange)
            return MotionOutcome(status="completed", final_pose=settled)

    def _settled_target(self, target: RobotPose) -> RobotPose:
        """命令目标的实际落点：σ=0 恒等；>0 时平移三轴独立零均值高斯散布
        （模块 docstring「实机对齐」节的实测依据与量级）。"""
        sigma = self._execution_error_sigma_m
        if sigma <= 0.0:
            return target
        rng = self._execution_rng
        return replace(
            target,
            x=target.x + rng.gauss(0.0, sigma),
            y=target.y + rng.gauss(0.0, sigma),
            z=target.z + rng.gauss(0.0, sigma),
        )

    def stop(self) -> None:
        """STOP 语义：打断在途运动；运动外调用幂等（下一次 move_to 开始时清除）。"""
        self._stop_event.set()
