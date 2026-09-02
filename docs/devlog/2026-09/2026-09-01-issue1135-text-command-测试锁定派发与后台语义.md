# 2026-09-01 issue #1135：/text_command 路由测试锁定「派发发生 + 后台立即返回」语义

## 背景与判定

issue #1135 为 building 全仓静态扫描（分块 T07-gui）的存疑票，指向 `tests/embodied_agent/gui/test_routes.py::TestTextCommand::test_text_command_returns_immediately`（旧测试只断 200 + ok:true，docstring 却称「后台执行，HTTP 立即返回」）。

追溯设计初衷确认疑点属实：

- 路由自首次引入（commit 85b534f0「补充回归测试」）即为 `_spawn_background(gui.handle_text_command(req.text))` + 立即返回，注释明示「意图判断 + 任务启动可能耗时较长，HTTP 立即返回」；测试同批写入，此后仅随 payloads 工厂化/目录重组移动，语义从未被锁定。
- 旧测试用 `AsyncMock(return_value=None)`：路由漏掉派发（改为不调 `handle_text_command`）或退化成同步 `await`，mock 都立即返回，测试照旧绿——两种回归均无测试网兜底。
- 仓库内已有同类假绿修复先例：#1134（speech start 事件循环守护，同文件）把恒真断言改为排序断言，验证了「响应返回前后台推进」这一可判信号。

## 变更点

`test_text_command_returns_immediately` 重写为 `test_text_command_background`（`@pytest.mark.asyncio` + `httpx.AsyncClient(ASGITransport)`，与 #1134 同装配），用阻塞处理器同时锁两个语义：

- 处理器首行记录 `received` 并置 `entered`，随后挂起在 `release` 上；
- 断言 `received == 指令文本` 且 `entered` 置位 → **派发确实发生且文本送达编排器**；
- 断言响应返回后 `release` 仍挂起 → **后台语义**（路由未 await 完整管线）；
- `asyncio.wait_for(..., timeout=5)` 包住 post：路由退化成同步 `await` 时处理器永不返回，5s 超时快速红——避免依赖 httpx 无超时包装导致 220s 挂死。

关键实测发现（修法并非照抄 issue 建议即可）：

- `httpx.ASGITransport.handle_async_request` 直接 `await self.app(...)`，**无任何超时包装**（httpx 0.28.1 源码核实），阻塞 app 会挂死而非 ReadTimeout，故必须显式 `wait_for`；
- 后台任务在 `ac.post` 返回**之后**才被调度（`create_task` 排到下个循环迭代），断言前需 `await asyncio.sleep(0)` 让权一拍（tests/AGENTS.md 允许的让权 sleep）；
- issue 建议的「挂起 Future 作 mock 返回值」不可行：`AsyncMock(return_value=<future>)` 被 await 时只把 future 对象当返回值返回、不等待它，需用真协程内 `await release.wait()` 才能制造阻塞。

## 测试结果

- 双回归场景实测（临时改生产路由后还原，验证即删）：
  - 路由退化成 `await gui.handle_text_command(...)` → 新测试 5s `TimeoutError` 正确 FAIL；
  - 路由漏掉派发 → 新测试「指令文本未送达编排器」断言正确 FAIL；
  - 生产路由 → 新测试 PASS。
- `tests/embodied_agent/gui/test_routes.py` 55/55 通过；`tests/embodied_agent/gui/` 全目录 324/324 通过。
- `ruff check` 通过、`ruff format` 无变化。

## 遗留

- 无。`_spawn_background` 静默吞后台异常（无日志）属另一张存疑票 #1066，本票只强化路由语义锁定，不越界。
