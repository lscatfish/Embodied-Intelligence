# 2026-09-02 issue #1028：detect_colors 逐色重复 imread+预处理 → 接线 detect_all 多色共享

## 背景与判定

issue #1028 由 S04-vision 全仓静态扫描提出：`OpenCVDetectBackend.detect_colors` 对同一张照片逐色 `cv2.imread` + 全套预处理（同一结果重复计算），未复用 #357 `ColorDetector.detect_all` 单次预处理能力。本票独立复核确认：

- 代码事实成立：`detect_colors`（backend.py）字典推导式逐色 `_detect_from_image` → `detect_sync` → 每色 `imread` + `DetectionService.detect` → `ColorDetector._preprocess`（洗白判定 + GaussianBlur + BGR2HSV）。6 色即 6 次解码 + 6 次预处理。
- 时间线：`detect_colors`（#208，dedaee24，2026-08-02）早于 `detect_all`（#357，b3cddcd1，2026-08-14）12 天，非有意绕开；`detect_all` 在 src/ 生产代码零消费方（仅 simulator 契约测试 / tests / tools/optix_probe）。
- 生产消费点仅三处：建档 `detect_trays_multi`、板跟随全板观测 `observe_board`（触发式）、落槽测量 `detect_colors([单色])`（单色无重复）。抓放节拍主链（find_block 等）是单色路径，不受影响。
- 同帧 6 色每次调用白耗约 0.6~1.2s（imread ≈30-60ms + 预处理 ≈70-150ms/色），一局累计秒级，不造成错误行为。

## 变更点

1. **`DetectionService.detect_multi`（新公开方法）**：一次预处理多色共享，返回 `{颜色: (检出列表, 档案状态)}`。内部逐色 `to_en` + `profile_for` 编译后一次 `ColorDetector.detect_all`；档案路径空检出补 `_warn_if_profile_suspect_stale` 旁路告警（与 `detect` 的 #193 语义一致）；策略语义逐色保持（PROFILE_THEN_DEFAULT / DEFAULT_ONLY），UNION 为 find_candidates 专用并集逻辑明确拒绝。
2. **`OpenCVDetectBackend.detect_multi_sync`（新公开方法）**：一次 `imread` + 一次 `detect_multi`，与 `detect_sync` 同构（均在 to_thread 中执行，不阻塞事件循环）。
3. **`OpenCVDetectBackend.detect_colors`**：一次 CAPTURE + 一次 `detect_multi_sync` + 逐色 `_solve_detections`（估高 / transform / #673 对齐过滤，与颜色相关的必要解算保持逐色不变）。
4. **`_detect_from_image` 拆出 `_solve_detections`**：单色路径（`detect_sync` + `_solve_detections`）行为逐位不变，`detect_with_evidence` / `find_block` / `measure_placement` / GUI 权威校核单色主链零影响。

## 测试

- `test_detect_colors.py`：打桩从 `detect_sync` 迁移到 `detect_multi_sync`，新增 `multi_sync_calls == 1` 断言锁定「一次 imread 的多色入口」（旧逐色路径 = 每色 1 次 imread）。
- `test_detection_service.py` 新增 `TestDetectMulti` / `TestDetectMultiStaleProfile`：逐色等价（混合档案形态）、中文色名、DEFAULT_ONLY、UNION 拒绝、#193 旁路告警语义保持。
- 输出逐位等价继续由 `test_detect_all_equivalence.py`（三路径全字段深比较）锁定。
- 结果：vision 全目录 + agent mapping/vision_service 消费方 290 passed；全量 `uv run pytest --testmon`（建基线）通过。ruff check / format --check 全绿。

## 遗留

- `find_candidates`（颜色标定页）仍逐色 `detect`（含并集逻辑），不在本票范围；其交互式、非计时敏感，暂不接线 detect_all。
