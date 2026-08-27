# 2026-08-27 gui/ops .env 编辑三胞胎收敛 EnvFileStore（#934）

## 变更内容

- 依据 #934（架构提升计划：agent 模块目录收编与去重），将 `gui/ops/env_file.py`
  （bridge_dist/.env）与 `gui/ops/speech/box_env.py`（speech_dist/.env）两份逐行
  同构的 `_ensure_env_exists` / `read_*_env` / `validate_*_env` / `update_*_env`
  收敛为单一实现 `EnvFileStore`（frozen dataclass 服务对象，字段：
  `env_path`/`editable_keys`/`int_keys`/`template`，方法：`read`/`validate`/`update`）
- 两现场各装配一个模块级实例：`env_file.BRIDGE_ENV`、`box_env.SPEECH_BOX_ENV`；
  各自的 `LOCAL_DIST`/`LOCAL_SPEECH_DIST`/`ENV_PATH`/`EDITABLE_KEYS`/`INT_KEYS`
  常量与模板保留（单一事实来源不动）；`LOCAL_SPEECH_DIST` 仍由 `box_deploy.py` 消费
- 旧函数 `read_bridge_env`/`validate_bridge_env`/`update_bridge_env`/
  `read_speech_box_env`/`validate_speech_box_env`/`update_speech_box_env` 与两处
  `_ensure_env_exists` 复制体全部删除（少兼容，无 deprecated 壳）
- 消费方切换：`api/eai.py` 四调用点、`api/speech.py` 一调用点改调实例方法；
  REST 契约（端点/字段/响应）零变化
- 保留式编辑与原子落盘继续委托 `env_edit.update_env` 单点（issue #373）；
  根 `.env` 唤醒引擎 `gui/ops/speech/env.py` 非同构，明确不动
- 测试同步：`tests/deploy/test_eai_box_env.py`、`tests/gui/test_speech_env.py`、
  `tests/gui/test_speech_box_deploy.py`、`tests/gui/test_inference_location.py`
  改走实例方法（frozen 实例用 `dataclasses.replace` 整体换实例隔离到 tmp_path）；
  新增 `tests/gui/test_env_file_store.py` 单元测试锁 read/validate/update/模板补建
  四路径（11 个用例）
- 文档同步：`gui/AGENTS.md` ops/ 行登记 EnvFileStore 唯一实现说明

## 测试结果

- `uv run ruff format src/ tests/`：425 files unchanged；`uv run ruff check src/ tests/`：通过
- 验收子集 `uv run pytest tests/embodied_agent/gui/ tests/embodied_agent/deploy/ -v`：
  352 passed（另有一次首跑偶发 1 failed：motion control 测试读观测站位空文件
  JSONDecodeError，单跑通过、基线两轮全绿，既有测试污染非本票引入）
- 全量 `uv run pytest tests/ -v`：2043 passed / 21 skipped / 1 failed——唯一失败为
  `e2e/test_task2_linked_flow.py` webgl_gpu e2e 60s 超时，单跑 10.61s 通过、
  与本票符号零引用，判为 xdist 全量负载下既有超时偶发
- 复制面清零：全仓 grep `def read_bridge_env|def read_speech_box_env|
  def validate_bridge_env|def validate_speech_box_env` 零命中

## 遗留 / 下一步

- `tests/gui/test_routes.py:517` 注释仍提及旧名 `update_bridge_env`（文件不在本票
  文件面白名单，功能零影响）；后续可在相关票中顺手更新或开小票清理
- 行为微统一：`_ensure` 补建模板前统一 `mkdir(parents=True)`（原 bridge 侧无
  mkdir、speech 侧有；生产两侧目录恒存在，实测无影响），已记交付报告偏离清单
