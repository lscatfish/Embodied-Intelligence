# SPDX-License-Identifier: Apache-2.0
"""任务卡像素契约服务（#960 / ADR 0025：任务卡内容进不可变渲染契约）。

`CardTextureService` 是任务卡图片解码/规范化/占位卡的**全仓唯一实现**——上传端
（web/routes/scene.py，经 `validate_upload`，坏图 422 旧图保持）与渲染端
（RenderState.snapshot 两阶段，经 `resolve`）共用同一私有规范化函数，route、
WebGL、OptiX 不得各写一份解码逻辑。

渲染真值 = `CardTextureSnapshot`（width/height/rgb8/fingerprint）：
- `rgb8` 逐行紧密排列、RGB 通道、每通道 uint8、按 sRGB 样本解释（解码自
  `cv2.imdecode(..., IMREAD_UNCHANGED)` 后统一：灰度扩 RGB、BGR 转 RGB、BGRA
  先以白底做 straight-alpha 合成再转 RGB）；
- `fingerprint` 对 `width || height || rgb8` 求 SHA-256（width/height 定长
  4 字节 big-endian，避免拼接歧义）——同一像素不同压缩编码得到同一资源身份，
  WebGL 增量纹理同步以它判「内容是否变化」；
- 无上传图（encoded=None/空）是合法状态：生成本模块唯一的确定性占位卡
  （212×300 白底黑框 `TASK <slot>`，A5 竖版比例，cv2.putText——观感近似旧 JS
  占位卡，关键是确定性：同槽同指纹、跨槽不同）。

原始上传字节仍是 GET API 与布局存档的无损真值——本模块不保存、不重编码原始
字节；`source_digest = sha256(encoded)` 只用作缓存键避免重复解码。缓存为实例内
小容量（上限 8）FIFO，`threading.Lock` 保护，只存不可变值对象（rgb8 为
`ndarray.tobytes()` 产物，不返回可写 ndarray）。
"""

from __future__ import annotations

import hashlib
import struct
import threading
from collections import OrderedDict
from dataclasses import dataclass

import cv2
import numpy as np

from simulator.world.errors import SimulatorError

# 缓存上限（槽数固定 2，上限 8 覆盖「上传新图 + 布局来回切换」的工作集）
_CACHE_LIMIT = 8
# 渲染消费的卡图长边上限（像素）：超过即降采样——WebGL 纹理安全上限
_CARD_IMAGE_MAX_SIDE = 1600
# 占位卡画布（px）：A5 竖版比例（148×210，短边沿 x、长边沿 y，#1423；212×300
# ≈ 1.43px/mm——较旧 240×180/120×90mm 的 2.0px/mm 约降 28%，issue #1423 示例值），
# 观感对齐旧 JS 占位卡（白底黑框 + TASK n）
_PLACEHOLDER_WIDTH = 212
_PLACEHOLDER_HEIGHT = 300


@dataclass(frozen=True, slots=True)
class CardTextureSnapshot:
    """规范化任务卡纹理（不可变值对象：rgb8 为紧密 RGB bytes，fingerprint 为像素身份）。"""

    slot_index: int
    width: int
    height: int
    rgb8: bytes
    fingerprint: str


def _pixel_fingerprint(width: int, height: int, rgb8: bytes) -> str:
    """渲染指纹：SHA-256(width || height || rgb8)，宽高定长 4 字节 big-endian。

    指纹对规范化像素而非原始编码求值——同一图重新编码（不同压缩参数）得到同一
    资源身份，WebGL 端据此跳过未变槽的纹理重传。
    """
    digest = hashlib.sha256()
    digest.update(struct.pack(">II", width, height))
    digest.update(rgb8)
    return digest.hexdigest()


