# GUI 路由 adapter 拆分

日期：2026-08-02

## 修改文件

- `src/embodied_agent/gui/routes.py`
- `src/embodied_agent/gui/api/__init__.py`
- `src/embodied_agent/gui/api/router.py`
- `src/embodied_agent/gui/api/agent.py`
- `src/embodied_agent/gui/api/speech.py`
- `src/embodied_agent/gui/api/media.py`
- `src/embodied_agent/gui/api/eai.py`
- `src/embodied_agent/gui/api/zones.py`
- `src/embodied_agent/gui/api/calibration.py`
- `src/embodied_agent/gui/api/homography.py`
- `src/embodied_agent/gui/api/color_calibration.py`
- `tests/gui/test_route_contract.py`
- `AGENTS.md`
- `src/embodied_agent/gui/AGENTS.md`
- `docs/design/08-gui.md`

## 功能点

- `routes.py` 保持 `create_router` 公开兼容入口，由 `api/router.py` 组合新的 `/api` 路由实例。
- REST handler 按 agent、speech、media、eai、zones、calibration、homography、color_calibration 领域拆分为 adapter；仅调整后端组织，不改变前端 REST 契约。
- 新增路由契约测试，覆盖全部既有 `/api` 方法与路径。

## 测试结果

- GUI 聚焦测试：212 passed。
- 路由契约：63 条。
- 聚焦 Ruff 检查：通过。
- 全量测试：`uv run pytest tests/ -q`，897 passed、8 skipped、72 warnings，85.99 秒。
- E2E：`uv run pytest tests/e2e/ -q`，6 passed，9.93 秒。
- 真实 LM Studio 任务二回放：`uv run pytest tests/replay/test_e2e_replay.py -v`，1 passed，33.07 秒；实际执行，未跳过。

## 遗留问题与下一步

- 无。
