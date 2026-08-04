# 2026-08-04 完全废弃 openWakeWord（issue #248）

## 本次会话

issue #234 已将 openWakeWord 引擎路径从代码中删除，但训练工程（openWakeWord/ 目录、git submodule、训练脚本、评估脚本中的 TRAIN_DATA 路径）仍作为死资产留在仓库。本次按 issue #248 彻底清理，保留 KWS（sherpa-onnx）作为当前 azure 之外的另一存活唤醒引擎，评估样本目录迁移到 kws/train_data。

## 修改文件

- `openWakeWord/`：删除 openWakeWord 训练工程全部源码与脚本。
- `.gitmodules`：移除 `openWakeWord/openWakeWord` submodule 条目。
- `.gitignore`：移除 openWakeWord 相关忽略规则；新增 `kws/train_data` 忽略。
- `kws/spike_eval.py`、`kws/threshold_sweep.py`、`tests/speech/test_kws_wakeup.py`：TRAIN_DATA 路径由 `openWakeWord/train_data` 迁移至 `kws/train_data`。
- `kws/demo_realtime.py`：docstring 去掉「对应 openWakeWord/demo_realtime.py」指称。
- `AGENTS.md`：移除 openWakeWord 目录条目；`kws/` 条目补充评估样本 `train_data/` 与模型文件同规则 gitignore、脚本入库。

## 关键决策

- **保留 KWS 引擎**：sherpa-onnx 唤醒路径（`wakeup_engine: "kws"`、KWS 训练与评估脚本）全部保留，作为 azure 之外的唤醒替代方案。
- **删除死资产**：openWakeWord 源码、submodule、引用路径一次性清掉，避免后续维护者误用已废弃的训练工程。
- **评估样本目录迁移**：训练样本不再属于 openWakeWord，统一收到 `kws/train_data`，与 KWS 脚本同目录管理，并在 `.gitignore` 中按模型文件同规则忽略。

## 测试

- 依赖 `openWakeWord/` 模块的调用点已随 issue #234 移除；本次仅迁移 TRAIN_DATA 路径，相关 KWS 评估/阈值脚本在本地路径存在时可直接运行。
- CI 中不再检出 openWakeWord submodule；仓库体积与克隆依赖减少。

## 发布动作

- 本地若仍有 `openWakeWord/` 目录残留，执行 `git submodule deinit -f openWakeWord/openWakeWord && git rm -f openWakeWord/openWakeWord && rm -rf .git/modules/openWakeWord` 清理 submodule 元数据。
- 需要保留的历史训练样本手动移动到 `kws/train_data/`。
