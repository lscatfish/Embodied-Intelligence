# 2026-08-04 评审修复：盒子端推理 + KWS 唤醒引擎（PR #233 / #235，issue #231 / #234）

## 本次会话

对 `0cfcf88..HEAD`（已合入 main 的 PR #233、PR #235）做 Standards/Spec 两轴评审，
按「错误该抛就抛、配置同源、单一事实来源、死文件清理」原则修复，并同步文档。

## 修改文件

- `src/embodied_agent/gui/ops/model_sync.py`：`sync_models` 上传失败/清单回写失败抛 `ModelSyncError`；失败文件不写远端 manifest。
- `src/embodied_agent/gui/api/speech.py`：`POST /api/speech/env` 同时写 `deploy/linux/speech_dist/.env`；响应增加 `box_env_synced` 与提示 `msg`。
- `src/embodied_agent/speech/config.py`、`deploy/linux/speech_dist/config.py`：新增 `AUBO_SPEECH_KWS_PRECISION`（`fp32`/`int8`，默认 `fp32`）。
- `src/embodied_agent/speech/engines/kws_wakeup.py`、`deploy/linux/speech_dist/engines/kws_wakeup.py`：KWS 模型目录名/文件名/就绪口径单一来源（`KWS_MODEL_DIR_NAME`、`kws_model_files`、`kws_required_files`、`kws_model_ready`）。
- `src/embodied_agent/gui/api/eai.py`：`package` 改为 `Literal["bridge", "speech"]`；`POST /api/eai_box/deploy` 改为后台任务，`GET /api/eai_box/deploy-status` 返回实时 steps。
- `src/embodied_agent/gui/ops/speech_box_deploy.py`：部署器新增公开 `steps` 属性。
- `src/embodied_agent/gui/ops/eai_deploy.py`：部署器新增公开 `steps` 属性。
- `deploy/linux/speech_dist/config.py`：删除未使用的 `pc_port` 字段。
- `deploy/linux/speech_dist/requirements.txt`：移除 `scikit-learn`/`scipy`（OWW 时代残留）。
- `deploy/linux/speech_dist/ai-box-speech.service`：删除死文件；unit 模板唯一来源改为部署器内置 `UNIT_TEMPLATE`。
- `deploy/linux/remote_deploy.py`：`UNIT_TEMPLATE` / `build_model_sources` / `_sha256` 不再内置副本，统一引用 `gui/ops` 与 `eai_deploy/speech_box_deploy`。
- `deploy/linux/README.md`、`deploy/linux/speech_dist/README.md`、`docs/design/box-inference-plan.md`、
  `src/embodied_agent/gui/AGENTS.md`、`src/embodied_agent/speech/AGENTS.md`：事实订正。

## 评审发现与修复对照

1. **model_sync 上传失败静默吞掉**（违反「错误该抛就抛」+ US8/9）  
   修复：`sync_models` 对上传失败、manifest 回写失败统一抛 `ModelSyncError`；失败文件不写入远端 manifest，避免下次被误标为已同步而永久跳过。

2. **前端切唤醒引擎不同步盒子配置**（US10）  
   修复：`POST /api/speech/env` 在写 PC 根 `.env` 的同时，把 `AUBO_SPEECH_WAKEUP_ENGINE` 写进 `deploy/linux/speech_dist/.env`；响应返回 `box_env_synced=true` 与生效提示。

3. **KWS int8/fp32 可选**（issue #234 决策）  
   修复：新增 `AUBO_SPEECH_KWS_PRECISION`（`fp32`|`int8`，默认 `fp32`），PC 端与盒子端 `config.py` 同步；`speech_box_env.py` 白名单已含该键。

4. **KWS 文件名 8+ 处重复字面量**  
   修复：KWS 模型目录名、encoder/decoder/joiner 文件名、就绪检查口径统一以 `engines/kws_wakeup.py` 的常量与函数为唯一来源；`speech_dist` 为铺平拷贝，随同步纪律更新。

5. **多处重复代码/配置未收敛**  
   修复：`_preload_onnxruntime` 保留在各自引擎本地（平台相关，随引擎同步）；`build_model_sources` 唯一来源改为 `gui/ops/model_sync.py`；`UNIT_TEMPLATE` 唯一来源改为 `gui/ops/eai_deploy.py` / `speech_box_deploy.py`；`LOCAL_SPEECH_DIST` 路径计算收敛到 `speech_box_env.py`；统一处理 CRLF，避免 Windows 编辑的 `.env` 部署到 Linux 后换行污染。

6. **`eai.py` package 无强类型校验**  
   修复：`EaiBoxRequest.package` 改为 `Literal["bridge", "speech"]`，非法值返回 HTTP 422。

7. **`speech_dist` 死字段/死文件/残留依赖**  
   修复：删除未使用的 `pc_port`；`requirements.txt` 移除 `scikit-learn`/`scipy`；删除 `ai-box-speech.service` 死文件，systemd 单元模板唯一来源为部署器内置 `UNIT_TEMPLATE`。

8. **US7 逐步进度需求**  
   修复：`POST /api/eai_box/deploy` 改为后台任务，立即返回 `{"ok": true, "started": true}`；同一时刻只允许一个任务，冲突返回 409；新增 `GET /api/eai_box/deploy-status`，`steps` 随部署推进实时追加，前端 `EaiBoxPanel` 轮询 1.5s 渲染逐步进度。

## 功能点

- 唤醒引擎配置 PC/盒子端同源，切换后无需手工改盒子 `.env`。
- KWS 支持 fp32/int8 精度可选，模型文件名与就绪口径唯一来源。
- 部署后台化 + 实时进度轮询，避免前端长时间等待黑盒。
- 模型同步错误可观测、可重试；失败文件不会永久跳过。
- `speech_dist` 包内死文件与残留依赖清理。

## 测试结果

- 相关子集测试全绿、ruff 通过。
- 全量测试与前端 `npm run build` 由主会话验证。

## 遗留问题

- 真机盒子端 KWS aarch64 CPU 性能与端到端推理延迟待现场实测。
- `AUBO_SPEECH_WAKEUP_ENGINE` 默认保持 `azure`，真麦验收达标后再切 `kws` 为默认（issue #234 既定计划）。
