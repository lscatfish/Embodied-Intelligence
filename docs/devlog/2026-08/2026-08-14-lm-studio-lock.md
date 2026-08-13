# 2026-08-14 LM Studio 在线用例并发序列化（issue #365 / 阶段 6）

## 背景

LM Studio 在线时，7 个真实 LLM 用例（`tests/ai/test_ai_live.py` ×4 + `tests/replay/test_e2e_replay*` ×3）被 xdist 并行打到本地 2B 模型，返回 `400 terminated` 偶红。按工单判据**先实测后决定**是否落地文件锁。

## 实测对照（`uv run pytest tests/ai/test_ai_live.py tests/replay -q --durations=15`，默认 `-n auto`）

| 口径 | 轮次 | 总耗时 | 结果 |
|------|------|--------|------|
| 并发（现状） | 1 | 52.29s | 4 failed（3×400/500 + 1 replay 级联） |
| 并发（现状） | 2 | 52.15s | 3 failed（2×400 + 1 replay 级联） |
| 串行（filelock） | 1 | 73.04s | 45 passed，0 failed |
| 串行（filelock） | 2 | 73.82s | 45 passed，0 failed |
| 并发失败重跑成本 | — | 35.52s | 重跑基线第 1 轮 4 个失败用例 |

判据核验：① 400 失败归零 ✓；② 串行总耗时 73s ≤ 并发口径 52.2s + 重跑 ≥35.5s ≈ 87.7s ✓。两条均满足 → 落地。

附带观察：串行下 LM Studio 无竞争时单用例推理大幅变快（如 `test_full_replay_scene_recognition` 11.11s → 0.68s、`test_parse_assembly_error_path` 14.30s → 7.63s），模型内部并无有效排队，并发纯属互踩。

## 修改文件

- `tests/conftest.py`：`lm_studio_online` fixture 在线时持有跨进程文件锁直至用例结束；新增 `_lm_studio_lock()` 工厂（lock_path 参数供单测替换）。锁文件 `.pytest_cache/lm_studio_online.lock`（已 gitignore）；filelock 走 OS 级锁（Windows LockFileEx / POSIX fcntl），锁随进程句柄释放，worker 崩溃无 stale 残留。离线 skip 路径在锁之前返回，CI 零成本
- `tests/infra/test_lm_studio_lock.py`（新增）：互斥、持锁进程崩溃后锁自愈、离线路径不触锁
- `pyproject.toml` / `uv.lock`：dev 依赖新增 `filelock>=3.12`（3.32.3）
- `tests/AGENTS.md`：约定小节补锁机制说明

## 调试记录

- 单测初版 stale 用例失败：子进程一行式 `FileLock(...).acquire()` 是临时对象，语句结束即 GC 释放锁，等于没持锁；绑定变量后正常。filelock 3.32 在 Windows 走 `LockFileEx` 1 字节区间锁，跨进程互斥经原始 API 与 filelock 双层验证

## 测试结果

- `tests/infra/test_lm_studio_lock.py`：3 passed（2.25s）
- 在线全量（ai_live + replay）串行 2 轮：45 passed / 0 failed
- `ruff check` / `ruff format`：通过
- 全量回归 `uv run pytest tests/ -q`：1436 passed, 2 skipped, 0 failed（79.97s）

## 调试记录（补充）

- 全量回归首轮发现单测收集错误：`import tests.conftest` 在全量套件中被 sys.modules 里其他已加载的 `tests` 顶层模块遮蔽（单跑不现）；改为 `importlib.util.spec_from_file_location` 按路径加载 conftest，不受 sys.path 影响

## 遗留问题

- 无；离线行为不变（skip 先于锁）
