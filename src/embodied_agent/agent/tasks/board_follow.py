# SPDX-License-Identifier: Apache-2.0
"""板位姿跟随协调层(issue #273/#311/#341,ADR 0011/0014)。

裁决与提交已收编进任务二工作区 aggregate(agent/workspace.py):三信号触发判定、
全板观测估计 M、选中槽身份交叉验证、「补偿持久化成功后才发布先验」的提交顺序,
全部归 aggregate 统一拥有;观测 I/O 编排已单点化到 calibration/board/observation.py
(issue #388),本对象只剩观测调用的差异面注入(全六色/标定属主 waypoint/建图先验/
已确认放置块/证据 stage)与两个裁决入口:`resolve(...)`(三信号触发,无触发零观测
开销)、`resolve_recovery(...)`(视觉搜索后裁决,搜索本身就是触发,issue #341)。
裁决结果类型唯一(issue #390):两个入口直接透传 aggregate 的 BoardAdjudication,
AssemblyStepExecutor 经此消费「继续/中止 + 目标托盘」裁决,不再驱动两阶段 interface。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from embodied_agent.agent.tasks.assembly.prior import (
    DEFAULT_TRAY_MAPPING_STATION,
    MappingStation,
)
from embodied_agent.agent.workspace import BoardAdjudication, BoardFollowTrigger, WorkspaceObject
from embodied_agent.calibration.board.observation import BoardObservation, observe_board
from embodied_agent.vision.models import TrayObject
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import TRAY_COLORS_ZH
from robot_protocol.workspace_keys import tray_color_zh_from_key

if TYPE_CHECKING:
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.calibration.board.pose import SlotObservation
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.service import VisionSelectionResult, VisionService
    from embodied_agent.vision.surface_geometry import TaskGeometry

# 主观察位站位(resolve 的默认观测站位;与建图主站位同一定义,单一事实来源)
_DEFAULT_TARGET_STATION = DEFAULT_TRAY_MAPPING_STATION


class BoardPoseFollower:
    """全板观测 I/O 编排(observe_board_at)+ 裁决入口(resolve / resolve_recovery)。

    依赖经构造期显式注入（issue #429）：robot/vision/workspace 三个窄依赖。
    """

    def __init__(self, robot: RobotService, vision: VisionService, workspace: AssemblyWorkspace):
        self._robot = robot
        self._vision = vision
        self._workspace = workspace

    async def resolve(
        self,
        target_color: str,
        tray: TrayObject,
        selection: VisionSelectionResult,
        *,
        geometry: TaskGeometry | None = None,
    ) -> BoardAdjudication | None:
        """单口裁决:无触发信号返回 None(零观测开销);触发则全板观测后交 aggregate 裁决。

        geometry（工包 E 接线，issue #1814）：任务几何在场时全板观测的已放块锚点
        按 SUPPORT_BLOCK 表面解算（C 的锚点高度语义），叠放上层/错误层不混入；
        缺省 None 走旧逐检测估高（等高路径不可用的兼容边界）。
        """
        available = [candidate for candidate in selection.candidates if not candidate.excluded]
        trigger = self._workspace.follow_trigger(
            target_color, self._vision.base_position(tray), tray.angle, available_count=len(available)
        )
        if trigger is None:
            return None
        observed = await self.observe_board_at(_DEFAULT_TARGET_STATION, geometry=geometry)
        pool = [candidate.obj for candidate in available] or [tray]
        return await self._workspace.follow_board(
            target_color=target_color,
            candidates=pool,
            observed=observed.pool,
            trigger=trigger,
        )

    async def resolve_recovery(
        self, target_color: str, tray: TrayObject, observed: dict[str, SlotObservation]
    ) -> BoardAdjudication:
        """视觉搜索后的裁决(issue #341,ADR 0014):搜索本身就是触发,跳过三信号判定,
        搜索拼出的 constellation 直接交单口裁决;选中槽身份交叉验证照常(候选必须落在
        板几何上,防搜索帧混入的假槽)。FOLLOW 即返回搜索找到的托盘对象本身。"""
        return await self._workspace.follow_board(
            target_color=target_color,
            candidates=[tray],
            observed=observed,
            trigger=BoardFollowTrigger.SEARCH_RECOVERY,
        )

    # ─── 观测 I/O ───

    async def observe_board_at(
        self, station: MappingStation, *, geometry: TaskGeometry | None = None
    ) -> BoardObservation:
        """指定站位一帧六色全检,每色取离既有先验最近的候选(先验缺失取首个)。

        编排本体在 calibration/board/observation.py(issue #388 单点化);任务侧差异面
        在此注入:固定全六色检测、waypoint 取站位标定属主、先验查询走工作区建图先验、
        已确认放置块仅中心进观测(ADR 0013)、已放块位置排除集(#1943:恢复搜索观测与
        正路 find_tray 同一纪律——已放实体块触发同色槽检测时按位置剔除)、证据 stage
        包装(board_observation)。检测类别由站位写死(块/槽两套判据分离)。

        geometry(issue #1813 工包 C):任务几何在场时已放块按 SUPPORT_BLOCK 表面
        解算(S+H 锚点高度,层判别过滤叠放上层);缺省 None 走旧逐检测估高——
        接线归工包 E,本包先落锚点高度语义。
        """
        return await observe_board(
            robot=self._robot,
            vision=self._vision,
            # 全板观测锁定托盘六色（#1812：TRAY_COLORS_ZH，青/粉/棕无槽位，不入槽检测）
            colors=list(TRAY_COLORS_ZH),
            waypoint=station.calibration_owner,
            slot_prior=lambda slot_key: _mapped_prior(self._workspace, slot_key),
            placed=list(self._workspace.placed_blocks()),
            exclude_near=list(self._workspace.placed_exclusions()),
            evidence_scope=image_stage_scope(self._vision, TaskImageStage("board_observation")),
            geometry=geometry,
        )


def _mapped_prior(workspace: AssemblyWorkspace, slot_key: str) -> tuple[float, float] | None:
    """槽键("T_<EN>")→ 建图先验 (x, y);先验缺失返回 None(观测方取首个候选)。

    槽键→中文色的反向解析收敛在 robot_protocol.workspace_keys(issue #678)。
    """
    priors = workspace.prior_positions(WorkspaceObject.tray(tray_color_zh_from_key(slot_key)))
    return priors[0] if priors else None


__all__ = ["BoardObservation", "BoardPoseFollower"]
