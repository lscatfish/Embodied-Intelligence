# 2026-08-09 issue #309 配置事务管家 ConfigCommitter

## 决策背景

母票 #297 要求根治配置保存的「落盘与运行时状态分叉」问题。旧实现把 `config.update()`、`config.save()`、`ctx.apply_config()` 分散在路由里编排，导致：

- 三条写入口（设置页、`/speech/inference-location`、`/debug/arm/limits`）各自写 `.env`、换内存、热应用的顺序不一致；
- `bool("false")` 强转把「关」存成「开」；
- 先落盘再热应用时，中途失败会留下「磁盘新、运行时半旧」，重启后行为悄悄变化；
- 语音切换 PC/盒子时，本地服务没起成功就把配置指向 PC，或盒子没就绪就切过去，配置在「撒谎」。

最终采用候选 4：引入单一 `ConfigCommitter`，作为 `.env` 更新的唯一入口，把验证、diff、热应用、落盘串成不可拆分的事务链。

## 修改文件

- `src/embodied_agent/config_committer.py`（新增）
  - `ConfigCommitter`：配置提交事务唯一拥有者；`FIELD_CLASSES` 显式穷举每个字段分类；
  - `ConfigPatchError` / `ConfigApplyError` / `ConfigPersistError` / `ConfigCommitResult`。
- `src/embodied_agent/config.py`
  - 删除 `AppConfig.update()`；
  - `save()` 改用 `atomic_io.write_text_atomic` 原子落盘。
- `src/embodied_agent/atomic_io.py`
  - 新增 `write_text_atomic`，复用同目录临时文件 + fsync + replace 语义。
- `src/embodied_agent/cli.py`
  - 组合根构造 `ConfigCommitter`，以 AI/语音/视觉/机器人四个 applier 闭包接线。
- `src/embodied_agent/gui/server.py`
  - 新增 `set_config_committer` / `commit_config` facade。
- `src/embodied_agent/gui/api/agent.py`
  - `POST /api/config` 改为提交 patch 并映射 HTTP 状态码（400/502/500）。
- `src/embodied_agent/gui/api/speech.py`
  - `POST /speech/inference-location` 先保证目标服务可用，再调用 `commit_config`：
    - 切 PC：先起本地服务，起不来配置不动；
    - 切盒子：先探测 `/health`，未就绪拒绝；提交后再停本地服务，停失败无害。
- `src/embodied_agent/debug/arm_routes.py`
  - `POST /api/debug/arm/limits` 改为走 `commit_config`。
- `src/embodied_agent/agent/context.py`、`src/embodied_agent/agent/orchestrator.py`、`src/embodied_agent/gui/server.py`
  - 删除旧的 `apply_config` 热更新编排（restart 判定移入 `FIELD_CLASSES`）。
- `tests/agent/test_config_committer.py`（新增）
  - 13 个 interface 测试覆盖验证、diff、提交顺序、分类、原子写、错误语义。
- `tests/agent/test_config_hot_update.py` 等
  - 删除被 `ConfigCommitter` 取代的旧层测试（`test_update`、`test_settle_fields_hot_updatable`、orchestrator restart 用例等），改为 HTTP 映射测试。
- 文档
  - `AGENTS.md`：模块速查表登记 `config_committer.py`；
  - `docs/design/01-config.md`：更新为 ConfigCommitter 事务流程、字段分类表、三条写入口、语音切换新顺序；
  - 本文件：`docs/devlog/2026-08/2026-08-09-issue309-config-committer.md`。

## 设计要点

1. **事务顺序：验证 → diff → 热应用 → 全成才落盘 + 换内存**
   - 先落盘会在热应用失败时留下「磁盘新、运行时半旧」；先应用则任何失败都让磁盘与运行时保持旧值，仅落盘失败时显式报 `ConfigPersistError`（已生效未落盘）。
