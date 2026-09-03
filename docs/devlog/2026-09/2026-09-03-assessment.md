# 2026-09-03 agent/observation/assessment 单帧评估与统一场景归类（#1333 W3a）

## 新增/变更

- `src/embodied_agent/agent/observation/models.py`：新增 `SceneClassification`（方案 §7 归类结果值对象，含 board_transform 证据字段；按 #1333「观察数据契约类型归属」补充决议归探索状态域 models.py，非 assessment.py 本体）
- `src/embodied_agent/agent/observation/assessment.py`（新建，纯函数域——不 I/O、不移动机器人、不拍照、不写盘）：
  - `board_transform_from_anchors`：混合锚点（直接可见槽 + 已确认 block_on_slot 方块标记）包装为 `estimate_board_transform` 入参（grilling 3/7 决议 4：复用不复制）；锚点 <3 返回 None
  - `classify_scene_candidates`：方案 §7 九步统一归类——基线/整板变换（本批恒等，板跟随提交路径已传播基线）→ 六槽预测 → 同色容差匹配 → 固连关系优先解释已占用槽（方块标记进 blocks）→ 同色不去重 → 独立方块三级实例关联（关系反查/快照一致/帧内 ID）→ 真歧义 unresolved → 青/粉/棕只进 blocks → 候选计数只记事实；锚点充足仍拟合失败 = 几何矛盾 → inconsistent
  - `RegionAssessment` + `assess_tray_area`/`assess_block_area`/`assess_task_card`：自适应证据闸区域评估（零候选不作负语义结论）
- `agent/observation/__init__.py`：导出全部公开符号
- `src/embodied_agent/agent/AGENTS.md`：observation 目录条目补 assessment.py

## 测试

- 新增 `tests/embodied_agent/agent/observation/assessment_testkit.py`（复用 tests/agent `testkit_data` 六槽 85mm 网格真值，真实 AssemblyWorkspace 只走公开接口）+ `test_assessment.py`（24 用例：九步归类各场景/刚体恢复 oracle/三态判据/三级实例关联/区域评估闸门）
- `uv run pytest tests/embodied_agent/agent/observation/ -v`：65 passed（含既有 sites/models）
- `uv run pytest tests/embodied_agent/agent/test_workspace.py tests/embodied_agent/agent/test_board_pose.py -q`：40 passed
- `uv run ruff check src/ tests/`：通过

## 判据常量（全部未校准，#1333 黑框线评估纪律，生产闸值待 #1351 实测）

`SLOT_MATCH_TOLERANCE_M=0.02` / `MIN_FIT_ANCHORS=3` / `TRAY_CONFIRM_MIN_MATCHED_SLOTS=4` / `TRAY_RMS_GATE_M=0.01` / `SQUARE_QUALITY_GATE=0.5`

## 遗留

- 托盘整体移动的单帧再捕获不归 classify（板跟随链路职责），classify 把偏离如实记录为未匹配 + propagated
- 探索快照尚无整板变换字段，`_current_board_transform` 恒等；W3b explorer 接入快照字段后改从 `current_exploration()` 读取
- `explorer.py`（W3b）将消费本模块 assess_* 落 `SemanticRegionBinding`
