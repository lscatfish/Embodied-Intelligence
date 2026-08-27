# SPDX-License-Identifier: Apache-2.0
"""标定动作序列引擎（issue #672 期 3 PR-A）。

多步标定流程 = 显式动作序列（插拔式规范 §2.2/§3.3）：流程步骤实现统一四方法
契约 ``prepare / confirm / skip / view``（无 run——prepare 吸收就位动作，多点步
confirm 逐次推进），``SequenceRunner`` 持步骤元组与游标驱动 prepare → confirm/skip
→ 推进。两条硬条款（规范 §2.2）在引擎层强制：

1. **流程状态显式传递**：步骤间传递中间结果的唯一通道是 ctx（会话状态对象）上
   的显式字段——动作产出写入、消费读取都是显式字段，禁止步骤间隐式副作用依赖。
   删除一个步骤等价于状态里少一份产出，其余步骤感知不到。
2. **必需/可选声明 + 缺省回退**：每个步骤以 ``skippable`` 声明自己是流程骨架
   （必需，不可跳）还是增强件（可选，可跳）；可选步骤的产品缺失时，下游以缺省
   语义继续（由各步骤的 view/confirm 自行回退，如杯尖偏心未测量则置零）。

引擎不发明持久化：序列状态（游标/跳过标记）由会话服务对象随会话持有，引擎
实例与所在会话同生命周期；步骤对象零会话状态（全部状态在 ctx 上）。

序列即数据：步骤元组（如 ``homography/sweep.HOMOGRAPHY_SEQUENCE``）是序列的
唯一声明——删除/替换一步只改元组，其余步骤零改动（「删除归中」式抽检的依据）。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

# 步骤状态词表（session_view 聚合的 sequence[].state 取值）
STEP_PENDING = "pending"
STEP_ACTIVE = "active"
STEP_DONE = "done"
STEP_SKIPPED = "skipped"


class SequenceError(Exception):
    """序列驱动错误：未知步骤 / 非当前步骤操作 / 必需步骤不可跳。"""


class CalibrationStep(ABC):
    """标定流程步骤契约（规范 §3.3 四方法形态，#672 裁决定稿）。

    - ``prepare(ctx, payload)``：就位动作（可带载荷，如双触的 side），进入步骤后
      可重复触发；缺省无操作（无需机器就位的步骤不必覆写）。
    - ``confirm(ctx, payload)``：确认推进（可带载荷）。多点步（如扫点）可多次
      调用逐次推进，返回 dict 以 ``done: bool`` 声明本步是否完成——仅 done=True
      时 runner 推进游标。
    - ``skip(ctx)``：跳过本步。必需步（``skippable=False``）在基类直接拒绝；
      可选步覆写 skip 定义缺省语义（无副作用时基类返回缺省跳过结果）。
    - ``view(ctx)``：当前步骤展示视图（纯状态投影，无 I/O），供通用步骤卡片渲染。

    步骤只依赖 ctx（会话状态）+ 构造注入的服务对象，不依赖其他步骤实例。
    """

    id: str = ""
    label: str = ""  # 中文显示名（步骤条渲染）
    skippable: bool = False  # 必需/可选声明（规范 §2.2 硬条款 2）

    async def prepare(self, ctx: Any, payload: dict | None = None) -> dict:
        """就位动作；缺省无操作。"""
        return {"ok": True, "step": self.id}

    @abstractmethod
    async def confirm(self, ctx: Any, payload: dict | None = None) -> dict:
        """确认推进；返回 dict 必须含 ``done: bool``（True = 本步完成）。"""

    async def skip(self, ctx: Any) -> dict:
        """跳过本步；必需步拒绝（规范 §2.2：删除则流程不成立的是骨架步骤）。"""
        if not self.skippable:
            raise SequenceError(f"步骤「{self.label}」（{self.id}）为必需步骤，不可跳过")
        return {"ok": True, "skipped": True, "step": self.id}

    @abstractmethod
    def view(self, ctx: Any) -> dict:
        """当前步骤展示视图（纯投影）。"""


class SequenceRunner:
    """步骤序列驱动器：持步骤元组与游标，prepare → confirm/skip → 推进。

    游标语义：``cursor`` 指向当前待完成步骤；全部完成时 cursor == len(steps)，
    ``current`` 为 None。只有当前步骤可被 prepare/confirm/skip 驱动（复核期的
    单点重扫等越步骤操作由所在步骤自身在 confirm 载荷里承接，不放开游标）。
    """

    def __init__(self, steps: tuple[CalibrationStep, ...]):
        if not steps:
            raise SequenceError("序列至少需要一个步骤")
        ids = [step.id for step in steps]
        if len(set(ids)) != len(ids):
            raise SequenceError(f"序列步骤 id 重复: {ids}")
        self._steps = steps
        self._cursor = 0
        self._skipped: set[str] = set()

    # ─── 状态查询 ───

    @property
    def steps(self) -> tuple[CalibrationStep, ...]:
        return self._steps

    @property
    def cursor(self) -> int:
        return self._cursor

    @property
    def current(self) -> CalibrationStep | None:
        """当前待完成步骤；序列完成时为 None。"""
        if self._cursor >= len(self._steps):
            return None
        return self._steps[self._cursor]

    @property
    def current_id(self) -> str | None:
        step = self.current
        return step.id if step is not None else None

    @property
    def completed(self) -> bool:
        return self._cursor >= len(self._steps)

    def state_of(self, step: CalibrationStep) -> str:
        """步骤状态：游标前 = done/skipped，游标处 = active，其后 = pending。"""
        for index, candidate in enumerate(self._steps):
            if candidate is not step:
                continue
            if index < self._cursor:
                return STEP_SKIPPED if step.id in self._skipped else STEP_DONE
            if index == self._cursor:
                return STEP_ACTIVE
            return STEP_PENDING
        raise SequenceError(f"步骤 {step.id} 不在本序列中")

    def view(self, ctx: Any) -> dict:
        """序列聚合视图：{sequence: [{id, label, state}], current, view}。"""
        current = self.current
        return {
            "sequence": [{"id": step.id, "label": step.label, "state": self.state_of(step)} for step in self._steps],
            "current": current.id if current is not None else None,
            "view": current.view(ctx) if current is not None else {},
        }

    # ─── 驱动 ───

    async def prepare_step(self, ctx: Any, step_id: str, payload: dict | None = None) -> dict:
        """当前步骤的就位动作（幂等可重复，不推进游标）。"""
        step = self._require_current(step_id)
        return await step.prepare(ctx, payload)

    async def confirm_step(self, ctx: Any, step_id: str, payload: dict | None = None) -> dict:
        """确认推进；步骤返回 done=True 才推进游标（多点步逐次推进）。"""
        step = self._require_current(step_id)
        result = await step.confirm(ctx, payload)
        if result.get("done"):
            self._cursor += 1
        return result

    async def skip_step(self, ctx: Any, step_id: str) -> dict:
        """跳过当前步骤（仅可选步），推进游标并记录 skipped 状态。"""
        step = self._require_current(step_id)
        result = await step.skip(ctx)
        self._skipped.add(step.id)
        self._cursor += 1
        return result

    # ─── 内部 ───

    def _step(self, step_id: str) -> CalibrationStep:
        for step in self._steps:
            if step.id == step_id:
                return step
        raise SequenceError(f"未知步骤: {step_id}")

    def _require_current(self, step_id: str) -> CalibrationStep:
        step = self._step(step_id)
        current = self.current
        if current is None or current.id != step_id:
            now = current.id if current is not None else "无（序列已完成）"
            raise SequenceError(f"步骤 {step_id} 不可操作：当前步骤为 {now}")
        return step


__all__ = [
    "CalibrationStep",
    "SequenceError",
    "SequenceRunner",
    "STEP_ACTIVE",
    "STEP_DONE",
    "STEP_PENDING",
    "STEP_SKIPPED",
]
