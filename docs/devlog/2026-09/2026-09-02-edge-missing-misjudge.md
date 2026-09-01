# 2026-09-02 #1095 render/webgl/available.py：_is_edge_missing 按文案含 "msedge" 误判 Edge 缺失

## 问题核实（真问题）

`_is_edge_missing` 的 `"msedge" in message.lower()` 分支过宽：已装 Edge 但拉起
失败（策略损坏/更新坏档/权限/杀软拦截）时，playwright driver 把启动命令行回显进
报错——coreBundle.js L56857 把启动失败重写为 `${e.message} Failed to launch
browser.${log}`，log 含 L8900 的 `<launching> ...\msedge.exe ...` 回显，文案必含
"msedge"。当前代码把它误分类为 `edge_missing`（可降级），而正确语义应是后端故障
抛 SimulatorError 不降级（ADR 0025 决策 2）。缺失侧本就被精确的
`Executable doesn't exist` 分支覆盖（driver L32887/L39670），`msedge` 分支对缺失
侧冗余、对故障侧有害。

实证：本机 playwright driver（.venv 内已装版）grep 确认三处关键行；对当前代码直接
调用 `_is_edge_missing` 复现——「缺失」文案判 True（正确）、「已装但崩溃」文案判
True（错误）。补的回归测试修复前 FAIL（证伪），修复后 PASS。

## 变更点

- 生产 `src/simulator/render/webgl/available.py`：`_is_edge_missing` 删除裸
  `"msedge"` 子串分支，只保留精确缺失信号 `"Executable doesn't exist"`；`edge_missing`
  的用户可见 reason 从「系统 Edge 缺失或无法拉起」改为「系统 Edge 缺失」（拉起故障
  不再归属此码，避免误导运维重装 Edge）；同步模块 docstring 与 `_EdgeMissingError`
  docstring（Edge 可执行缺失）。
- 文档同步：`src/simulator/render/availability.py` 模块 docstring 的 `edge_missing`
  说明改为「Edge 可执行缺失——已装 Edge 的拉起故障属后端故障按 SimulatorError 抛，
  不判此码（#1095）」。
- 测试 `tests/simulator/render/webgl/test_webgl_fallback.py`：新增
  `TestEdgeMissingClassification` 回归（走公开接口 `webgl_available`，不注入 probe，
  替换公开 `HeadlessBrowser` 只伪造浏览器 I/O，不 monkeypatch 私有函数 #1150）——
  缺失文案 → `edge_missing`；已装 Edge 拉起故障文案（含 msedge、无缺失信号）→
  SimulatorError 后端故障不降级。CI 无 webgl extra（`sync_playwright` 为 None 会提前
  返回 playwright_missing），测试把 `simulator.render.webgl.browser.sync_playwright`
  置为占位对象跳过该守卫。
- 文档：`tests/simulator/render/webgl/AGENTS.md` 的 test_webgl_fallback.py 词条补
  #1095 回归说明。

## 测试结果

- `uv run pytest tests/simulator/render/webgl/test_webgl_fallback.py -v`：8 passed
  （修复前 #1095 回归用例 FAIL 证伪，修复后 PASS）。
- `uv run pytest tests/simulator/ -n 4`（CI sim job 等效）：528 passed。
- `uv run ruff format --check src/simulator/ tests/simulator/`：通过。
- `uv run ruff check src/simulator/ tests/simulator/`：通过。

## 遗留

- 无。缺省 `_probe` 的分类逻辑现已具备回归覆盖；auto 链错误码与诊断信息随之纠正
  （坏 Edge 不再伪装成环境缺失，而是按后端故障上抛）。
