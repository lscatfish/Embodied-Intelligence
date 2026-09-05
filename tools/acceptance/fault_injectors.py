# SPDX-License-Identifier: Apache-2.0
"""仿真故障注入（#1341 纪律 3：只改 simulator 世界状态，不写 Agent 状态）。

技术形态：工具是跨进程消费方，无法持有 `SimWorld` 对象实例——注入经仿真面板
公开 REST 端点（GET/POST /api/...），这些端点是 SimWorld 公开状态序列化入口
（端点清单见 src/simulator/web/app.py）。契约函数形态保持建议签名
（``inject_fault(event, *, world)``）：``world`` 参数在此实现里 = 面板 REST
会话（``PanelApi``），语义是「已启动 simulator 的公开状态通道」，微调理由
记录在本模块 docstring 与 README。

注入端点集合（全部面板公开裁判端点）：
- POST /api/tray/move {x, y, yaw}（工作台局部系；落点围栏钳制）
- POST /api/blocks/{color}/move {x, y, yaw}（工作台局部系；持有中/场景锁拒绝 409）
- POST /api/panel/release（关泵 = 解焊沉降落定，「掉落」语义）
- POST /api/panel/fail_next_capture（一次一采图失败注入）
- POST /api/panel/right_block / rotate_yaw（备用手工干预参考）

坐标纪律：场景参数一律记**基系**；发出前经 `simulator.world.coords` 权威纯函数
换算成工作台局部系（同一功能禁止重复实现，不复制 yaw 平面变换公式）。运行期
真值（工作台/托盘/块/槽）全部来自 GET /api/panel/view 公开载荷。

失败记录纪律（#1341 纪律 2）：注入失败（HTTP 错误/端点拒动/回执非预期）必须
如实记录 ``FaultInjectionResult(success=False, reason=...)``，不伪造注入成功。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import httpx

from simulator.world.coords import base_to_table, table_to_base
from tools.acceptance.scenarios import FaultMode, FaultSpec, LayoutSpec, source_center

# HTTP 单请求超时（秒）：面板是本地服务，慢于该值时按注入失败如实记录
_PANEL_TIMEOUT_S = 10.0


class PanelApiError(RuntimeError):
    """面板 HTTP 通道故障（连接/状态码异常），如实入注入结果原因。"""


@dataclass
class PanelApi:
    """仿真面板 REST 会话（公开端点薄封装，无私有状态访问）。

    ``base_url`` 形如 ``http://127.0.0.1:8090``；``client`` 可在测试/干跑中注入
    替身（见 selfcheck.py）。httpx 是仓库 dev 依赖（根 AGENTS.md 强制全 extras
    环境），无新增依赖。
    """

    base_url: str
    client: httpx.AsyncClient | None = None
    timeout_s: float = _PANEL_TIMEOUT_S

    def __post_init__(self) -> None:
        self._owns_client = self.client is None
        if self.client is None:
            self.client = httpx.AsyncClient(timeout=self.timeout_s, follow_redirects=False)

    async def close(self) -> None:
        if self._owns_client and self.client is not None:
            await self.client.aclose()
            self.client = None

    async def _get(self, path: str) -> dict:
        if self.client is None:
            raise PanelApiError("PanelApi 已关闭")
        try:
            response = await self.client.get(f"{self.base_url}{path}")
        except httpx.HTTPError as exc:
            raise PanelApiError(f"GET {path} 请求失败: {exc}") from exc
        if response.status_code != 200:
            raise PanelApiError(f"GET {path} 状态码 {response.status_code}: {response.text[:200]}")
        return response.json()

    async def _post(self, path: str, body: dict | None = None) -> dict:
        if self.client is None:
            raise PanelApiError("PanelApi 已关闭")
        try:
            response = await self.client.post(f"{self.base_url}{path}", json=body)
        except httpx.HTTPError as exc:
            raise PanelApiError(f"POST {path} 请求失败: {exc}") from exc
        if response.status_code != 200:
            raise PanelApiError(f"POST {path} 状态码 {response.status_code}: {response.text[:200]}")
        return response.json()

    async def view(self) -> dict:
        """面板公开视图（引擎真值直喂面板的内部通道字段，全部为公开序列化字段）。"""
        return await self._get("/api/panel/view")

    async def snapshot(self) -> dict:
        """对外世界快照（SimWorld.snapshot() 原样透出，协议字段一字不改）。"""
        return await self._get("/api/snapshot")

    async def scene_lock_status(self) -> bool:
        """场景锁状态（web 层会话态）。"""
        data = await self._get("/api/scene/lock")
        return bool(data.get("locked"))


@dataclass(frozen=True)
class FaultInjectionResult:
    """一次注入结果（失败如实记录，不伪造成功；时间戳 UTC）。"""

    name: str
    endpoint: str
    success: bool
    reason: str  # 空 = 成功
    requested: dict  # 请求描述（基系目标 + 局部系载荷）
    actual: dict | None  # 注入后读回真值（视图实体位姿/状态）
    wall_time: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="milliseconds"))


# ---------- 坐标解析（纯函数，独立可测） ----------


def _base_axis(value: float | str | None, view: dict, layout: LayoutSpec, axis: str) -> float:
    """单个坐标解析：数字=基系；符号参考 = ``$slot:<color>``/``$block:<color>``/``$source_center``。"""
    if value is None:
        raise ValueError(f"{axis} 坐标缺失（absolute 模式需显式给出或引用符号）")
    if not isinstance(value, str):
        return float(value)
    if value == "$source_center":
        cx, cy = source_center(layout)
        return cx if axis == "x" else cy
    if value.startswith("$slot:"):
        return _slot_base(value.removeprefix("$slot:"), view, layout, axis)
    if value.startswith("$block:"):
        return _block_base(value.removeprefix("$block:"), view, axis)
    raise ValueError(f"未知坐标符号: {value}")


def _slot_base(color: str, view: dict, layout: LayoutSpec, axis: str) -> float:
    """槽心基系坐标：托盘局部系 → 工作台局部系 → 基系（权威 coords 纯函数）。"""
    slot = next(s for s in view["tray"]["slots"] if s["color"] == color)
    tray = view["tray"]
    wx, wy = table_to_base(tray["x"], tray["y"], tray["yaw"], slot["x"], slot["y"])
    wb = view["workbench"]
    bx, by = table_to_base(wb["x"], wb["y"], wb["yaw"], wx, wy)
    return bx if axis == "x" else by


def _block_base(color: str, view: dict, axis: str) -> float:
    """方块当前基系坐标（视图 pose3d 真值现读）。"""
    block = next(b for b in view["blocks"] if b["color"] == color)
    return block["pose3d"]["x"] if axis == "x" else block["pose3d"]["y"]


def _yaw_from_quat(pose3d: dict) -> float:
    """基系 yaw（绕世界 Z 平面角，四元数 → 双参数 atan2；仅平面姿态语义）。"""
    qw, qz = float(pose3d["qw"]), float(pose3d["qz"])
    norm = qw * qw + qz * qz
    if norm <= 1e-12:
        return 0.0
    return math.atan2(2.0 * (qw * qz), 1.0 - 2.0 * qz * qz)


def endpoint_truth(fault: FaultSpec, view: dict, layout: LayoutSpec) -> tuple[float, float, float]:
    """端点实体现读基系 (x, y, yaw)；非实体端点返回 (0, 0, 0) 基线。"""
    if fault.endpoint == "/api/tray/move":
        p = view["tray"]["pose3d"]
        return (p["x"], p["y"], _yaw_from_quat(p))
    if "/api/blocks/" in fault.endpoint:
        color = fault.endpoint.rsplit("/", 2)[1]
        p = next(b for b in view["blocks"] if b["color"] == color)["pose3d"]
        return (p["x"], p["y"], _yaw_from_quat(p))
    return (0.0, 0.0, 0.0)


def resolve_base_target(fault: FaultSpec, view: dict, layout: LayoutSpec) -> tuple[float, float, float]:
    """解析故障目标（基系 x/y/yaw）。

    - delta 模式：Endpoint 真值 + 数字增量（x/y 为基系增量，yaw 为弧度增量）；
    - absolute 模式：x/y 均为数字基系坐标或符号引用；yaw 缺省取端点真值；
    - ``offset_dx/offset_dy``：仅符号引用（$slot 等）解析后附加的基系偏移（米）——
      用于「槽心旁 N mm」类歧义落点（#1403 评审偏离 b）。
    """
    if fault.mode is FaultMode.DELTA:
        tx, ty, tyaw = endpoint_truth(fault, view, layout)
        return (tx + float(fault.x or 0.0), ty + float(fault.y or 0.0), tyaw + float(fault.yaw or 0.0))
    tx = _base_axis(fault.x, view, layout, "x")
    ty = _base_axis(fault.y, view, layout, "y")
    if isinstance(fault.x, str):
        tx += float(fault.offset_dx or 0.0)
    if isinstance(fault.y, str):
        ty += float(fault.offset_dy or 0.0)
    _, _, byaw = endpoint_truth(fault, view, layout)
    return (tx, ty, float(fault.yaw) if fault.yaw is not None else byaw)


def build_request_body(fault: FaultSpec, target: tuple[float, float, float], view: dict) -> dict:
    """基系目标 → 工作台局部系 {x, y, yaw}（唯一换算点，权威 coords 纯函数）。"""
    wb = view["workbench"]
    wx, wy = base_to_table(wb["x"], wb["y"], wb["yaw"], target[0], target[1])
    return {"x": wx, "y": wy, "yaw": target[2] - wb["yaw"]}


# ---------- 注入执行 ----------


async def inject_fault(fault: FaultSpec, *, world: PanelApi, layout: LayoutSpec) -> FaultInjectionResult:
    """执行一次故障注入（``world`` = 面板公开状态通道，见模块 docstring）。

    步骤：现读视图 → 解析基系目标 → 权威换算局部系 → POST → 读回实体真值。
    任何失败（网络/状态码/端点拒动/目标解析失败）都如实进 result.reason。
    """
    try:
        view = await world.view()
    except PanelApiError as exc:
        return FaultInjectionResult(
            name=fault.name, endpoint=fault.endpoint, success=False, reason=str(exc), requested={}, actual=None
        )
    try:
        # 无坐标体端点（release / fail_next_capture）不解析目标；其余走坐标链路
        if _fault_needs_body(fault):
            target = resolve_base_target(fault, view, layout)
            body = build_request_body(fault, target, view)
        else:
            target, body = (0.0, 0.0, 0.0), None
    except (ValueError, KeyError, StopIteration) as exc:
        return FaultInjectionResult(
            name=fault.name,
            endpoint=fault.endpoint,
            success=False,
            reason=f"目标解析失败: {exc}",
            requested={"note": fault.note},
            actual=None,
        )
    try:
        resp = await world._post(fault.endpoint, body=body)
    except PanelApiError as exc:
        return FaultInjectionResult(
            name=fault.name,
            endpoint=fault.endpoint,
            success=False,
            reason=str(exc),
            requested={"base_target": list(target), "body": body, "note": fault.note},
            actual=None,
        )
    req: dict[str, Any] = {"base_target": list(target), "body": body, "note": fault.note}
    ok, reason = True, ""
    # release / fail_next_capture 走结构化 ok 字段（面板错误语义：HTTP 200 + ok:false）
    if fault.endpoint == "/api/panel/release":
        ok, reason = bool(resp.get("ok")), str(resp.get("reason", ""))
    elif fault.endpoint == "/api/panel/fail_next_capture":
        ok, reason = bool(resp.get("ok")), str(resp.get("reason", ""))
    req["response"] = resp
    try:
        actual = _read_back(fault, await world.view())
    except PanelApiError as exc:
        actual = {"readback_failed": str(exc)}
    return FaultInjectionResult(
        name=fault.name, endpoint=fault.endpoint, success=ok, reason=reason, requested=req, actual=actual
    )


def _fault_needs_body(fault: FaultSpec) -> bool:
    """需要 {x,y,yaw} body 的端点：tray/blocks 移动；release 与 fail_next_capture 无体。"""
    return fault.endpoint in ("/api/tray/move",) or "/api/blocks/" in fault.endpoint


def _read_back(fault: FaultSpec, view: dict) -> dict:
    """注入后读回实体真值（视图公开字段）。"""
    if fault.endpoint == "/api/tray/move":
        return {"kind": "tray", **view["tray"]["pose3d"]}
    if "/api/blocks/" in fault.endpoint:
        color = fault.endpoint.rsplit("/", 2)[1]
        block = next(b for b in view["blocks"] if b["color"] == color)
        return {"kind": "block", "color": color, **block["pose3d"], "state": block["state"]}
    if fault.endpoint == "/api/panel/release":
        return {"kind": "toolhead", "holding": view["toolhead"]["holding"], "pump_on": view["toolhead"].get("pump_on")}
    if fault.endpoint == "/api/panel/fail_next_capture":
        return {"kind": "capture_fail"}
    return {"kind": "unknown"}


__all__ = [
    "PanelApi",
    "PanelApiError",
    "FaultInjectionResult",
    "inject_fault",
    "resolve_base_target",
    "build_request_body",
    "endpoint_truth",
]
