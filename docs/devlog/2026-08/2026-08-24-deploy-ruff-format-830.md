# 2026-08-24 deploy/ 存量格式债务清零（issue #830）

## 变更内容

- `deploy/linux/remote_deploy.py`、`deploy/linux/speech_dist/session.py` 跑 `ruff format` 对齐：行为中性的重排（隐式字符串拼接合并为单个 f-string、1 处引号风格统一、空行规范化），无任何逻辑变化。
- `pyproject.toml` ruff 排除注释补明口径：exclude 只拦默认扫描，显式传路径的 `ruff format --check` 仍会命中；存量债务已清零。

## 核验结果

- `ruff format --check`：deploy/ 下 21 个 py 文件全部通过。
- `ruff check src/ tests/`：通过。
- `tests/embodied_agent/deploy/` 专项测试：34 passed。
- 两文件 `py_compile` 通过。

## 遗留问题 / 下一步

- issue 正文路径有误（写的是 `deploy/remote_deploy.py`，实际文件自创建起就在 `deploy/linux/`），已在 PR 描述注明；如需可在合入时顺手在 issue 评论中记录修正。
- PR #874 待合入 building。