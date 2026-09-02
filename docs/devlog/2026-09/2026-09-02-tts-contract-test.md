# issue #1140：/v1/tts 测试断言两可且恒走异常兜底路径

## 背景

issue #1140（标注"扫描存疑"，已独立核实为真问题）：`tests/embodied_agent/speech/test_pc_service_http.py`
的 `test_tts_endpoint_returns_response` 断言写成 `assert resp.status_code in (200, 503)`，两可且
恒走 `do_agent_tts` 异常兜底路径，/v1/tts 路由层成功契约全仓零锁定。

## 核实结论（证据）

1. **503 分支不可达**：`client` fixture 经 `create_app(...)` + `with TestClient(app)` 进入 lifespan，
   `_pipeline` 恒非 None，`pc_service.py` 的 503 分支（`if _pipeline is None`）在此 fixture 下永不触发，
   断言退化为「== 200」。
2. **恒走异常兜底**：`engine_env`（speech/conftest.py）`mocks["tts"] = MagicMock()` 从未配置
   `synthesize` 返回值。生产 `do_agent_tts` 执行 `pcm, sr = self.tts.synthesize(...)`，MagicMock 返回值
   解包抛 `ValueError: not enough values to unpack (expected 2, got 0)`（已实测复现），进入 `except`
   兜底 → 返回 `TtsResponse(ok=False, error_code="TTS_ENGINE_UNAVAILABLE")` → HTTP 200。
3. **实测响应体**：未配置 synthesize 时 `200 {'ok': False, 'error_code': 'TTS_ENGINE_UNAVAILABLE', ...}`；
   配置 `synthesize.return_value = (np.zeros(1600, dtype=np.int16), 16000)` 后
   `200 {'ok': True, 'error_code': 'OK', ..., 'duration_ms': 100.0, 'played': False, ...}`。
   成功契约（HTTP 200 + ok=True + result_digest 含 duration_ms/played/tts_source）确实零锁定。

## 修复内容（仅测试，生产代码零改动）

`tests/embodied_agent/speech/test_pc_service_http.py`：

- `client` fixture 新增 `mocks["tts"].synthesize.return_value = (np.zeros(1600, dtype=np.int16), 16000)`
  （与已有 wake/asr mock 配置同风格；不影响同 fixture 的 /health、__file__: 预合成、WS /v1/audio 用例）。
- `test_tts_endpoint_returns_response` 重写为 `test_tts_endpoint_success_contract`：断言
  `status_code == 200`、`ok is True`、`error_code == "OK"`，`result_digest` 含
  `tool_name/tts_source/spoken_text/duration_ms(≈100.0)/played(False)`——1600 样本 @16kHz = 100ms
  顺带锁定 duration 计算公式。
- 新增 `test_tts_returns_503_when_pipeline_not_ready`：不进入 TestClient 上下文（避免 lifespan 构造
  pipeline，不碰私有状态），锁定 503 + `SPEECH_SERVICE_UNAVAILABLE` 契约，与 /v1/asr 的 503 分支同构。

## 测试结果（CI 等效门禁，CI 临时关闭本地兜底）

- `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：377 files already formatted。
- `uv run ruff check ...`：All checks passed。
- `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：**1781 passed, 17 skipped**（118s）。
- `uv run pytest tests/embodied_agent/speech/`：113 passed, 12 skipped。

## 遗留

无。PR 合入后关闭 issue #1140。
