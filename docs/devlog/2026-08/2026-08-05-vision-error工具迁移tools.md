# 2026-08-05 视觉误差工具迁移至 tools/

对应 GitHub issue #257：将视觉误差测量工具从 `src/embodied_agent/vision/` 迁移到 `tools/vision_error/` 独立包。

## 修改文件

- `git mv` 迁移六个文件（保留 git 历史）：
  - `src/embodied_agent/vision/error_analysis.py` → `tools/vision_error/error_analysis.py`
  - `src/embodied_agent/vision/error_session.py` → `tools/vision_error/error_session.py`
  - `src/embodied_agent/vision/error_recompute.py` → `tools/vision_error/error_recompute.py`
  - `tests/vision/test_error_analysis.py` → `tools/vision_error/tests/test_error_analysis.py`
  - `tests/vision/test_error_session.py` → `tools/vision_error/tests/test_error_session.py`
  - `tests/vision/test_error_recompute.py` → `tools/vision_error/tests/test_error_recompute.py`
- 新增 `tools/vision_error/main.py`：argparse CLI 入口，参数与原 `embodied-agent debug vision-error` / `vision-error-recompute` click 命令一一对应。
- 删除 `src/embodied_agent/cli.py` 中 `debug vision-error` 与 `debug vision-error-recompute` 两条命令。
- 文档同步：
  - 根 `AGENTS.md`：开发命令、架构概览代码分层、`tools/` 目录约定。
  - `src/embodied_agent/vision/AGENTS.md`：移除已迁移的三模块文件地图条目。
  - `tools/README.md` 工具列表表：新增 `vision_error/` 一行。
  - `tools/AGENTS.md` 工具清单地图表：新增 `vision_error/` 一行。
  - 新增 `tools/vision_error/README.md`：包规约（创建时间、贡献人、功能清单、用法、数据落盘说明、测试命令）。
- 新增本 devlog：`docs/devlog/2026-08/2026-08-05-vision-error工具迁移tools.md`。

## 功能变更点

- CLI 入口变更：
  - 旧：`uv run embodied-agent debug vision-error ...` / `uv run embodied-agent debug vision-error-recompute ...`
  - 新：`uv run python tools/vision_error/main.py measure|recompute ...`
- 工具包独立后：
  - `tools/vision_error/` 经 `sys.path.insert(0, ...)` 自引用同包模块，兼容直接脚本运行与 pytest。
  - 复用 `src/` 公共能力：`homography.inverse_transform`、`backend.calibration_for` 等均未改动。
  - `src/` 其余零改动。
- 数据落盘根目录不变：仍为 `data/vision_error/`。

## 测试结果

- `uv run pytest tools/vision_error/tests -q`：**33 passed**。
- 端到端验证：`uv run python tools/vision_error/main.py recompute data/vision_error/20260805_084545` 成功生成 `report_minarect.txt` 与 `report_compare.txt` 对比报告，既有会话可被新 recompute 消费。

## 遗留问题

- 无。
- PR #256 将随本次迁移更新为 `tools/` 形态。
