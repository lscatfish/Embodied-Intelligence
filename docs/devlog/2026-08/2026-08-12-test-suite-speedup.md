# 2026-08-12 测试套件提速（issue #350 / #348）

## 背景

全量 `uv run pytest tests/`（1416 测试）本地耗时数分钟。经 grill-with-docs 拷问定案
（ADR 0016：测试套件不分层，慢测试必须修快），按 #350 spec 实施。

## 修改文件

- `tests/net/test_tcp_line_client.py`：`test_deadline_covers_write_and_read` 断言 deadline 后
  cancel 挂起的 handler 任务再 `wait_closed()`——Python 3.12+ 的 `wait_closed()` 会等活跃
  handler（挂着 `sleep(30)` 模拟对端不响应）结束，白等 30s；测试语义不变
- `tests/conftest.py`：新增共享 `_lm_studio_up()`（`lru_cache` 每 worker 探一次、超时 3s→0.3s）
  与 `lm_studio_online` fixture——外部服务探测从模块 import 期挪到执行期（ADR 0016）
- `tests/ai/test_ai_live.py`、`tests/replay/test_e2e_replay{,_task1,_search}.py`：删除各自
  模块级 `_lm_studio_up` 副本与 import 期 skipif 探测，改 `pytest.mark.usefixtures("lm_studio_online")`；
  顺带消除三处重复实现（合并到 conftest 一处）
- `pyproject.toml`：`addopts` `-n 8` → `-n auto`（CI windows runner 4 vCPU 不再超订，本机吃满核数）
- `tests/gui/test_speech_box_deploy.py`：`test_model_upload_failure_marks_deploy_failed`
  补打桩 `_verify_health`（同文件 `test_deploy_runs_full_flow` 既有先例）——真实轮询向不可达
  IP 发 12 次 httpx，本机 TUN 代理拦截导致每次 ~4.5s，单测实测 105s
- `docs/adr/0016-test-suite-no-tiering.md`：新增 ADR（拷问阶段产出）

## 功能点

- 无业务功能变更（纯测试与 pytest 配置，`src/` 零改动）

## 测试结果（实测对比，本机 LM Studio 在线）

| 指标 | 修复前 | 修复后 |
| ------ | ------ | ------ |
| collect | 15.2s | 2.48s |
| `tests/net/` 目录 | 41.5s | 4.56s |
| `test_model_upload_failure_marks_deploy_failed` 单测 | 104.9s | ~0.1s（文件 12 测共 3.42s） |
| 全量 | 未直接实测（估算 3min+，基线三目录 57.5s vs 现 20s） | **96.4s，1414 passed / 2 skipped** |

- ai/replay/net 三目录对照实验：building 基线（-n 8）同样 4 failed——LM Studio 在线时
  live/replay 测试并发打满 2B 模型返回 400，属**基线既存环境脆性**，非本次引入；
  修复后两次全量均 1414 passed（pass/skip 集合与基线一致）
- `uv run ruff check tests/` 通过，格式检查通过

## 遗留问题 / 下一步

- LM Studio 在线时 live/replay 测试存在并发脆性（400 'fetch failed'，每次失败的用例不固定），
  CI 离线环境不受影响；如本机频繁全量可考虑后续单独评估（不动断言敏感度）
- `test_pool_regression.py::test_pool_summary_table`（33s）与 replay 两测（~30s）为真实
  AI/OpenCV 计算成本，按裁决保持真实，不再压缩
- 离线（CI）环境全量预计显著低于 96s（live/replay 快速 skip）
