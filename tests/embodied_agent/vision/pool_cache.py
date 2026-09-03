# SPDX-License-Identifier: Apache-2.0
"""Pool 回归检测结果文件缓存（issue #357 子步 2，测试设施，不进 src）。

每张照片的 6 色检测结果按内容寻址 key 落盘到 <rootdir>/.pytest_cache/pool_detection/，
param 用例与 summary 都先查缓存、缺失/损坏才真实计算并回填。无论 xdist 怎么
分发、谁先跑，每张照片的检测全进程只算一次。

key = sha256(照片字节 + 档案 JSON 内容 + detector.py + color_profile.py +
lighting.py 源文件内容 + cv2.__version__ + numpy.__version__)——检测代码或
输入任一变化自动全量失效，不会出现旧缓存假绿。EXPECTED 预期字典不进 key
（缓存的是检测结果，断言每次照跑）。

缓存粒度为整张照片（6 色结果一个文件）：detect_all 的计算单元就是整张照片，
param 用例与 summary 对每张照片都需要全部 6 色，按色拆 key 只会让任一色
缺失时仍须整图重算，无意义。并发安全：临时文件 + 原子 rename（os.replace），
多 worker 重复计算幂等无害。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from embodied_agent.vision.models import ColorCandidate

_REPO_ROOT = Path(__file__).resolve().parents[3]

CACHE_DIR = _REPO_ROOT / ".pytest_cache" / "pool_detection"

# 决定检测输出的全部生产源码：内容进 key，任一变则全量失效重算
_SOURCE_FILES = (
    _REPO_ROOT / "src/embodied_agent/vision/opencv/detector.py",
    _REPO_ROOT / "src/embodied_agent/vision/opencv/color_profile.py",
    _REPO_ROOT / "src/embodied_agent/vision/opencv/lighting.py",
)


def candidate_to_json(det: ColorCandidate) -> dict:
    """ColorCandidate → JSON 载荷（缓存落盘唯一序列化实现）。"""
    return {
        "color": det.color,
        "center_px": list(det.center_px),
        "corners_px": [list(point) for point in det.corners_px],
        "area_px": det.area_px,
        "angle_deg": det.angle_deg,
        "quality": det.quality,
    }


def candidate_from_json(data: dict) -> ColorCandidate:
    """JSON 载荷 → ColorCandidate（缓存读取唯一反序列化实现）。"""
    return ColorCandidate(
        color=data["color"],
        center_px=(float(data["center_px"][0]), float(data["center_px"][1])),
        corners_px=tuple((float(point[0]), float(point[1])) for point in data["corners_px"]),
        area_px=float(data["area_px"]),
        angle_deg=None if data["angle_deg"] is None else float(data["angle_deg"]),
        quality=None if data["quality"] is None else float(data["quality"]),
    )


class PoolResultCache:
    """pool 检测结果的内容寻址文件缓存。损坏/缺失即重算，写入原子。"""

    def __init__(self, cache_dir: Path = CACHE_DIR, source_files: tuple[Path, ...] = _SOURCE_FILES):
        self._cache_dir = Path(cache_dir)
        self._source_files = tuple(source_files)

    def key_for(self, photo_path: Path, profile_path: Path) -> str:
        """按照片字节 + 档案 JSON 内容 + 生产源码 + cv2/numpy 版本计算缓存 key。"""
        import cv2
        import numpy

        h = hashlib.sha256()
        h.update(Path(photo_path).read_bytes())
        h.update(Path(profile_path).read_bytes())
        for src in self._source_files:
            h.update(src.read_bytes())
        h.update(cv2.__version__.encode())
        h.update(numpy.__version__.encode())
        return h.hexdigest()

    def path_for(self, key: str) -> Path:
        return self._cache_dir / f"{key}.json"

    def load_or_compute(self, key: str, compute: Callable[[], dict]) -> dict:
        """命中返回缓存结果；缺失/损坏则调用 compute 真实计算并原子回填。

        载荷形态：{颜色: [ColorCandidate JSON 载荷, ...]}——读取时反序列化回
        强类型候选（断言统一走属性访问，#1333）。
        """
        path = self.path_for(key)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            return {color: [candidate_from_json(det) for det in dets] for color, dets in raw.items()}
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
            pass  # 缺失或损坏：按 spec 重算（非兜底，是缓存语义本身）
        result = compute()
        self._atomic_write(path, result)
        return result

    @staticmethod
    def _atomic_write(path: Path, result: dict) -> None:
        """临时文件 + 原子 rename：并发 worker 重复写同 key 幂等无害（内容相同）。"""
        payload = {color: [candidate_to_json(det) for det in dets] for color, dets in result.items()}
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f)
            os.replace(tmp_name, path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise
