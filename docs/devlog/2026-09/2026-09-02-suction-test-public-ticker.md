# 2026-09-02：并发撕裂测试改走公开 ticker（#1142）

## 问题核实

`tests/simulator/test_world_model.py::test_render_snapshot_not_torn_under_concurrent_ticker`
（#923/ADR 0025 世界级锁纪律的守卫）手搓后台循环：

```python
def _tick() -> None:
    while not stop.is_set():
        world.physics.step(1)
        world._evaluate_suction()  # noqa: SLF001
```

- 违反 tests/AGENTS.md 纪律 2「断言只走公开接口，禁 `._` 私有」——本处是全仓
  唯一非「接线锁」豁免的 `noqa: SLF001` 压制（其余 3 处均为 gui 接线锁并显式注明
  豁免），也是 `tests/simulator/` 全目录唯一的 `world._xxx()` 私有调用。
- 循环体是生产 `PhysicsTicker._run` 的手工副本（`physics.step` + `on_step`），违反
  根 AGENTS.md「同一功能禁止重复实现」与 tests/AGENTS.md 纪律 4。

核实为真问题（低中）：纪律违规明确，且生产 ticker 演进（改步进粒度/移除 on_step
钩子）时本测试会锁住旧副本而漂移。

## 改动摘要

测试改走公开接口 `world.ticker.start(hz)/stop()`（on_step 已由
`SimWorld.__init__` 装配为 `_evaluate_suction`），零私有调用，删除 `# noqa: SLF001`
与手搓循环。

**关键配速校准**（不改则成空测）：`PhysicsTicker` 按 accumulator 对齐墙钟，单次
窗口过短会「一次都没步进」。实测原 20 次迭代窗口仅 ~2ms，公开 ticker 在任何
hz（200~100000）下该窗口内 sim 推进均为 0——若原样换公开接口会撤掉守卫。故读循环
改为墙钟 120ms 窗口（hz=200，实测窗口内推进 ~110ms ≈ 55 步），并新增空跑守卫
`assert world.physics.sim_time > 0.0`（窗口内物理未推进即失败，杜绝静默空测）。

说明：issue 复查结论中的配速数字（hz=2000 约 250 步/秒、hz 低于 500 不步进）与
实测不符——实测公开 ticker 恒按 ~1:1 墙钟推进（~500 步/秒），关键在窗口墙钟时长
而非 hz；但「窗口过短会空跑」的结论成立。

## 测试结果

- `test_render_snapshot_not_torn_under_concurrent_ticker` 单独跑 5 次全绿
  （~2.2s/次含 xdist 编译）。
- 门禁全绿：`ruff format --check` / `ruff check` / `pytest tests/simulator/ -n 4`。

## 遗留 / 说明

- 撕裂断言（1e-9）实测在任何机制下都几乎不会触发（场景静止、GIL 下读间隙不可达），
  本测试价值在于结构性守卫并发读一致性 + 接线验证，非可复现竞态触发器；断言强度未降。
- #1150 同属「测试触碰生产私有」纪律族，可在后续 PR 收口（本次未动）。
