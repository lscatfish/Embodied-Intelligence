"""HomographyModel：一个观察位 × 一个标定层 = 一个实例。像素 → 世界坐标映射。

标定层（layer）：同一观察位可按高度存多份标定（高层粗定位、低层精校准），
层 = 层名 + anchor_z（anchor 对齐时法兰 Z，米，与 config.work_z 同单位；≈物块顶面）。
运行时识别按（观察位, 层）取模型，缺省用该观察位的默认层（{waypoint}/_meta.json 记录）。

存储（目录制）：
    data/calibration/homography/{waypoint}/{layer}.json   每层的矩阵与元数据
    data/calibration/homography/{waypoint}/_meta.json     {"default_layer": "...", "purpose_layers": {...}}
旧格式 {waypoint}.json 加载时自动迁移为 default 层（migrate_legacy）。

层用途（issue #132）：托盘相关解算按用途选层——托盘底板层（槽底高度，find_tray）
与槽内物块顶层（place 工作高度来源）；用途指派记录在 _meta.json 的 purpose_layers，
未指派时调用方回退默认层。
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]

CALIB_DIR = Path("data/calibration/homography")
# 重投影误差警示阈值（px）：超过仅 UI 标红提示，不影响可用性（比赛现场能用先顶着）
REPROJ_WARN_PX = 3.0
DEFAULT_LAYER = "default"
_META_FILE = "_meta.json"

# 层用途枚举（issue #132）。新增用途 = 这里加枚举 + 业务侧加消费点 + 路由下发标签。
PURPOSE_TRAY_FLOOR = "tray_floor"  # 托盘底板层（槽底高度）：find_tray/confirm_placed 的托盘 XY 解算
PURPOSE_TRAY_BLOCK_TOP = "tray_block_top"  # 槽内物块顶层：place 目标工作高度（anchor_z）来源
PURPOSES = (PURPOSE_TRAY_FLOOR, PURPOSE_TRAY_BLOCK_TOP)
# 用途中文标签（建层下拉/日志/前端展示单一来源）
PURPOSE_LABELS = {
    PURPOSE_TRAY_FLOOR: "托盘底板层",
    PURPOSE_TRAY_BLOCK_TOP: "槽内物块层",
}


class HomographyModel:
    """单应性矩阵模型。标定时从点对计算，运行时做像素→世界坐标映射。"""

    def __init__(self, waypoint: str, layer: str = DEFAULT_LAYER, anchor_z: float = 0.0):
        self.waypoint = waypoint
        self.layer = layer
        self.anchor_z = anchor_z  # anchor 对齐时法兰 Z（米）≈物块顶面；抓放工作高度的来源（VisionObject.z，issue #125）
        self._matrix: np.ndarray | None = None
        self._reproj_error: float = 0.0
        self._point_count: int = 0
        self._calibrated_at: str = ""
        self.calibration_pose: tuple[float, float] | None = None  # 标定时机器人 XY (m)

    @property
    def is_calibrated(self) -> bool:
        """有矩阵即已标定。误差大小是质量提示（见 reprojection_error），不做可用性门槛。"""
        return self._matrix is not None

    @property
    def reprojection_error(self) -> float:
        """平均重投影误差（px）。>REPROJ_WARN_PX 时 UI 应标红警示。"""
        return self._reproj_error

    @property
    def error_excessive(self) -> bool:
        """误差是否超过警示阈值。"""
        return self._reproj_error > REPROJ_WARN_PX

    @property
    def point_count(self) -> int:
        """标定使用的点对数。"""
        return self._point_count

    @property
    def calibrated_at(self) -> str:
        """标定完成时间（ISO 字符串；未知为空串）。"""
        return self._calibrated_at

    def transform(self, u: float, v: float) -> tuple[float, float]:
        """像素 → 世界坐标 (mm)。未标定时抛 RuntimeError。"""
        if self._matrix is None:
            raise RuntimeError(f"HomographyModel({self.waypoint}@{self.layer}) 未标定，无法执行坐标变换")
        pt = np.array([[[u, v]]], dtype=np.float64)
        result = cv2.perspectiveTransform(pt, self._matrix)
        return (float(result[0, 0, 0]), float(result[0, 0, 1]))

    def transform_angle(self, corners_px: list[tuple[float, float]]) -> float:
        """4 角点像素 → 世界系角度（度）。取最长边方向。"""
        world_pts = [self.transform(u, v) for u, v in corners_px]
        # 取第一条边（corners[0] → corners[1]）的方向
        dx = world_pts[1][0] - world_pts[0][0]
        dy = world_pts[1][1] - world_pts[0][1]
        return math.degrees(math.atan2(dy, dx))

    def calibrate(self, point_pairs: list[tuple[tuple[float, float], tuple[float, float]]]) -> float:
        """从点对计算 homography。返回重投影误差 (px)。

        point_pairs: [((u_px, v_px), (x_mm, y_mm)), ...]
        """
        if cv2 is None:
            raise RuntimeError("opencv-python 未安装")
        src = np.array([p[0] for p in point_pairs], dtype=np.float64)
        dst = np.array([p[1] for p in point_pairs], dtype=np.float64)
        matrix, mask = cv2.findHomography(src, dst, cv2.RANSAC, 3.0)
        if matrix is None:
            raise RuntimeError("findHomography 失败：点对不足或共线")
        self._matrix = matrix
        self._point_count = len(point_pairs)
        # 标定完成时间随模型走：任何调用方（GUI finish/CLI/测试）calibrate 成功即有时间戳（issue #130）
        self._calibrated_at = datetime.now().isoformat()

        # 计算重投影误差
        projected = cv2.perspectiveTransform(src.reshape(-1, 1, 2), matrix).reshape(-1, 2)
        errors = np.linalg.norm(projected - dst, axis=1)
        self._reproj_error = float(np.mean(errors))
        return self._reproj_error

    # ─── 单层存取 ───

    def _path(self, base_dir: Path | str) -> Path:
        return Path(base_dir) / self.waypoint / f"{self.layer}.json"

    def save(self, base_dir: Path | str = CALIB_DIR) -> None:
        path = self._path(base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "waypoint": self.waypoint,
            "layer": self.layer,
            "anchor_z": self.anchor_z,
            "matrix": self._matrix.tolist() if self._matrix is not None else None,
            "calibrated_at": self._calibrated_at,
            "point_count": self._point_count,
            "reprojection_error_px": round(self._reproj_error, 3),
            "calibration_pose": list(self.calibration_pose) if self.calibration_pose else None,
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    def load(self, base_dir: Path | str = CALIB_DIR) -> bool:
        self.migrate_legacy(base_dir)
        path = self._path(base_dir)
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("matrix") is None:
                return False
            self._matrix = np.array(data["matrix"], dtype=np.float64)
            self._reproj_error = data.get("reprojection_error_px", 99.0)
            self._point_count = data.get("point_count", 0)
            self._calibrated_at = data.get("calibrated_at", "")
            # 旧格式回退：anchor_z 更名前字段为 height（issue #125）
            self.anchor_z = data.get("anchor_z", data.get("height", self.anchor_z))
            pose = data.get("calibration_pose")
            self.calibration_pose = tuple(pose) if pose else None
            return True
        except (json.JSONDecodeError, KeyError, ValueError):
            return False

    # ─── _meta.json 读写（默认层与用途层共用同一份文件） ───

    @classmethod
    def _meta_path(cls, waypoint: str, base_dir: Path | str) -> Path:
        return Path(base_dir) / waypoint / _META_FILE

    @classmethod
    def _read_meta(cls, waypoint: str, base_dir: Path | str) -> dict:
        try:
            return json.loads(cls._meta_path(waypoint, base_dir).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, ValueError):
            return {}

    @classmethod
    def _write_meta(cls, waypoint: str, meta: dict, base_dir: Path | str) -> None:
        cls._meta_path(waypoint, base_dir).write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # ─── 层管理（类方法，路由与后端热更新共用） ───

    @classmethod
    def migrate_legacy(cls, base_dir: Path | str = CALIB_DIR) -> list[str]:
        """旧格式 {waypoint}.json → {waypoint}/default.json。返回迁移的 waypoint 列表（幂等）。"""
        base = Path(base_dir)
        migrated: list[str] = []
        if not base.exists():
            return migrated
        for path in base.glob("*.json"):
            waypoint = path.stem
            target_dir = base / waypoint
            target_dir.mkdir(parents=True, exist_ok=True)
            path.replace(target_dir / f"{DEFAULT_LAYER}.json")
            migrated.append(waypoint)
        return migrated

    @classmethod
    def list_layers(cls, waypoint: str, base_dir: Path | str = CALIB_DIR) -> list[HomographyModel]:
        """加载某观察位的全部层（按层名排序）。无层返回空列表。"""
        cls.migrate_legacy(base_dir)
        layer_dir = Path(base_dir) / waypoint
        if not layer_dir.is_dir():
            return []
        models = []
        for path in sorted(layer_dir.glob("*.json")):
            if path.name == _META_FILE:
                continue
            model = cls(waypoint=waypoint, layer=path.stem)
            if model.load(base_dir):
                models.append(model)
        return models

    @classmethod
    def default_layer_name(cls, waypoint: str, base_dir: Path | str = CALIB_DIR) -> str | None:
        """该观察位的默认层名。无 _meta.json 时取层名排序的第一个（稳定缺省）。无层返回 None。"""
        cls.migrate_legacy(base_dir)
        name = cls._read_meta(waypoint, base_dir).get("default_layer")
        if name and (Path(base_dir) / waypoint / f"{name}.json").exists():
            return name
        models = cls.list_layers(waypoint, base_dir)
        return models[0].layer if models else None

    @classmethod
    def set_default_layer(cls, waypoint: str, layer: str, base_dir: Path | str = CALIB_DIR) -> None:
        """写默认层标记。层不存在时抛 LookupError。保留同文件的其他字段（用途指派等）。"""
        if not (Path(base_dir) / waypoint / f"{layer}.json").exists():
            raise LookupError(f"标定层不存在: {waypoint}/{layer}")
        meta = cls._read_meta(waypoint, base_dir)
        meta["default_layer"] = layer
        cls._write_meta(waypoint, meta, base_dir)

    # ─── 层用途指派（issue #132） ───

    @classmethod
    def purpose_layer_name(cls, waypoint: str, purpose: str, base_dir: Path | str = CALIB_DIR) -> str | None:
        """该观察位某用途指派的层名。未指派、或指派的层文件已不存在时返回 None（调用方回退默认层）。"""
        cls.migrate_legacy(base_dir)
        layer = cls._read_meta(waypoint, base_dir).get("purpose_layers", {}).get(purpose)
        if layer and (Path(base_dir) / waypoint / f"{layer}.json").exists():
            return layer
        return None

    @classmethod
    def set_purpose_layer(cls, waypoint: str, purpose: str, layer: str, base_dir: Path | str = CALIB_DIR) -> None:
        """指派用途层。未知用途抛 ValueError；层不存在抛 LookupError。"""
        if purpose not in PURPOSES:
            raise ValueError(f"未知层用途: {purpose!r}（合法值: {PURPOSES}）")
        if not (Path(base_dir) / waypoint / f"{layer}.json").exists():
            raise LookupError(f"标定层不存在: {waypoint}/{layer}")
        meta = cls._read_meta(waypoint, base_dir)
        meta.setdefault("purpose_layers", {})[purpose] = layer
        cls._write_meta(waypoint, meta, base_dir)

    @classmethod
    def delete_layer(cls, waypoint: str, layer: str, base_dir: Path | str = CALIB_DIR) -> bool:
        """删除指定层。删除的是默认层时，默认标记重指到剩余的第一层；指向它的用途
        指派一并清除（issue #132）。元数据清空时删除 _meta.json。返回是否删到文件。"""
        path = Path(base_dir) / waypoint / f"{layer}.json"
        if not path.exists():
            return False
        path.unlink()
        meta_path = cls._meta_path(waypoint, base_dir)
        if meta_path.exists():
            meta = cls._read_meta(waypoint, base_dir)
            if meta.get("default_layer") == layer:
                remaining = cls.list_layers(waypoint, base_dir)
                if remaining:
                    meta["default_layer"] = remaining[0].layer
                else:
                    meta.pop("default_layer", None)
            purposes = meta.get("purpose_layers", {})
            for purpose in [p for p, assigned in purposes.items() if assigned == layer]:
                del purposes[purpose]
            if not purposes:
                meta.pop("purpose_layers", None)
            if meta:
                cls._write_meta(waypoint, meta, base_dir)
            else:
                meta_path.unlink()
        return True
