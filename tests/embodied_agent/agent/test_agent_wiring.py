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

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# 复用 test_agent_flow 的真 AgentContext 工厂（tests/agent 目录入 sys.path）
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_agent_flow import make_ctx  # noqa: E402

from embodied_agent.agent.height.profile import BLOCK_HEIGHT_COLORS, ManualHeightProfileStore  # noqa: E402
from embodied_agent.agent.observation.explorer import ObservationExplorer  # noqa: E402
from embodied_agent.agent.orchestrator import AgentOrchestrator  # noqa: E402
from embodied_agent.agent.registry import TASK_SPECS_BY_NAME  # noqa: E402
from embodied_agent.gui.api.assembly_heights import create_assembly_heights_router  # noqa: E402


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
    #1364 组合根收敛：高度域 explorer/heights/height_builder 由组合根注入 ctx，
    任务工厂只消费不另建——与 GUI API / Orchestrator 共享同一实例。
    """
    ctx, _, _ = make_ctx(tmp_path)

    task2 = TASK_SPECS_BY_NAME["task2"].factory(ctx)

    assert task2._cancel is ctx.cancel
    assert task2._board_follow is not None
    assert not hasattr(task2, "_visual_search")  # 视觉搜索已退役（#1333 W3b-B2）
    assert isinstance(task2._explorer, ObservationExplorer)
    # #1364：工厂消费 ctx 注入的高度域实例（禁止各自读盘缓存）
    assert task2._explorer is ctx.explorer
    assert task2._heights is ctx.heights
    assert task2._height_builder is ctx.height_builder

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
    # #1402：#1399 安全释放配置链（recovery_safe_release_xy_m/release_clearance_m/
    # grip_press_m）经 ctx.config 直传生产 executor——接线锁住配置实例同一性，
    # 防后续改回 config=None（失去 #1399 恢复链配置驱动）
    assert executor._config is ctx.config
    # #1362：逐步多目测高已退役——executor 不接线 multiview，改为高度域接线
    # （service/builder 与 runner 同实例共享，builder 补测的多目来源 = ctx.multiview）
    assert not hasattr(executor, "_multiview")
    assert executor._heights is ctx.heights
    assert executor._height_builder is ctx.height_builder
    assert executor._height_builder._multiview is ctx.multiview
    assert executor._height_builder._explorer is explorer
    assert not hasattr(executor, "_searcher")  # 视觉搜索已退役
    assert not hasattr(executor, "_measurement")  # 归中双拍接线已退役（#1333 W3b-B2）
    assert executor._log.__self__ is ctx


def test_task2_factory_requires_composition_root_wiring(tmp_path):
    """未接线高度域（ctx.heights 等为 None）时任务工厂显式报错，不自建读盘实例。"""
    ctx, _, _ = make_ctx(tmp_path)
    ctx.heights = None
    ctx.height_builder = None
    ctx.explorer = None

    with pytest.raises(RuntimeError, match="组合根未接线高度域"):
        TASK_SPECS_BY_NAME["task2"].factory(ctx)


def test_height_composition_root_shares_single_instance_across_consumers(tmp_path):
    """#1364 组合根收敛：正式任务二、GUI API、Orchestrator 共享同一 service/store。

    模拟 cli.py::serve 的装配顺序（唯一 ManualHeightProfileStore + BlockHeightService
    + BlockHeightCatalogBuilder + 共享 explorer）：
    - Orchestrator 经构造参数注入同一 service（B5 高度命令）；
    - task2 工厂消费 ctx 注入的同一 service/builder/explorer；
    - GUI API 路由经 create_router 注入同一 store——服务端 PUT 后 service 会话
      冻结的 manual_profile_revision 同步可见（行为可观测等价 + 单一构造点）。

    本测试刻意读写 `._` 私有字段断言装配关系（接线锁豁免，tests/AGENTS.md
    核心纪律 2，#685）：锁的就是「谁注入谁、是否同一实例」。
    """
    ctx, _, _ = make_ctx(tmp_path)
    store = ctx.heights._profile_store  # 组合根创建的唯一 store
    assert isinstance(store, ManualHeightProfileStore)

    # Orchestrator 与 task2 共享同一 service 实例
    orch = AgentOrchestrator(ctx, height_service=ctx.heights)
    assert orch._height_service is ctx.heights

    task2 = TASK_SPECS_BY_NAME["task2"].factory(ctx)
    assert task2._heights is ctx.heights
    assert task2._height_builder is ctx.height_builder

    # GUI API 路由与 service 共享同一 store：PUT 经路由写入 → service.start_session
    # 冻结的 manual_profile_revision 同步推进（同一 store 实例，非各自读盘缓存）
    app = FastAPI()
    app.include_router(create_assembly_heights_router(store), prefix="/api")
    client = TestClient(app)
    heights_mm = {color: None for color in BLOCK_HEIGHT_COLORS}
    heights_mm["RED"] = 30.5
    saved = client.put("/api/assembly/heights", json={"expected_revision": 1, "heights_mm": heights_mm})
    assert saved.status_code == 200
    assert saved.json()["revision"] == 2

    session = ctx.heights.start_session("s-comp")
    assert session.manual_profile_revision == 2
    ctx.heights.end_session("s-comp")
