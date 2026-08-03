# 2026-08-02 AI 超时被 SDK 重试放大 + 任务异常路径语音反馈（issue #206）

## 修改文件

### 修改
- `src/embodied_agent/ai/client.py`：`__init__` 与 `apply_config` 两处 `AsyncOpenAI(...)` 构造显式加 `max_retries=0`
- `.env`：`AI_TIMEOUT_S` 30.0 → 120.0（与 docs/启动指南.md 推荐值一致）
- `src/embodied_agent/agent/orchestrator.py`：`_run_task()` 异常分支在 `_recover_to_idle()` 前补语音反馈（"任务执行出错，已复位"），播报失败 try/except 兜底不阻塞复位
- `tests/agent/test_agent_flow.py`：TestOrchestrator 新增 2 个异常路径回归测试

### 新增
- `tests/ai/test_ai_retry.py`：SDK 重试策略回归（构造接线断言 + 真实 500 服务端计数）

## 根因

1. `AsyncOpenAI` 未设 `max_retries`，SDK 默认重试 2 次：30s 超时掐断后同一请求自动重发 2 遍，3×30s+退避 ≈ 91.3s（与现场日志吻合），LM Studio 侧同一视觉请求被完整解算 3 遍，GPU 负载三倍放大形成失败 cascade
2. `.env` `AI_TIMEOUT_S=30.0`，而视觉推理实测耗时 23~26s，处于红线边缘；文档推荐值 120
3. 任务异常路径零语音反馈：VM 拍照失败 / AI 超时的异常经 `_run_task` except → `_recover_to_idle` 直接复位，一声不吭，用户视角是"灵异卡死"

## 功能点

1. SDK 层不再隐式重试：超时/失败一次即抛，重试与否由业务层决定（视觉推理数十秒级，SDK 层重试有害）
2. 超时配置对齐 120s：`.env` 与 config 默认值（120.0）、docs/启动指南.md（120）一致
3. 任务异常先播报"任务执行出错，已复位"再复位，播报自身失败只记日志不阻塞复位

## 测试结果

- 新增：`tests/ai/test_ai_retry.py` 4 个用例（含真实 HTTP 500 服务端断言底层只被调用 1 次，SDK 默认行为下会打 3 次）
- 新增：`test_agent_flow.py` 2 个用例（异常路径有语音反馈且回 IDLE；播报失败不阻塞复位）
- `tests/ai + tests/agent`：300 passed, 4 skipped
- ruff：clean

## 决策记录

- `docs/superpowers/specs/2026-07-20-embodied-agent-design.md` 中 `AI_TIMEOUT_S=30.0` 为历史规格快照（同文档还含已不存在的 `AI_MAX_RETRIES`），按仓库惯例历史文档不改（同 #202 对 full_area 历史文档的处理）
- `deploy/linux/bridge_dist/.env` 无 `AI_TIMEOUT_S`（bridge 环境不含 AI 配置），无需改动
