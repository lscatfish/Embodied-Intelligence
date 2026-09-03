# SPDX-License-Identifier: Apache-2.0
"""装配接线锁（issue #429 → #1333 W3b v2）：AgentContext 显式化的结构性锁。

行为锁文件守运行效果；本文件守装配结构——ctx 不再承载板跟随/搜索字段与
check_cancel 代理，任务工厂构造期显式装配窄依赖（explorer/板跟随触发裁决），
并共享同一 CancellationGuard。视觉搜索已随 #1333 W3b-B2 退役（无 _visual_search）。

接线锁豁免（tests/AGENTS.md 核心纪律 2，issue #685）：本文件刻意读写任务对象
与窄依赖的 `._` 私有字段，断言构造期装配关系（谁注入谁、共享哪个守卫实例）——
锁的就是接线本身，无公开接口可走，故豁免「断言只走公开接口」；生产装配
重组时本文件变红属预期信号，随重组同 PR 更新。
"""

from __future__ import annotations

import sys
from pathlib import Path

# 复用 test_agent_flow 的真 AgentContext 工厂（tests/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agent_flow import make_ctx  # noqa: E402

from embodied_agent.agent.observation.explorer import ObservationExplorer  # noqa: E402
from embodied_agent.agent.registry import TASK_SPECS_BY_NAME  # noqa: E402


def test_context_no_longer_carries_wiring_fields_or_cancel_proxy(tmp_path):
    """AgentContext 不再暴露板跟随/搜索字段与 check_cancel 代理（issue #429）。"""
    ctx, _, _ = make_ctx(tmp_path)

    assert not hasattr(ctx, "board_follow")
    assert not hasattr(ctx, "visual_search")
    assert not hasattr(ctx, "check_cancel")
    assert hasattr(ctx, "cancel")
    # 观察点配置 v2 字段（#1333 W3b）：sites 恒注入（explorer/executor 装配源）
    assert ctx.sites is not None


def test_task1_factory_shares_cancel_guard(tmp_path):
    """task1 工厂构造期注入 ctx.cancel 同一守卫实例。"""
    ctx, _, _ = make_ctx(tmp_path)

    task1 = TASK_SPECS_BY_NAME["task1"].factory(ctx)

    assert task1._cancel is ctx.cancel


def test_task2_factory_wires_narrow_dependencies(tmp_path):
    """task2 工厂构造期装配 explorer/follower/executor，全链共享守卫与日志入口。

    #1333 W3b v2：explorer（观察域唯一 I/O 编排）恒接线；板跟随收缩为单依赖
    （workspace）触发裁决；视觉搜索/归中双拍已退役（executor 不再接线）。
    """
    ctx, _, _ = make_ctx(tmp_path)

    task2 = TASK_SPECS_BY_NAME["task2"].factory(ctx)

    assert task2._cancel is ctx.cancel
    assert task2._board_follow is not None
    assert not hasattr(task2, "_visual_search")  # 视觉搜索已退役（#1333 W3b-B2）
    assert isinstance(task2._explorer, ObservationExplorer)

    follower = task2._board_follow
    assert follower._workspace is ctx.workspace  # 单依赖：不再持有 robot/vision
    assert not hasattr(follower, "_robot")
    assert not hasattr(follower, "_vision")

    explorer = task2._explorer
    assert explorer._robot is ctx.robot
    assert explorer._vision is ctx.vision
    assert explorer._workspace is ctx.workspace
    assert explorer._sites is ctx.sites

    executor = task2._step_executor
    assert executor._robot is ctx.robot
    assert executor._vision is ctx.vision
    assert executor._workspace is ctx.workspace
    assert executor._cancel is ctx.cancel
    assert executor._follower is follower
    assert executor._explorer is explorer
    assert executor._sites is ctx.sites
    # #1362：逐步多目测高已退役——executor 不接线 multiview，改为高度域接线
    # （service/builder 与 runner 同实例共享，builder 补测的多目来源 = ctx.multiview）
    assert not hasattr(executor, "_multiview")
    assert executor._heights is task2._heights
    assert executor._height_builder is task2._height_builder
    assert executor._height_builder._multiview is ctx.multiview
    assert executor._height_builder._explorer is explorer
    assert not hasattr(executor, "_searcher")  # 视觉搜索已退役
    assert not hasattr(executor, "_measurement")  # 归中双拍接线已退役（#1333 W3b-B2）
    assert executor._log.__self__ is ctx
