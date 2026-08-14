"""place-verify 放置后复检测量会话服务（issue #258）：编排层。

每轮往返产生两个样本（槽内 into_tray + 空区 onto_source）：
  target_area_obs 现测托盘框中心（托盘底板层，生产同款）
  → source_area_obs 检测块（默认层）
  → 源区抓块（视觉实测位 + 块角度对齐，task2 三段挡位）
  → 放槽（现测框中心 + 槽内物块顶层 anchor_z + ΔT_mean 生效值）
  → 回 target_area_obs 复检（块+框同帧，槽内物块顶层解算）
  → 从槽抓回（复检实测位）
  → 放源区（首轮实测原始位，固定）
  → 回 source_area_obs 复检。

测量口径=生产口径：检测走 OpenCVDetectBackend.detect/detect_colors（内部
含观察位门槛 Z±5mm/旋转±1°），抓放走 Task2Motion 运动边界（task2 三段
挡位），放置经 RobotService.place_at 自动施加 ΔT_mean 生效值。

同色多候选消歧（issue #260 故障一）：复检/现测一律位置先验
select_nearest_object（离预期最近 + 20mm 容差显式失败），拒绝 objects[0]
沉默取最大面积。yaw 口径（issue #260 故障二 + #261）：样本记录抓取时
视觉角（pick_angle_deg，规范角），报告 yaw 差 = 复检角−抓取角 mod 90°。
每轮源区抓取照片落盘 r{轮}_pick_source（抓取角原始证据可回溯）。

双保险：启动前由 CLI 打印目标位清单等回车（start() 返回计划）；
第一轮在每次下降/释放前经 confirm 回调暂停等回车，之后放开自动。

失败处理（零兜底）：复检未检出块 / 抓放异常 / 位姿门槛拒绝 → 当轮标记
failed 与原因，循环停止，已采样本与报告照常落盘，等人工处理；不自动重试。
"""

from __future__ import annotations

import asyncio
import json
import math
import shutil
from datetime import datetime
from pathlib import Path

from analysis import PlaceSample, render_report, select_nearest_object

from embodied_agent.agent.workspace import WorkspaceObject
from embodied_agent.calibration.homography_catalog import PURPOSE_TRAY_BLOCK_TOP, PURPOSE_TRAY_FLOOR
from embodied_agent.robot.pose import PickTarget, RobotPose

SOURCE_WAYPOINT = "source_area_obs"
TARGET_WAYPOINT = "target_area_obs"

DEFAULT_OUTPUT_ROOT = Path("data/place_verify")


class PlaceVerifySessionError(RuntimeError):
    """测量会话错误（点位未示教/标定缺失/复检失败等）：CLI 转换为明确错误退出。"""


class _RecheckMissedError(Exception):
    """复检未检出块（内部信号）：携带复检照片与拍照位姿，由 _run_round 统一落 failed 样本。"""

    def __init__(self, reason: str, *, image: str | None, recheck_pose: RobotPose):
        super().__init__(reason)
        self.image = image
        self.recheck_pose = recheck_pose


def _pose_dict(pose: RobotPose) -> dict[str, float]:
    return {name: float(getattr(pose, name)) for name in ("x", "y", "z", "qw", "qx", "qy", "qz")}


