"""HomographyModel：一个观察位 × 一个标定层 = 一个实例。像素 → 世界坐标映射。

标定层（layer）：同一观察位可按高度存多份标定（高层粗定位、低层精校准），
层 = 层名 + anchor_z（anchor 对齐时法兰 Z，米，与 config.work_z 同单位；≈物块顶面）。
运行时识别按（观察位, 用途, 层）取模型，缺省用该作用域的默认层。

存储（目录制，issue #159 用途文件夹隔离）：
    data/calibration/homography/{waypoint}/{layer}.json            无用途观察位：平铺
    data/calibration/homography/{waypoint}/{purpose}/{layer}.json  有用途观察位：按用途分文件夹
    data/calibration/homography/{waypoint}/_meta.json              默认层标记
        {"default_layer": "..."} 或 {"purpose_defaults": {"tray_floor": "...", ...}}
旧格式 {waypoint}.json 加载时自动迁移为 default 层（migrate_legacy）。

层用途（issue #132 引入，#159 改为文件夹隔离）：托盘相关解算按用途选层——
托盘底板层（槽底高度，find_tray）与槽内物块顶层（place 工作高度来源）。
用途 = 子文件夹：保存按用途写入、加载按用途读取，无"指派"概念；
有用途观察位目录下的平铺旧文件一律无视（不扫描、不列举、不加载）。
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

# 层用途枚举（issue #132）。新增用途 = 这里加枚举 + PURPOSE_WAYPOINTS 绑定 + 业务侧加消费点 + 路由下发标签。
PURPOSE_TRAY_FLOOR = "tray_floor"  # 托盘底板层（槽底高度）：find_tray/confirm_placed 的托盘 XY 解算
PURPOSE_TRAY_BLOCK_TOP = "tray_block_top"  # 槽内物块顶层：place 目标工作高度（anchor_z）来源
PURPOSES = (PURPOSE_TRAY_FLOOR, PURPOSE_TRAY_BLOCK_TOP)
# 用途中文标签（建层下拉/日志/前端展示单一来源）；写明物理平面，凭标签即可确认标定对象
PURPOSE_LABELS = {
    PURPOSE_TRAY_FLOOR: "托盘底板层（槽底，即物块下表面）",
    PURPOSE_TRAY_BLOCK_TOP: "槽内物块层（物块上表面）",
}
# 有用途的观察位（issue #159）：这些观察位按用途分子文件夹存层，平铺文件一律无视
PURPOSE_WAYPOINTS = {"target_area_obs"}


class HomographyModel:
    """单应性矩阵模型。标定时从点对计算，运行时做像素→世界坐标映射。"""

    def __init__(self, waypoint: str, layer: str = DEFAULT_LAYER, anchor_z: float = 0.0, purpose: str | None = None):
        self.waypoint = waypoint
        self.layer = layer
        self.purpose = purpose  # 层用途（issue #159）：决定存储子文件夹；None = 无用途平铺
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
        if self.purpose is not None:
            return Path(base_dir) / self.waypoint / self.purpose / f"{self.layer}.json"
        return Path(base_dir) / self.waypoint / f"{self.layer}.json"

    def save(self, base_dir: Path | str = CALIB_DIR) -> None:
        path = self._path(base_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "waypoint": self.waypoint,
            "layer": self.layer,
            "purpose": self.purpose,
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
    def waypoint_has_purposes(cls, waypoint: str) -> bool:
        """该观察位是否按用途分子文件夹存层（issue #159）。"""
        return waypoint in PURPOSE_WAYPOINTS

    @classmethod
    def _layer_dir(cls, waypoint: str, base_dir: Path | str, purpose: str | None) -> Path:
        if purpose is not None:
            return Path(base_dir) / waypoint / purpose
        return Path(base_dir) / waypoint

    @classmethod
    def migrate_legacy(cls, base_dir: Path | str = CALIB_DIR) -> list[str]:
        """旧格式 {waypoint}.json → {waypoint}/default.json。返回迁移的 waypoint 列表（幂等）。

        注意：有用途观察位的平铺文件（含迁移产物）按 #159 契约一律无视，
        不做"猜测用途"的二次迁移——归入哪个用途文件夹由人工决定。
        """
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
    def list_layers(cls, waypoint: str, base_dir: Path | str = CALIB_DIR, purpose: str | None = None) -> list[HomographyModel]:
        """加载某观察位某作用域的全部层（按层名排序）。无层返回空列表。

        purpose=None 读平铺目录；有用途观察位的平铺目录按契约无视（返回空），
        其层必须按 purpose 分文件夹读取。
        """
        cls.migrate_legacy(base_dir)
        if purpose is None and cls.waypoint_has_purposes(waypoint):
            return []
        layer_dir = cls._layer_dir(waypoint, base_dir, purpose)
        if not layer_dir.is_dir():
            return []
        models = []
        for path in sorted(layer_dir.glob("*.json")):
            if path.name == _META_FILE:
                continue
            model = cls(waypoint=waypoint, layer=path.stem, purpose=purpose)
            if model.load(base_dir):
                models.append(model)
        return models

    @classmethod
    def default_layer_name(cls, waypoint: str, base_dir: Path | str = CALIB_DIR, purpose: str | None = None) -> str | None:
        """该作用域的默认层名。无标记时取层名排序的第一个（稳定缺省）。无层返回 None。

        默认层标记按作用域分别记录：无用途观察位用 meta["default_layer"]，
        有用途观察位用 meta["purpose_defaults"][purpose]；有用途观察位的平铺作用域恒为 None。
        """
        cls.migrate_legacy(base_dir)
        if purpose is None and cls.waypoint_has_purposes(waypoint):
            return None
        meta = cls._read_meta(waypoint, base_dir)
        if purpose is not None:
            name = meta.get("purpose_defaults", {}).get(purpose)
        else:
            name = meta.get("default_layer")
        if name and (cls._layer_dir(waypoint, base_dir, purpose) / f"{name}.json").exists():
            return name
        models = cls.list_layers(waypoint, base_dir, purpose=purpose)
        return models[0].layer if models else None

    @classmethod
    def set_default_layer(cls, waypoint: str, layer: str, base_dir: Path | str = CALIB_DIR, purpose: str | None = None) -> None:
        """写该作用域的默认层标记。层不存在时抛 LookupError。保留同文件的其他字段。"""
        if not (cls._layer_dir(waypoint, base_dir, purpose) / f"{layer}.json").exists():
            scope = f"{waypoint}/{purpose}" if purpose else waypoint
            raise LookupError(f"标定层不存在: {scope}/{layer}")
        meta = cls._read_meta(waypoint, base_dir)
        if purpose is not None:
            meta.setdefault("purpose_defaults", {})[purpose] = layer
        else:
            meta["default_layer"] = layer
        cls._write_meta(waypoint, meta, base_dir)

    # ─── 用途层解析（issue #159：用途 = 子文件夹，取其默认层） ───

    @classmethod
    def purpose_layer_name(cls, waypoint: str, purpose: str, base_dir: Path | str = CALIB_DIR) -> str | None:
        """该观察位某用途文件夹的默认层名。未知用途、文件夹为空时返回 None（调用方显式报错，零回退）。"""
        if purpose not in PURPOSES:
            return None
        return cls.default_layer_name(waypoint, base_dir, purpose=purpose)

    @classmethod
    def delete_layer(cls, waypoint: str, layer: str, base_dir: Path | str = CALIB_DIR, purpose: str | None = None) -> bool:
        """删除指定作用域的层。删除的是默认层时，默认标记重指到剩余的第一层。
        元数据清空时删除 _meta.json；用途文件夹删空时一并移除。返回是否删到文件。"""
        layer_dir = cls._layer_dir(waypoint, base_dir, purpose)
        path = layer_dir / f"{layer}.json"
        if not path.exists():
            return False
        path.unlink()
        meta_path = cls._meta_path(waypoint, base_dir)
        if meta_path.exists():
            meta = cls._read_meta(waypoint, base_dir)
            if purpose is not None:
                defaults = meta.get("purpose_defaults", {})
                if defaults.get(purpose) == layer:
                    remaining = cls.list_layers(waypoint, base_dir, purpose=purpose)
                    if remaining:
                        defaults[purpose] = remaining[0].layer
                    else:
                        defaults.pop(purpose, None)
                if not defaults:
                    meta.pop("purpose_defaults", None)
            elif meta.get("default_layer") == layer:
                remaining = cls.list_layers(waypoint, base_dir)
                if remaining:
                    meta["default_layer"] = remaining[0].layer
                else:
                    meta.pop("default_layer", None)
            if meta:
                cls._write_meta(waypoint, meta, base_dir)
            else:
                meta_path.unlink()
        # 用途文件夹删空时移除空目录，保持"文件夹存在 ⇔ 有层"的可验证性
        if purpose is not None and layer_dir.is_dir() and not any(layer_dir.iterdir()):
            layer_dir.rmdir()
        return True