2. **字段分类表 `FIELD_CLASSES` 显式穷举**
   - 推 AI：`ai_base_url`、`ai_model`、`ai_api_key`、`ai_max_tokens`、`ai_temperature`、`ai_timeout_s`；
   - 推语音：`speech_url`；
   - 推视觉：`vision_host`、`vision_port`、`vision_timeout`、`image_dir`；
   - 推机器人：`robot_host`、`robot_port`；
   - 读 live：`camera_to_suction_dx/dy`、`work_z`、`capture_positions`、`hover_clearance`、`release_settle_s`、`grip_settle_s`、`z_lower_m`、`speed_gear_*`、`anchor_min_drop_m`、`sweep_min_confirmed_ratio`、`speech_inference_location`、`speech_box_ip`；
   - 需重启：`web_host`、`web_port`、`web_open`、`log_level`、`log_dir`、`log_ingest_host`、`log_ingest_port`、`vision_backend`、`vision_capture_cmd`、`vm_protocol`、`speech_assets_dir`、`waypoint_file`、`task_timeout_s`。
3. **强制全覆盖**
   - `test_every_field_classified` 断言 `set(AppConfig.model_fields) == set(FIELD_CLASSES)`，新增字段不登记就红。
4. **并发序列化**
   - `ConfigCommitter` 内一把 `asyncio.Lock`，并发提交串行执行。
5. **三条写入口只组装 patch 与 HTTP 映射**
   - 400 = `ConfigPatchError`（未知字段 / 非法值）；
   - 502 = `ConfigApplyError`（热应用失败，磁盘与运行时保持旧值）；
   - 500 = `ConfigPersistError`（已生效未落盘）。

## 修掉的问题清单

- [x] `bool("false")` 强转把开关存成 `True`：改用 pydantic `model_validate` 整候选验证。
- [x] `str()` 比较的脏 diff：改用实际类型比较，字符串 `"8888"` 与整数 `8888` 值相等时不再触发无意义应用。
- [x] 热应用无条件全量推送四类外设：改为只推送变更字段所属分类，noop patch 直接跳过。
- [x] 语音切换 PC/盒子配置撒谎：切 PC 先起本地服务，切盒子先探测 `/health`，未就绪拒绝提交。
- [x] 设置页、语音切换、debug 软限幅三条入口各自编排：统一收编到 `ConfigCommitter`。
- [x] `.env` 非原子写：复用 `atomic_io.write_text_atomic`。
- [x] `AgentOrchestrator.apply_config` / `GuiServer.apply_config`  restart 判定散落：移入 `FIELD_CLASSES` 单一来源。

## 测试与验证结果

```bash
uv run pytest tests/  # 1290 passed / 2 skipped
uv run ruff check src/ tests/  # 全绿
uv run ruff format src/ tests/  # 已格式化
```

新增 `tests/agent/test_config_committer.py` 覆盖：

- 未知字段 / 非法值整批拒绝；
- `"false"` 字符串正确解析为 `False`；
- 字符串数字经 pydantic 正确转 int/float；
- noop patch 跳过应用与落盘；
- 外设字段先热应用再落盘；
- 热应用失败不落盘、不换内存；
- 落盘失败显式报错；
- 原子写保留注释与未知行；
- `read live` 字段不触发 applier；
- `restart` 字段返回 `restart_required` 但不伪装成热生效；
- `AppConfig` 全字段被 `FIELD_CLASSES` 覆盖。

## 范围边界

- 不改动字段业务语义与默认值；
- 不入 `runtime_config/`（现场配置包保持独立）；
- 语音双模式（PC 端推理 / 盒子端推理）本身不动，只把切换流程纳入事务；
- `SpeechConfig`（`AUBO_SPEECH_*` 前缀）仍独立管理，不由 `ConfigCommitter` 处理；
- `log_level` / `task_timeout_s` 当前在 `src` 无消费方，诚实归入需重启，将来接线后按实际消费方式重新归类。

## 遗留问题或下一步计划

- 现场首次切换盒子端推理时，需确认盒子 `/health` 就绪后再提交，否则前端会收到 `BOX_NOT_READY`；
- `log_level` / `task_timeout_s` 若未来接入运行时，应移出 `restart` 并按实际读取方式（live 或 applier）重新归类；
- 观察后续是否出现新的配置写入口，避免绕过 `ConfigCommitter` 直接改 `.env` 或 `AppConfig`。
