"""固定偏移校核：矫正相机↔吸盘位置差与相机安装↔机器人坐标系偏差。

原理（上下两段，合并为一个固定偏移）：
- 上半（pick 校核）：识别方块 → 解算理论吸取位 → 机械臂移动到理论位暂停 →
  人工用示教器把吸盘平移到正对物块中心 → 保存样本（理论位 vs 实际位）。
- 下半（place 校核）：吸住物块到托盘区 → 拍照 → 解算理论放置位 → 下放
  （吸盘不断电）→ 人工调整（含旋转对正凹槽）→ 保存样本。

样本含 dx/dy/dz/dr 四项，多样本取平均（页面可删野点），
应用后写入 offset.json 并热更新 CoordinateTransform。
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

from embodied_agent.logging_utils import logged
from embodied_agent.robot.pose import RobotPose
from embodied_agent.robot.service import RobotService
from embodied_agent.vision.service import VisionService


def _pose_dict(pose: RobotPose) -> dict:
    return {"x": pose.x, "y": pose.y, "z": pose.z, "qw": pose.qw, "qx": pose.qx, "qy": pose.qy, "qz": pose.qz}


def normalize_angle_deg(deg: float) -> float:
    """角度差归一化到 (-180, 180]。"""
    return (deg + 180.0) % 360.0 - 180.0


class CalibrationStore:
    """校核样本与生效偏移的持久化（data/calibration/ 下两个 json）。"""

    def __init__(self, directory: str = "data/calibration"):
        self._dir = Path(directory)
        self._samples_file = self._dir / "samples.json"
        self._offset_file = self._dir / "offset.json"

    # ─── 样本 ───

    def load_samples(self) -> list[dict]:
        if self._samples_file.exists():
            return json.loads(self._samples_file.read_text(encoding="utf-8"))
        return []

    def save_samples(self, samples: list[dict]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        self._samples_file.write_text(json.dumps(samples, ensure_ascii=False, indent=2), encoding="utf-8")

    # ─── 生效偏移 ───

    def load_offset(self) -> dict[str, float] | None:
        """读取生效偏移；文件不存在返回 None（调用方回退到 .env 配置）。"""
        if not self._offset_file.exists():
            return None
        data = json.loads(self._offset_file.read_text(encoding="utf-8"))
        return {
            "dx": float(data.get("dx", 0.0)),
            "dy": float(data.get("dy", 0.0)),
            "dz": float(data.get("dz", 0.0)),
            "dr": float(data.get("dr", 0.0)),
        }

    def save_offset(self, offset: dict[str, float]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        self._offset_file.write_text(json.dumps(offset, ensure_ascii=False, indent=2), encoding="utf-8")


class CalibrationService:
    """固定偏移校核服务。页面对象只调这里的方法，不关心解算与持久化细节。"""

    def __init__(
        self,
        robot: RobotService,
        vision: VisionService,
        store: CalibrationStore,
        logger=None,
    ):
        self._robot = robot
        self._vision = vision
        self._store = store
        self._logger = logger  # AgentLogger | None
        self._pending: dict | None = None  # 待校核的理论位姿 {"kind", "theoretical"}

    # ─── 校核流程（上半 / 下半） ───

    @logged("calibration")
    async def start_pick_check(self, color: str) -> RobotPose:
        """上半校核：源区识别方块 → 移动到理论吸取位 → 返回理论位姿（人工微调后保存样本）。"""
        await self._robot.goto_waypoint("source_area_obs", self._robot.calibration_gear)
        pose = await self._robot.get_pose()
        block = await self._vision.find_block(color, pose, waypoint="source_area_obs")
        if block is None:
            raise LookupError(f"源区未识别到{color}方块，无法开始校核")
        target = self._robot.compute_pick_target(block.to_pick_target())
        self._pending = {"kind": "pick", "theoretical": target}
        await self._robot.move_to(target, self._robot.calibration_gear)
        return target

    @logged("calibration")
    async def start_place_check(self, color: str) -> RobotPose:
        """下半校核：托盘区识别托盘 → 移动到理论放置位 → 返回理论位姿（人工调整后保存样本）。"""
        await self._robot.goto_waypoint("target_area_obs", self._robot.calibration_gear)
        pose = await self._robot.get_pose()
        tray = await self._vision.find_tray(color, pose, waypoint="target_area_obs")
        if tray is None:
            raise LookupError(f"托盘区未识别到{color}托盘，无法开始校核")
        target = self._robot.compute_place_target(tray.to_place_target())
        self._pending = {"kind": "place", "theoretical": target}
        await self._robot.move_to(target, self._robot.calibration_gear)
        return target

    @logged("calibration")
    async def save_sample(self) -> dict:
        """保存校核样本：当前机器人位姿 vs 待校核理论位姿，差值 dx/dy/dz/dr。"""
        if self._pending is None:
            raise RuntimeError("没有待校核的理论位姿（先执行上半/下半校核）")
        actual = await self._robot.get_pose()
        theoretical: RobotPose = self._pending["theoretical"]
        sample = {
            "id": self._next_id(),
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "kind": self._pending["kind"],
            "theoretical": _pose_dict(theoretical),
            "actual": _pose_dict(actual),
            "dx": actual.x - theoretical.x,
            "dy": actual.y - theoretical.y,
            "dz": actual.z - theoretical.z,
            "dr": normalize_angle_deg(math.degrees(actual.rz - theoretical.rz)),
        }
        samples = self._store.load_samples()
        samples.append(sample)
        self._store.save_samples(samples)
        self._pending = None
        return sample

    # ─── 样本管理与偏移应用 ───

    def list_samples(self) -> list[dict]:
        return self._store.load_samples()

    def delete_sample(self, sample_id: int) -> bool:
        """删除样本（剔除野点）。返回是否删到。（同步方法，不用 @logged）"""
        samples = self._store.load_samples()
        kept = [s for s in samples if s.get("id") != sample_id]
        if len(kept) == len(samples):
            return False
        self._store.save_samples(kept)
        return True

    def compute_offset(self) -> dict[str, float]:
        """所有样本各分量取平均，得到固定偏移（dx/dy/dz 米，dr 度）。"""
        samples = self._store.load_samples()
        if not samples:
            raise RuntimeError("没有校核样本，无法计算偏移")
        n = len(samples)
        return {
            "dx": sum(s["dx"] for s in samples) / n,
            "dy": sum(s["dy"] for s in samples) / n,
            "dz": sum(s["dz"] for s in samples) / n,
            "dr": normalize_angle_deg(sum(s["dr"] for s in samples) / n),
        }

    def apply_offset(self) -> dict[str, float]:
        """计算平均偏移 → 写入 offset.json → 热更新坐标解算，立即生效。（同步方法，不用 @logged）"""
        offset = self.compute_offset()
        self._store.save_offset(offset)
        self._robot.set_transform_offset(**offset)
        return offset

    @property
    def has_pending(self) -> bool:
        return self._pending is not None

    def _next_id(self) -> int:
        samples = self._store.load_samples()
        return max((s.get("id", 0) for s in samples), default=0) + 1
