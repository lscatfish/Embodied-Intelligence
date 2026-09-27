# SPDX-License-Identifier: Apache-2.0
"""板位姿观测编排层(原 issue #273/#311/#341,ADR 0011/0014)。

2026-09-27 裁决：**局中板跟随退役**——赛项事实是评审开始后托盘不可再移动，
「局中把识别失败误诊为板动」的整条防御链（#1949 观测污染、锚点框角顶替、
板跟随白跑误诊）连续产 bug，收益趋零，整族拆除。保留的是观测编排本体
``observe_board_at``（全板六色一帧观测——视觉搜索恢复链与开局建档仍在用），
裁决入口 ``resolve``/``resolve_recovery`` 已删：识别不到就换站位重拍、再没有
就诚实报「未检出」，不再重建板位姿。开局锚点对齐（裁判摆板后的那一次）
在 agent/workspace.align_at_game_start，不经本对象。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from embodied_agent.agent.tasks.assembly.prior import (
    DEFAULT_TRAY_MAPPING_STATION,
    MappingStation,
)
from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.calibration.board.observation import BoardObservation, observe_board
from embodied_agent.vision.vm.task_image import TaskImageStage, image_stage_scope
from robot_protocol.colors import TRAY_COLORS_ZH
from robot_protocol.workspace_keys import tray_color_zh_from_key

if TYPE_CHECKING:
    from embodied_agent.agent.workspace import AssemblyWorkspace
    from embodied_agent.robot.service import RobotService
    from embodied_agent.vision.service import VisionService
    from embodied_agent.vision.surface_geometry import TaskGeometry

# 主观察位站位(全板观测的默认站位;与建图主站位同一定义,单一事实来源)
_DEFAULT_TARGET_STATION = DEFAULT_TRAY_MAPPING_STATION


class BoardPoseFollower:
    """全板观测 I/O 编排(observe_board_at)——板跟随裁决已退役,只剩观测编排。

    依赖经构造期显式注入（issue #429）：robot/vision/workspace 三个窄依赖。
    """

    def __init__(self, robot: RobotService, vision: VisionService, workspace: AssemblyWorkspace):
        self._robot = robot
        self._vision = vision
        self._workspace = workspace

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
