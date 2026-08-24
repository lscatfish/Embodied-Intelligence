# 2026-08-24 gui/ops/ speech_* 五件收编 ops/speech/ 子包（#839）

## 背景

`gui/ops/` 顶层散落五件语音运维模块（`speech_service` / `speech_location` /
`speech_env` / `speech_box_env` / `speech_box_deploy`），与 ops/ 下其他通用主机侧
操作（eai_deploy / env_file / host_info / model_sync）混排。issue #839 定案：收编为
`gui/ops/speech/` 子包，五件去 `speech_` 前缀迁入，`__init__.py` 零转发（消费方直连）。

## 修改文件

生产（`git mv` 保历史 + 陷阱修正）：
- `src/embodied_agent/gui/ops/speech/__init__.py`（新增）— 仅 docstring，零转发
- `ops/speech_service.py` → `ops/speech/service.py`
- `ops/speech_location.py` → `ops/speech/location.py`
- `ops/speech_env.py` → `ops/speech/env.py`
- `ops/speech_box_env.py` → `ops/speech/box_env.py`
- `ops/speech_box_deploy.py` → `ops/speech/box_deploy.py`

消费方 import 与模块名前缀引用（语义零变化）：
- `src/embodied_agent/gui/server.py` — `ops.speech_service` → `ops.speech.service`
- `src/embodied_agent/gui/api/eai.py` — `speech_box_env`→`speech.box_env`、
  `speech_box_deploy`→`speech.box_deploy`、`speech_location`→`speech.location`
- `src/embodied_agent/gui/api/speech.py` — `speech_box_env, speech_env`→`speech.box_env, env`、
  `speech_location`→`speech.location`

测试（只改 import/patch 路径，断言一字不动）：
- `tests/embodied_agent/speech/test_speech_service_manager.py` — import + 15 处 patch 字符串
- `tests/embodied_agent/gui/test_speech_env.py` — import（模块别名保留，正文不动）
- `tests/embodied_agent/gui/test_speech_box_deploy.py` — import ×2（模块别名保留）
- `tests/embodied_agent/gui/test_speech_location_switch.py` — import ×2
- `tests/embodied_agent/gui/test_inference_location.py` — 1 处 patch 字符串
- `tests/embodied_agent/deploy/test_speech_box_deploy.py` — import

文档（同 commit）：
- `src/embodied_agent/gui/AGENTS.md` — ops/ 行补 `speech/` 子包条目；L63/L65 路径引用逐处改
- `docs/devlog/2026-08/2026-08-24-gui-ops-speech-subpackage.md`（本文件）

## 三个必须精确处理的陷阱（均已处理并验证）

1. **`parents[4]` → `parents[5]`**（目录加深一层）：`service.py` REPO_ROOT、
   `env.py` REPO_ROOT、`box_env.py` LOCAL_SPEECH_DIST 三处同步改。
   验证命令输出（worktree 根）：
   - `env.ENV_PATH` → `<worktree>/.env`
   - `box_env.LOCAL_SPEECH_DIST` → `<worktree>/deploy/linux/speech_dist`
   - `service.REPO_ROOT` → `<worktree>`
2. **测试 patch 字符串**：`ops.speech_service.*` → `ops.speech.service.*`（15 处）、
   `ops.speech_box_env.ENV_PATH` → `ops.speech.box_env.ENV_PATH`（1 处）。
3. **子包内交叉 import**：`location.py` 的 `speech_box_deploy`→`speech.box_deploy`、
   TYPE_CHECKING `speech_service`→`speech.service`（`eai_deploy` 留在 ops/ 顶层不动）；
   `box_deploy.py` 的 `speech_box_env`→`speech.box_env`。

## 测试结果

- 陷阱 1 路径验证：三个路径分别指向 worktree 根 `.env`、`deploy/linux/speech_dist`、worktree 根（通过）
- `uv run ruff format src/ tests/` 与 `uv run ruff check src/ tests/`：干净
- `uv run pytest tests/ -v` 全量：全绿（以交付前最后一次运行为准，见交付报告）
- 验收 grep 零残留：`ops\.speech_` 与 `ops import speech_` 在 src/ tests/ 均无命中
- `git log --follow` 确认 git mv 保历史

## 遗留问题

（后续打回补修：issue #839 消费方清单漏了 deploy 目录，三处旧路径残留已授权扩展白名单修复，
详见下节「打回补修」。）

- 各模块头注释若出现 `gui/ops/` 旧路径描述，随模块自然演进同步修正。

## 打回补修（三处旧路径残留已关闭）

交付评审指出交付报告登记的偏离清单实为破坏点，授权扩展文件面白名单修复，新增 commit（不 amend）：

1. `deploy/linux/remote_deploy.py` — `ops.speech_box_deploy` → `ops.speech.box_deploy`（运行时 ImportError 级破坏，已修）。
2. `deploy/linux/speech_dist/README.md` — 单元模板来源路径改 `ops/speech/box_deploy.py`。
3. `src/embodied_agent/speech/health_probe.py` docstring — `ops/speech_service.py` / `ops/speech_box_deploy.py`
   改 `ops/speech/service.py` / `ops/speech/box_deploy.py`。`deploy/linux/speech_dist/` 下无同名
   `health_probe.py`（health_probe 不在部署包铺平清单内，speech/AGENTS.md 镜像纪律无对应拷贝），
   无镜像需同步，仅改 docstring 不动逻辑。

验证（触达范围，未重跑全量 pytest）：ruff check 三文件干净；`ast.parse` + 实际 import
`speech.box_deploy.UNIT_TEMPLATE` 冒烟通过；全仓 `.py` 旧 import 形式 `ops.speech_*` 零残留。
