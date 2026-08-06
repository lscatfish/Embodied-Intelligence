# 2026-08-06 测试套件架构清理与 ai_live 修正

## 本次修改了哪些文件

- 删除：`src/embodied_agent/calibration/storage.py`（`migrate_calibration_storage` 兼容 shim，零调用者）、`tests/vision/test_integration_real.py`（数据目录不存在永远 skip + 恒等点对恒真断言）。
- 死代码清理：`src/embodied_agent/calibration/compensation.py` 删 `compose_place_corrections`（接口形状与生产路径不符的零调用纯函数）、`src/embodied_agent/vision/opencv/backend.py` 删 `detect_pixels` / `average_detections`、`src/embodied_agent/vision/opencv/detector.py` 删 `load_thresholds`（消费方 `debug/vision_routes.py` 已随 issue #240 删除）。
- 测试修改：`tests/vision/test_calibration_storage.py`（删 2 条迁移测试，保留会话标记测试）、`tests/vision/test_compensation.py`（删 `TestComposePlaceCorrections`）、`tests/vision/test_multipoint.py`（删多点平均类）、`tests/vision/test_opencv_colors.py`（删阈值文件类）、`tests/vision/test_backend_color_profile.py`（删 `detect_pixels` 测试）、`tests/vision/test_opencv_tracer.py`（删 2 个重复端到端/中心检测）、`tests/agent/test_agent_flow.py`（删同色确认精简版）、`tests/robot/test_robot_service.py` / `tests/core/test_core_modules.py`（env 隔离清单删 9 个已删配置键）、`tests/robot/test_robot_service.py`（删 `client.stop` 死引用、`press_z` 过时注释）、`tests/eai/test_eai_deploy.py`（删 `_FakeClient` 死占位与陈旧注释）。
- 新增：`tests/speech/conftest.py`（共享 fixture：`dummy_speech_config` + `engine_env`，收编 4 个文件的 SpeechConfig 构造与 4 引擎 patch 样板）、`kws/README.md`（模型获取说明）、`tests/data/kws_samples/`（5 个 wav 唤醒词样本，git-lfs 追踪）、`.gitattributes`（wav lfs 规则）。
- 行为修正：`tests/ai/test_ai_live.py`（图片 skipif 拆分到函数级、`_SAMPLE_IMAGE` 改用 pack2_task1 任务一照片、intent 测试输入改真实触发文本）、`src/embodied_agent/ai/prompts.py`（`INTENT_SYSTEM` 任务一加口语正例）。
- 配置：`pyproject.toml`（pytest 并发 6 → 8）。

## 新增/变更的功能点

1. 兼容面清理：`migrate_calibration_storage` 生产路径已直连 `prepare_runtime_config`，shim 零调用者与"无回退"政策矛盾，删 shim 与背书测试。
2. 死 API 清理：`detect_pixels` / `load_thresholds` / `backend.average_detections` 唯一消费方已随 issue #240 删除，src 死 API 与孤儿测试同删（`vision/models.py` 的模块级 `average_detections` 保留，生产在用）。
3. `compose_place_corrections`：核对发现其接口（预映射 RigidCorrection）与生产路径（世界系偏差逐层帧映射）语义不符，无法接线复用，删除函数与测试，合成语义收敛到 `robot/service.py` 唯一实现。
4. speech 测试样板收编：新建 `tests/speech/conftest.py` 提供 `dummy_speech_config`（dummy 模型文件 + SpeechConfig）与 `engine_env`（4 引擎 patch + 事件总线），4 个测试文件删除重复构造块。
5. opencv 端到端去重：smoke（9 点标定流程）与 review_fixes（位移补偿对比）保留独特点，tracer 删重复的世界坐标/中心检测断言。
6. KWS 测试依赖物化：唤醒词样本（2 正 + 1 静音 + 2 负）入库并 git-lfs 追踪（`kws/train_data` 原目录被 gitignore 导致 CI 永远跳过，KWS 引擎行为零守卫）；模型仍不入库，`kws/README.md` 给出 ModelScope 获取命令。
7. ai_live 修正（本项修复了一个被掩盖的问题）：`test_ai_live.py` 原样例图 `data/images/20260723172556.jpeg` 不在仓库，模块级 skipif 导致整个模块（含纯文本 intent 用例）永远跳过；拆分 skipif 到图片用例、改用 pack2_task1 任务一照片（LFS 入库长期不变）后 intent 用例首次真实运行，暴露模型对歧义口语"帮我看看周围有什么东西"判 unknown。经与用户确认：该句意图本身有歧义（人也会判 unknown），且产品路径 `judge_intent` 有 fuzzy 兜底（"看看"→ task1）不会误判——故测试输入改为回放管线真实注入文本"开始任务一"，`test_intent_task2` 参数化"启动装配任务"+"开始任务二"；同时 `INTENT_SYSTEM` 任务一加入口语正例"帮我看看周围有什么东西""看看周围有什么东西"拓展小模型业务边界。
8. pytest 并发 6 → 8（全量耗时 174s → 121s）。

## 测试结果

- 全量 `uv run pytest tests/`（-n 8）：1081 passed、2 skipped（真实模型/模型文件缺失的环境性跳过）。
- `uv run ruff check src/ tests/`：通过。

## 遗留问题或下一步计划

- `tests/ai/test_ai_live.py` 的 `test_analyze_scene_multimodal` / `test_parse_assembly_error_path` 为真实 LLM 冒烟，偶发 flaky（服务波动），属环境性，未处理。
- kws 模型（sherpa-onnx，约数十 MB）按约定不入库，全新 clone 上 `tests/speech/test_kws_wakeup.py` 自动跳过直至按 `kws/README.md` 下载模型。
