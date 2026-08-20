# 2026-08-20 删除 vision 旧扁平颜色档案形态兼容点（issue #585）

> 对应 GitHub issue #585，分支 `chore/585-flat-color-profile-removal`（基于 building）。

## 背景与动机

颜色档案最早是扁平形态 `{"ranges": [...], "area": (下限, 上限)}`；现生产侧
`ColorProfileStore.merge_samples`（`src/embodied_agent/vision/opencv/color_profile.py`）
恒产出多匹配器形态 `{"matchers": [{"ranges", "area"}, ...]}`，扁平形态已无任何生产产出方，
只剩测试直接传扁平入参。`ColorDetector._detect_pipeline` 里还留着扁平兼容分支
`matchers = profile.get("matchers") or [profile]`，把扁平形态静默包成单匹配器。

按「少兼容」纪律（版本兼容 shim 必须声明删除时限，迁移期结束后删除），本次删除该兼容点：
档案缺失 `matchers` 键（或类型不符）时按「该抛就抛」原则显式抛 `ValueError`，不做静默降级。

## 功能点

### 生产代码（`src/embodied_agent/vision/opencv/detector.py`）

- 删除 `_detect_pipeline` 的扁平兼容分支 `matchers = profile.get("matchers") or [profile]`。
- 改为要求 `profile` 必含 `matchers` 键：`profile.get("matchers")` 非 `list`（含缺失键）时抛
  `ValueError`，报错信息说明档案必须为 `{"matchers": [...]}` 形态并附原值。
- 清理 `detect()` docstring 中对旧扁平形态的描述，只保留 `{"matchers": [...]}` 一种形态，
  并注明缺 `matchers` 键或类型不符时抛 `ValueError`。
- `profile=None` 默认阈值路径不变（docstring 与实现均未动默认路径逻辑）。
- `detect_all` 相关注释未提及旧形态（只讲"预处理按是否允许洗白增强分两种形态"，是中性描述），无需改动。

### 测试改造（`tests/embodied_agent/vision/test_opencv_detector_profile.py`）

- 辅助函数 `profile(ranges, area)` 改为返回 `{"matchers": [{"ranges": ranges, "area": area}]}`，
  原有 `TestProfileMode` 用例经辅助函数自动升级，逐个验证无需改。
- `TestPerSampleMatchers` 已直接内联 matchers 形态，本就符合新契约，无需改动。
- 测试文件中无专门验证「扁平形态被接受」的用例（旧扁平形态只是经辅助函数使用），
  故按业务新语义新增 `test_profile_without_matchers_raises`：
  旧扁平形态与空 dict 均断言抛 `ValueError`（match="matchers"）。

## 修改文件

| 文件 | 说明 |
| --- | --- |
| `src/embodied_agent/vision/opencv/detector.py` | 删除扁平兼容分支，缺 matchers 键显式抛 ValueError，清理 docstring |
| `src/embodied_agent/vision/opencv/color_profile.py` | 评审修复：`profile_for` docstring 残留旧扁平形态，改为 matchers 形态描述 |
| `tests/embodied_agent/vision/test_opencv_detector_profile.py` | 辅助函数改 matchers 形态，新增缺 matchers 键报错用例 |
| `docs/devlog/2026-08/2026-08-20-flat-color-profile-removal.md` | 本日志 |

## 评审修复（2026-08-20 双轴评审后）

- `color_profile.py` `profile_for` docstring 原写旧扁平形态 `{"ranges", "area"}`，与
  `merge_samples` 恒产出 matchers 形态矛盾，属同主题「该删没删」残留，改为 matchers 形态描述。
- `detector.py` docstring 与报错信息中 `{"ranges", "area"}` 的非法 dict 写法（形似 set），
  改为规范 dict 描述 `{"ranges": [...], "area": (下限,上限)}`。
- 测试 `test_profile_without_matchers_raises` 补一例「matchers 存在但非 list」的类型不符分支
  （`{"matchers": {...}}`），断言同样抛 `ValueError`。
- `_detect_pipeline` 增加一行注释声明「空 matchers 列表属合法（逐匹配器自然无结果），
  仅缺失键或类型不符显式报错」。

## 测试结果

- 目标测试 `uv run pytest tests/embodied_agent/vision/test_opencv_detector_profile.py -v`：14 passed。
- vision 域 `uv run pytest tests/embodied_agent/vision/ -q`：252 passed。
- 全量 `uv run pytest tests/ -v`：1742 passed, 19 skipped, 0 failed（19 个 skipped 为既有缺数据守卫，
  与本次改动无关）。
- `uv run ruff check src/ tests/` 与 `uv run ruff format --check src/ tests/`：全部通过。

## 遗留 / 下一步

- 无。扁平形态兼容点已从生产与测试两侧同时清除。
- 双轴评审（standards/spec）发现的 minor/nit 已全部修复收敛，无 blocker/major。
