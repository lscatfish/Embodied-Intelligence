# 2026-08-14 共享 SSLContext HTTP 客户端工厂（issue #355，#354 阶段 1）

## 修改文件

- `src/embodied_agent/net/http.py`（新增）：`shared_ssl_context()`（lru_cache 缓存一份
  `ssl.create_default_context(cafile=certifi.where())`，与 httpx 默认 verify=True 等价）
  + `new_async_client(**kwargs)` / `new_client(**kwargs)`（注入共享 ctx 作 `verify=`，
  调用方显式传 verify 时尊重调用方，其余参数透传）
- `src/embodied_agent/net/__init__.py`：re-export 三个工厂接口
- `src/embodied_agent/speech/client.py`：`SpeechClient._http` 急切构造改走工厂
- `src/embodied_agent/ai/client.py`：`AsyncOpenAI` ×2（`__init__`/`apply_config`）注入
  `http_client=` 工厂产物（SDK 注入 client 后 timeout 由 client 接管，timeout 搬到工厂
  构造上，对外 timeout_s 效果不变；close 语义不变——关的是自己构造的 client）；
  探活懒建 `httpx.Client` 改走工厂同步版
- `src/embodied_agent/health.py`：语音健康检查懒建 `httpx.Client` 改走工厂同步版
- `src/embodied_agent/gui/api/speech.py`：`_box_health` 每次新建的 AsyncClient 改走工厂
- `tests/conftest.py`：LM Studio 探测 `OpenAI` 注入工厂同步 client（0.3s 超时效果不变）
- `tests/net/test_http_factory.py`（新增）：ctx 缓存同一对象 / 工厂构造 <0.5s（宽松上界）
  / timeout 透传生效 / 显式 verify 不被覆盖
- `src/embodied_agent/AGENTS.md`：顶层文件地图补 `net/http.py` 条目

## 新增/变更功能点

- 进程内（每 xdist worker）SSLContext 只初始化一次；client 仍各自构造各自持有，
  不引入跨事件循环单例，close/生命周期语义完全不变
- AIClient 经 openai SDK `http_client=` 注入共享 ctx client，timeout 语义由 client 承载
- 不碰 ASGITransport 的 gui 测试 client（无 SSL 初始化成本）

## 测试结果

- `uv run ruff check src/ tests/` 与 `ruff format --check`：通过
- 重点回归 `tests/net tests/speech/test_speech_client.py tests/agent/test_core_modules.py
  tests/agent/test_config_hot_update.py`：80 passed（含 4 个新测试），各测 <5s
- 全量 `uv run pytest tests/ -q`：1418 passed, 2 skipped，91s
- 前后耗时对比（同批次 `--durations`，基线 = feat/issue-354-test-speedup）：
  - speech_client setup：2.88~5.01s → 1.0~1.7s（剩余为每 worker 一次性 ctx 初始化，
    xdist 分散到多 worker 时各付一次；同 worker 内第二个起构造实测 0.0002s）
  - AddressParsing call：2.92~4.98s → 1.65~1.68s
  - config_hot_update call：2.84~5.29s → ~1.5s
  - 该批次总时长：14.67s → 6.76s
- SpeechClient/AIClient 构造：首次 ~0.7s（一次性 ctx 初始化）→ 后续 0.0002s，
  满足验收标准 <0.1s（稳态）

## 遗留问题或下一步

- xdist 按 worker 进程缓存 ctx，worker 数较多时每 worker 仍各付一次性初始化
  （~0.7s 空闲 / ~1.6s 并行争抢），属预期设计（#354 决议：只共享 ctx，不做 client 单例）
- certifi 为 httpx 的硬依赖（传递依赖已装），与仓库现有 httpx 同样未在 base
  dependencies 显式声明，保持一致未新增
- 下一步：回本 issue 挂对比数据，由维护者开启阶段 2（Pool 提速）子 Issue
