# 2026-08-23 vision 后端接口化（issue #804）

## 背景

vision 后端 `OpenCVDetectBackend` 的本地像素同步检测方法名为 `_detect_sync`（私有），
被测试直接调用与 override。为向插拔式接口（tests/AGENTS.md「断言只走公开接口」）
收敛，issue #804 将 `_detect_sync` 改名为公开的 `detect_sync`，并解锁锁私有的测试写法。

## 修改文件

### 生产（仅 2 行改名，零语义变化）

| 文件 | 位置 | 改动 |
|------|------|------|
| `src/embodied_agent/vision/opencv/backend.py` | :242 | `asyncio.to_thread(self._detect_sync, ...)` → `self.detect_sync` |
| `src/embodied_agent/vision/opencv/backend.py` | :338 | 方法定义 `def _detect_sync(...)` → `def detect_sync(...)`（签名 `(self, path, color, waypoint=None)` 不变） |

### 测试（10 处 + 2 个连带 override）

| 文件 | 改动 |
|------|------|
| `tests/embodied_agent/vision/test_backend_color_profile.py` | 3 处 `backend._detection = type(backend._detection)(color_profiles=store)` 删除，对应 3 处 `build_backend(tmp_path, image_dir=...)` 追加 `color_profiles=store`（经 testkit 注入缝，逐位等价：`DetectionService(detector=None, color_profiles=store)`）；6 处 `backend._detect_sync(...)` → `backend.detect_sync(...)`。三用例断言（数量/数值）一律不动 |
| `tests/embodied_agent/vision/vm/test_vm_reconnect.py` | :48 `await vm._close()` → `await vm.disconnect()`（公开等价：`_close` + 清冷却 + state=disconnected；:49 与 :57-59 断言不动，允许重连断言语义更贴） |
| `tests/embodied_agent/vision/test_detect_colors.py` | :44 `_StubDetectBackend._detect_sync` override → `detect_sync`（连带，否则 override 失配变红） |
| `tests/embodied_agent/vision/test_review_fixes.py` | :167 `_StubDetectBackend._detect_sync` override → `detect_sync`（连带） |

### 明确不做

- `build_backend` 补 `detection=` 透传（本票未涉及）
- `vm/client.py` 的 `_close` 公开化（`disconnect()` 已公开，本票只改测试调用）
- `DetectBackend` Protocol 扩展
- #774 历史 devlog 回改

## 测试结果

- `uv run ruff format src/ tests/`：通过（白名单外零漂移）
- `uv run ruff check src/ tests/`：通过
- `uv run pytest tests/ -v`：全绿
  - 重点：`test_backend_color_profile` / `test_detect_colors` / `test_review_fixes` / `vm/test_vm_reconnect` 全绿（后三者是改名连带验证）

## 遗留问题或下一步计划

无。本票为纯改名 + 测试解锁，生产两文件 `._` 计数为 0。