class PlaceVerifySessionService:
    """放置后复检测量编排：往返循环 + 复检采样 + 落盘 + 报告生成。"""

    def __init__(
        self,
        *,
        robot,
        backend,
        motion,  # Task2Motion 运动边界对象（全部运动必须跨边界，禁止直连 robot.move_to）
        block_color: str,
        tray_color: str,
        rounds: int = 10,
        output_root: str | Path = DEFAULT_OUTPUT_ROOT,
        output_dir: str | Path | None = None,  # 显式输出目录（测试注入）；None 按时间戳创建
        confirm=None,  # 首轮回车确认回调 async (prompt: str) -> None；None 则首轮也不暂停（测试用）
        logger=None,
    ):
        if rounds < 1:
            raise ValueError(f"轮数必须 >= 1: {rounds}")
        self._robot = robot
        self._backend = backend
        self._motion = motion
        self._block_color = block_color
        self._tray_color = tray_color
        self._rounds = rounds
        self._output_root = Path(output_root)
        self._output_dir = Path(output_dir) if output_dir is not None else None
        self._confirm_cb = confirm
        self._logger = logger

        self._place_z_m: float | None = None  # 槽内物块顶层 anchor_z（start 解析）
        self._source_original: dict | None = None  # 首轮实测块原始位 {x,y,z,angle,capture_pose}（固定空区目标）
        self._tray_prior: tuple[float, float] | None = None  # 托盘框位置先验（start 侦察建立，逐轮现测消歧用）
        self._samples: list[PlaceSample] = []
        self._started = False

    # ─── 状态只读出口（CLI 进度展示 / 测试断言） ───

    @property
    def samples(self) -> list[PlaceSample]:
        return list(self._samples)

    @property
    def output_dir(self) -> Path:
        if self._output_dir is None:
            raise PlaceVerifySessionError("会话未开始（先 await start()）")
        return self._output_dir

    def _log(self, action: str, message: str) -> None:
        if self._logger is not None:
            self._logger.log("place_verify", action, message)

    # ─── 会话生命周期 ───

    async def start(self) -> dict:
        """开始会话：校验点位/标定/放置高度（零兜底显式报错），首轮侦察并返回目标位清单。

        侦察：target 现测托盘框中心（槽位目标预览）+ source 实测块原始位
        （后续全部空区样本的固定指令落点）。CLI 打印清单等回车后再 run()。
        """
        for waypoint in (SOURCE_WAYPOINT, TARGET_WAYPOINT):
            if self._robot.waypoint_pose(waypoint) is None:
                raise PlaceVerifySessionError(f"点位 {waypoint} 未示教，请先在点位管理中示教观察位")
        # 源区默认层/托盘底板层由侦察检测直接验证（缺层 CalibrationNotReadyError 上浮，与生产同一路径）；
        # 槽内物块顶层在此显式校验：place_anchor_z 缺失即报错（issue #159 零跨用途回退）
        self._place_z_m = self._backend.place_anchor_z(TARGET_WAYPOINT)
        if self._place_z_m is None:
            raise PlaceVerifySessionError(
                f"观察位 {TARGET_WAYPOINT} 缺少槽内物块顶层（{PURPOSE_TRAY_BLOCK_TOP}）默认层，放置工作高度不可得"
            )
        if self._output_dir is None:
            self._output_dir = self._output_root / datetime.now().strftime("%Y%m%d_%H%M%S")
        await asyncio.to_thread(self._output_dir.mkdir, parents=True, exist_ok=True)

        # 首轮侦察：托盘框中心（槽位目标预览 + 逐轮现测的位置先验）
        await self._motion.move_to_target_observation()
        tray = await self._detect_tray()
        self._tray_prior = (tray.x, tray.y)
        # 源区块原始位（固定空区目标）
        await self._motion.move_to_source_observation()
        block, _pose, _path = await self._detect_block()
        self._source_original = {"x": block.x, "y": block.y, "z": block.z, "angle": block.angle}
        self._started = True
        self._log("place_verify_start", f"放置复检测量开始: {self._block_color}→{self._tray_color}，{self._rounds} 轮")
        return {
            "block_color": self._block_color,
            "tray_color": self._tray_color,
            "rounds": self._rounds,
            "tray_target": {"x_mm": tray.x * 1000.0, "y_mm": tray.y * 1000.0, "z_mm": self._place_z_m * 1000.0},
            "source_target": {
                "x_mm": block.x * 1000.0,
                "y_mm": block.y * 1000.0,
                "z_mm": block.z * 1000.0,
                "yaw_deg": block.angle,
            },
            "output_dir": str(self._output_dir),
        }

    def _require_started(self) -> None:
        if not self._started:
            raise PlaceVerifySessionError("会话未开始（先 await start()）")

    async def run(self) -> list[PlaceSample]:
        """往返测量循环；失败当轮标记 failed 后抛出 PlaceVerifySessionError（循环停止）。"""
        self._require_started()
        for round_index in range(1, self._rounds + 1):
            try:
                await self._run_round(round_index)
            except PlaceVerifySessionError:
                await self.finalize()  # 失败停止：已采样本与报告照常落盘
                raise
        return list(self._samples)

    async def finalize(self) -> Path:
        """生成报告（report.txt）：按槽内/空区分组统计 + 逐轮明细。失败停止时也会调用。"""
        self._require_started()
        meta = {"block_color": self._block_color, "tray_color": self._tray_color, "rounds": self._rounds}
        path = self.output_dir / "report.txt"
        await asyncio.to_thread(path.write_text, render_report(self._samples, meta=meta), "utf-8")
        self._log("place_verify_finalize", f"报告已生成: {path}")
        return path

    # ─── 单轮编排 ───

    async def _run_round(self, round_index: int) -> None:
        first = round_index == 1
        # 失败上下文：direction 随轮内阶段推进；commanded 在放置位姿合成后可用
        direction = "into_tray"
        commanded: tuple[float, float, float, float] | None = None  # (x_m, y_m, z_m, yaw_deg)
        commanded_pose: dict | None = None
        try:
            # 槽位目标每轮现测托盘框中心（生产同款：托盘底板层解算 XY，指令落点零手写）
            await self._motion.move_to_target_observation()
            tray = await self._detect_tray()

            # 源区检测块（视觉实测位 + 块角度对齐）；抓取照片落盘（抓取角原始证据可回溯，#261 实锤链）
            await self._motion.move_to_source_observation()
            block, block_pose, block_image = await self._detect_block()
            await self._save_recheck_image(block_image, round_index, "pick_source")

            # 源区抓块（task2 三段挡位）
            await self._confirm(first, f"轮 {round_index}: 即将在源区下降吸取 {self._block_color} 块，回车继续")
            pick_target = PickTarget(x=block.x, y=block.y, z=block.z, angle_deg=block.angle, capture_pose=block_pose)
            await self._motion.pick_block(pick_target)

            # 放槽（现测框中心 + 槽内物块顶层 anchor_z；ΔT_mean 与自动补偿层由 place_at 内部生效）。
            # 指令 yaw = 修正生效后法兰位姿的 rz（生产 compute_raw_place_target 忽略 angle_deg、
            # 放置 yaw 取拍照位姿态 rz），放歪量化以此为准而非块检测角。
            await self._confirm(first, f"轮 {round_index}: 即将下降放置到 {self._tray_color} 托盘槽，回车继续")
            place_target = PickTarget(
                x=tray.x, y=tray.y, z=self._place_z_m, angle_deg=tray.angle, capture_pose=tray.capture_pose
            )
            tray_key = WorkspaceObject.tray(self._tray_color).constellation_key
            place_pose = self._robot.compute_place_target_for_tray(place_target, tray_key)
            commanded_pose = _pose_dict(place_pose)
            commanded = (tray.x, tray.y, self._place_z_m, math.degrees(place_pose.rz))
            await self._motion.place_block(place_target, tray_key=tray_key)

            # 回 target 复检（块+框同帧，槽内物块顶层解算；亮灯拍照，生产口径）
            await self._motion.move_to_target_observation()
            recheck_pose = await self._robot.get_pose()
            await self._robot.light(True)
            try:
                batches = await self._backend.detect_colors(
                    [self._block_color, self._tray_color], TARGET_WAYPOINT, recheck_pose, purpose=PURPOSE_TRAY_BLOCK_TOP
                )
            finally:
                await self._robot.light(False)
            block_batch = batches[self._block_color]
            image_name = await self._save_recheck_image(block_batch.image_path, round_index, "into_tray")
            if not block_batch.objects:
                raise _RecheckMissedError(
                    f"复检未检出 {self._block_color} 块（槽内）", image=image_name, recheck_pose=recheck_pose
                )
            # 位置先验消歧（#260）：离指令落点最近 + 容差显式失败，拒绝面积最大沉默误选
            try:
                actual = select_nearest_object(block_batch.objects, tray.x, tray.y)
                tray_frame = (
                    select_nearest_object(batches[self._tray_color].objects, tray.x, tray.y)
                    if batches[self._tray_color].objects
                    else None
                )
            except LookupError as exc:
                raise _RecheckMissedError(
                    f"槽内复检消歧失败：{exc}", image=image_name, recheck_pose=recheck_pose
                ) from exc
            rel = (
                (
                    (actual.x - tray_frame.x) * 1000.0,
                    (actual.y - tray_frame.y) * 1000.0,
                )
                if tray_frame is not None
                else (None, None)
            )
            await self._record(
                PlaceSample(
                    round_index=round_index,
                    direction="into_tray",
                    color=self._block_color,
                    commanded_x_mm=commanded[0] * 1000.0,
                    commanded_y_mm=commanded[1] * 1000.0,
                    commanded_yaw_deg=commanded[3],
                    commanded_z_mm=commanded[2] * 1000.0,
                    actual_x_mm=actual.x * 1000.0,
                    actual_y_mm=actual.y * 1000.0,
                    actual_yaw_deg=actual.angle,
                    rel_frame_dx_mm=rel[0],
                    rel_frame_dy_mm=rel[1],
                    commanded_pose=commanded_pose,
                    recheck_pose=_pose_dict(recheck_pose),
                    image=image_name,
                    pick_angle_deg=block.angle,
                )
            )

            direction = "onto_source"
            commanded = None
            commanded_pose = None

            # 从槽抓回（复检实测位）
            await self._confirm(first, f"轮 {round_index}: 即将在槽内下降抓回 {self._block_color} 块，回车继续")
            pick_back = PickTarget(
                x=actual.x, y=actual.y, z=actual.z, angle_deg=actual.angle, capture_pose=recheck_pose
            )
            await self._motion.pick_block(pick_back)

            # 放源区（首轮实测原始位，固定；指令 yaw 同取生效后法兰位姿 rz）
            await self._confirm(first, f"轮 {round_index}: 即将下降放置回源区原始位，回车继续")
            origin = self._source_original
            source_target = PickTarget(
                x=origin["x"], y=origin["y"], z=origin["z"], angle_deg=origin["angle"], capture_pose=block_pose
            )
            source_pose = self._robot.compute_place_target(source_target)
            commanded_pose = _pose_dict(source_pose)
            commanded = (origin["x"], origin["y"], origin["z"], math.degrees(source_pose.rz))
            await self._motion.place_block(source_target)

            # 回 source 复检
            await self._motion.move_to_source_observation()
            src_recheck_pose = await self._robot.get_pose()
            src_batch = await self._detect_block_batch(src_recheck_pose)
            src_image = await self._save_recheck_image(src_batch.image_path, round_index, "onto_source")
            if not src_batch.objects:
                raise _RecheckMissedError(
                    f"复检未检出 {self._block_color} 块（源区）", image=src_image, recheck_pose=src_recheck_pose
                )
            # 位置先验消歧（#260）：离固定指令落点（首轮实测原始位）最近 + 容差显式失败
            try:
                src_actual = select_nearest_object(src_batch.objects, origin["x"], origin["y"])
            except LookupError as exc:
                raise _RecheckMissedError(
                    f"源区复检消歧失败：{exc}", image=src_image, recheck_pose=src_recheck_pose
                ) from exc
            await self._record(
                PlaceSample(
                    round_index=round_index,
                    direction="onto_source",
                    color=self._block_color,
                    commanded_x_mm=commanded[0] * 1000.0,
                    commanded_y_mm=commanded[1] * 1000.0,
                    commanded_yaw_deg=commanded[3],
                    commanded_z_mm=commanded[2] * 1000.0,
                    actual_x_mm=src_actual.x * 1000.0,
                    actual_y_mm=src_actual.y * 1000.0,
                    actual_yaw_deg=src_actual.angle,
                    commanded_pose=commanded_pose,
                    recheck_pose=_pose_dict(src_recheck_pose),
                    image=src_image,
                    pick_angle_deg=actual.angle,  # 抓回用槽内复检检测角
                )
            )
            self._log("place_verify_round", f"轮 {round_index} 完成（已采 {len(self._samples)} 样本）")
        except PlaceVerifySessionError:
            raise
        except Exception as exc:
            # 复检未检出 / 抓放失败 / 位姿门槛拒绝：当轮标记 failed 与原因后停止（不自动重试，等人工处理）
            reason = str(exc)
            image = exc.image if isinstance(exc, _RecheckMissedError) else None
            failed_recheck_pose = _pose_dict(exc.recheck_pose) if isinstance(exc, _RecheckMissedError) else None
            await self._record(
                PlaceSample(
                    round_index=round_index,
                    direction=direction,
                    color=self._block_color,
                    commanded_x_mm=commanded[0] * 1000.0 if commanded else None,
                    commanded_y_mm=commanded[1] * 1000.0 if commanded else None,
                    commanded_yaw_deg=commanded[3] if commanded else None,
                    commanded_z_mm=commanded[2] * 1000.0 if commanded else None,
                    status="failed",
                    commanded_pose=commanded_pose,
                    recheck_pose=failed_recheck_pose,
                    image=image,
                    fail_reason=reason,
                )
            )
            self._log("place_verify_failed", f"轮 {round_index} {direction} 失败: {reason}")
            raise PlaceVerifySessionError(f"轮 {round_index} {direction}: {reason}；循环停止，等人工处理") from exc

    # ─── 检测（生产口径：亮灯拍照 + backend 检测，观察位门槛在 backend 内） ───

    async def _detect_tray(self):
        """target_area_obs 现测托盘框中心（托盘底板层，生产同款）。找不到 → 显式报错。

        位置先验（#260）：start 侦察建立 _tray_prior 后，逐轮现测按离先验最近
        消歧（同帧可能有其他同色托盘框）；侦察本身尚无先验——多候选即歧义，
        显式报错拒绝沉默取最大（#260 歧义显式化），单候选才采纳。
        """
        pose = await self._robot.get_pose()
        await self._robot.light(True)
        try:
            objects = await self._backend.detect(self._tray_color, TARGET_WAYPOINT, pose, purpose=PURPOSE_TRAY_FLOOR)
        finally:
            await self._robot.light(False)
        if not objects:
            raise PlaceVerifySessionError(f"{TARGET_WAYPOINT} 未检出 {self._tray_color} 托盘框")
        if self._tray_prior is None:
            if len(objects) > 1:
                raise PlaceVerifySessionError(
                    f"{TARGET_WAYPOINT} 检出 {len(objects)} 个 {self._tray_color} 候选且无位置先验，"
                    "歧义检出：请确认目标区无同色干扰框后重试"
                )
            return objects[0]
        try:
            return select_nearest_object(objects, self._tray_prior[0], self._tray_prior[1])
        except LookupError as exc:
            raise PlaceVerifySessionError(f"托盘框现测消歧失败：{exc}") from exc

    async def _detect_block_batch(self, pose: RobotPose):
        """source_area_obs 检测块（默认层，生产同款），返回完整 batch（含图像路径）。"""
        await self._robot.light(True)
        try:
            batch = await self._backend.detect_with_evidence(self._block_color, SOURCE_WAYPOINT, pose)
        finally:
            await self._robot.light(False)
        return batch

    async def _detect_block(self):
        """source_area_obs 检测块，返回 (块对象, 拍照位姿, 图像路径)。找不到 → 显式报错。

        位置先验（#260）：_source_original 建立后按离原始位最近消歧（同帧可能有
        其他同色块/框）；start 侦察本身尚无先验——多候选即歧义，显式报错拒绝
        沉默取最大（#260 歧义显式化），单候选才采纳。
        """
        pose = await self._robot.get_pose()
        batch = await self._detect_block_batch(pose)
        if not batch.objects:
            raise PlaceVerifySessionError(f"{SOURCE_WAYPOINT} 未检出 {self._block_color} 块")
        if self._source_original is None:
            if len(batch.objects) > 1:
                raise PlaceVerifySessionError(
                    f"{SOURCE_WAYPOINT} 检出 {len(batch.objects)} 个 {self._block_color} 候选且无位置先验，"
                    "歧义检出：请确认源区无同色干扰物后重试"
                )
            return batch.objects[0], pose, batch.image_path
        try:
            block = select_nearest_object(batch.objects, self._source_original["x"], self._source_original["y"])
        except LookupError as exc:
            raise PlaceVerifySessionError(f"源区抓取检测消歧失败：{exc}") from exc
        return block, pose, batch.image_path

    # ─── 首轮确认与落盘 ───

    async def _confirm(self, first_round: bool, prompt: str) -> None:
        """首轮回车确认制：第一轮每次下降/释放前暂停；之后放开自动。"""
        if first_round and self._confirm_cb is not None:
            await self._confirm_cb(prompt)

    async def _save_recheck_image(self, image_path: str, round_index: int, direction: str) -> str:
        """检测原图落盘（复检每轮每方向一张 + 源区抓取每轮一张），返回会话目录内文件名。"""
        filename = f"r{round_index:02d}_{direction}{Path(image_path).suffix}"
        await asyncio.to_thread(shutil.copyfile, image_path, self.output_dir / filename)
        return filename

    async def _record(self, sample: PlaceSample) -> None:
        self._samples.append(sample)
        await self._persist_samples()

    async def _persist_samples(self) -> None:
        payload = {
            "version": 1,
            "block_color": self._block_color,
            "tray_color": self._tray_color,
            "rounds": self._rounds,
            "source_waypoint": SOURCE_WAYPOINT,
            "target_waypoint": TARGET_WAYPOINT,
            "place_anchor_z_mm": self._place_z_m * 1000.0 if self._place_z_m is not None else None,
            "source_original": None
            if self._source_original is None
            else {
                "x_mm": self._source_original["x"] * 1000.0,
                "y_mm": self._source_original["y"] * 1000.0,
                "z_mm": self._source_original["z"] * 1000.0,
                "yaw_deg": self._source_original["angle"],
            },
            "started_at": datetime.now().isoformat(),
            "samples": [sample.to_dict() for sample in self._samples],
        }
        await asyncio.to_thread(
            (self.output_dir / "samples.json").write_text,
            json.dumps(payload, ensure_ascii=False, indent=2),
            "utf-8",
        )


__all__ = [
    "DEFAULT_OUTPUT_ROOT",
    "SOURCE_WAYPOINT",
    "TARGET_WAYPOINT",
    "PlaceVerifySessionError",
    "PlaceVerifySessionService",
]