class CardTextureService:
    """任务卡图片规范化 + 小容量缓存（deep module：解码/占位/指纹唯一实现）。

    线程安全（缓存读写经实例锁；解码在锁外进行，多线程并发 resolve 同一图至多
    重复解码一次，产物值语义确定相等）。decode/哈希不得由调用方放进 world/state
    锁区间（#960 锁纪律）。
    """

    def __init__(self, cache_limit: int = _CACHE_LIMIT) -> None:
        self._lock = threading.Lock()
        # 缓存键 = (slot_index, sha256(encoded))：值对象的 slot_index 是身份一部分，
        # 同图不同槽各自持条目（指纹不含 slot，但不跨槽复用值对象）
        self._cache: OrderedDict[tuple[int, str], CardTextureSnapshot] = OrderedDict()
        self._cache_limit = cache_limit
        # 同槽上次输入记忆 {slot: (encoded, digest)}：world 冻结 bytes 引用稳定
        # （set_card_image 原子替换 + 快照冻结引用），同一 bytes 对象连续帧直接
        # 复用 digest 跳过全量 sha256——编码大图时逐帧哈希是缓存命中路径的主要
        # 开销（评审 M3 快速路径；记忆条目最多槽数条，旧 bytes 引用替换时释放）
        self._last_inputs: dict[int, tuple[bytes, str]] = {}

    def resolve(self, slot_index: int, encoded: bytes | None) -> CardTextureSnapshot:
        """原始编码字节 → 规范化纹理快照（渲染链路消费）。

        无图（encoded=None/空）返回确定性占位卡，不抛错——「无图」是合法业务
        状态；非空坏图抛 SimulatorError（渲染器不做 catch 后回占位卡）。
        """
        if not encoded:
            return self._placeholder(slot_index)
        return self._normalize(slot_index, encoded)

    def validate_upload(self, slot_index: int, encoded: bytes) -> CardTextureSnapshot:
        """上传校验：与 resolve 走同一规范化函数，只是不允许空值。

        空体由路由层先拦（400）；到达这里的字节必须可解码，否则抛 SimulatorError
        （路由转 422，旧图保持不变）。返回值供调用方丢弃或记录（上传不落派生
        像素——GET/布局存档仍是原始字节真值）。
        """
        if not encoded:
            raise SimulatorError("上传内容为空：需要可解码图片字节")
        return self._normalize(slot_index, encoded)

    # ---------- 内部 ----------

    def _normalize(self, slot_index: int, encoded: bytes) -> CardTextureSnapshot:
        """解码 + 规范化为 RGB8（validate_upload/resolve 唯一共用路径）。"""
        # 快速路径（M3）：同槽上次输入为同一 bytes 对象 → 复用记忆 digest，跳过
        # 全量 sha256（锁外哈希，锁只护记忆读写；竞态最坏重复算一次 digest，值
        # 语义确定不受影响）
        with self._lock:
            last = self._last_inputs.get(slot_index)
        if last is not None and last[0] is encoded:
            key = (slot_index, last[1])
        else:
            digest = hashlib.sha256(encoded).hexdigest()
            with self._lock:
                self._last_inputs[slot_index] = (encoded, digest)
            key = (slot_index, digest)
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            return cached
        decoded = cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
        if decoded is None:
            raise SimulatorError(f"任务卡 {slot_index} 图片解码失败：字节不是可识别的图片格式")
        if decoded.dtype != np.uint8:
            raise SimulatorError(f"任务卡 {slot_index} 图片不支持：仅接受每通道 8 位的图片")
        if decoded.ndim == 2:
            rgb = cv2.cvtColor(decoded, cv2.COLOR_GRAY2RGB)
        elif decoded.ndim == 3 and decoded.shape[2] == 3:
            rgb = cv2.cvtColor(decoded, cv2.COLOR_BGR2RGB)
        elif decoded.ndim == 3 and decoded.shape[2] == 4:
            rgb = _composite_bgra_over_white(decoded)
        else:
            channels = decoded.shape[2] if decoded.ndim == 3 else 1
            raise SimulatorError(f"任务卡 {slot_index} 图片不支持：未知通道数 {channels}")
        # 降采样（2026-09-28 赛前夜实测根因）：手机原图（3072~4096 长边）解码后
        # RGB8 达 19~38MB/张，WebGL 纹理上传即卡死出图页（面板换图复现）——渲染
        # 消费统一压到长边 _CARD_IMAGE_MAX_SIDE（INTER_AREA 重采样）；原始编码字节
        # 仍是 world/GET/布局存档真值，不受本规范化影响
        _h, _w = rgb.shape[:2]
        _scale = _CARD_IMAGE_MAX_SIDE / max(_h, _w)
        if _scale < 1.0:
            rgb = cv2.resize(rgb, (int(round(_w * _scale)), int(round(_h * _scale))), interpolation=cv2.INTER_AREA)
        height, width = rgb.shape[:2]
        if width <= 0 or height <= 0:
            raise SimulatorError(f"任务卡 {slot_index} 图片尺寸非法: {width}x{height}")
        rgb8 = rgb.tobytes()  # 逐行紧密 RGB（不可变 bytes，缓存与快照共用安全）
        snapshot = CardTextureSnapshot(
            slot_index=slot_index,
            width=width,
            height=height,
            rgb8=rgb8,
            fingerprint=_pixel_fingerprint(width, height, rgb8),
        )
        with self._lock:
            self._cache[key] = snapshot
            while len(self._cache) > self._cache_limit:
                self._cache.popitem(last=False)  # FIFO 逐出最旧
        return snapshot

    def _placeholder(self, slot_index: int) -> CardTextureSnapshot:
        """确定性占位卡：212×300 白底黑框 + TASK <slot>（同槽 fingerprint 稳定）。

        占位不进缓存（生成便宜且确定），跨槽因 slot_index 入画布与指纹都不同。
        """
        canvas = np.full((_PLACEHOLDER_HEIGHT, _PLACEHOLDER_WIDTH, 3), 245, dtype=np.uint8)
        cv2.rectangle(canvas, (4, 4), (_PLACEHOLDER_WIDTH - 5, _PLACEHOLDER_HEIGHT - 5), (0, 0, 0), 4)
        text = f"TASK {slot_index}"
        font = cv2.FONT_HERSHEY_SIMPLEX
        scale, thickness = 1.6, 3
        (text_w, text_h), baseline = cv2.getTextSize(text, font, scale, thickness)
        org = (
            (_PLACEHOLDER_WIDTH - text_w) // 2,
            (_PLACEHOLDER_HEIGHT + text_h - baseline) // 2,
        )
        cv2.putText(canvas, text, org, font, scale, (0, 0, 0), thickness, cv2.LINE_AA)
        rgb8 = canvas.tobytes()  # 画布为黑白灰（BGR=RGB），直接按 RGB 语义解释
        return CardTextureSnapshot(
            slot_index=slot_index,
            width=_PLACEHOLDER_WIDTH,
            height=_PLACEHOLDER_HEIGHT,
            rgb8=rgb8,
            fingerprint=_pixel_fingerprint(_PLACEHOLDER_WIDTH, _PLACEHOLDER_HEIGHT, rgb8),
        )


def _composite_bgra_over_white(bgra: np.ndarray) -> np.ndarray:
    """BGRA → RGB：白底 straight-alpha 合成再转 RGB（本模块唯一 alpha 数学）。

    out = alpha/255 · fg + (1 - alpha/255) · 白底，float32 计算后四舍五入回 uint8。
    """
    alpha = bgra[:, :, 3:4].astype(np.float32) / 255.0
    foreground = bgra[:, :, :3].astype(np.float32)
    background = np.full_like(foreground, 255.0)
    composed = np.rint(alpha * foreground + (1.0 - alpha) * background).astype(np.uint8)
    return cv2.cvtColor(composed, cv2.COLOR_BGR2RGB)
