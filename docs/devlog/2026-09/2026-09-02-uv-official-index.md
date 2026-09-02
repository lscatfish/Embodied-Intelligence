# uv 默认源换回官方 PyPI（#972）

## 变更内容

- `pyproject.toml`：`[[tool.uv.index]]` 默认源由清华镜像改为官方 `https://pypi.org/simple`（`default = true`）；清华源降级为命名备用源（`explicit = true`，不参与常规解析）。官方源网络不稳时临时切换：`uv sync --default-index tuna` / `uv lock --default-index tuna`。
- `uv.lock`：1535 处包 URL 由 `pypi.tuna.tsinghua.edu.cn` 替换为官方域名（文件 URL → `files.pythonhosted.org`，registry → `pypi.org/simple`）。113 包版本零漂移（纯域名替换，哈希路径不变）。
- `deploy/` 两个 `setup.sh` 维持清华源不动（盒子端网络环境刻意选择）。

## 关键经验

- uv 的 `default = true` index **永远排最低优先级**（官方文档明确），普通命名 index 会排在它之前被搜索——只改 default 不加 `explicit` 时全部包仍从镜像解析锁定。
- 已有 `uv.lock` 满足约束时，`uv lock` / `uv lock --refresh` 均不重写 URL；删除锁文件重新解析会引入大规模版本漂移（实测 43 包升级、openai 2→3）。换源不动版本的正确做法：文本替换域名（镜像与官方 URL 路径同构）+ `uv lock --check` 校验。

## 测试结果

- `uv lock --check` 通过；`uv sync --locked`（CI 口径）通过
- `uv sync --frozen --refresh-package click --refresh-package numpy`：官方源真实下载 + 哈希校验通过
- ruff format --check / ruff check：全部通过
- pytest（CI 口径 `-n 4`）：python job（tests/embodied_agent + tests/robot_protocol）1827 passed / 24 skipped；sim job（tests/simulator）472 passed / 39 skipped

## 遗留问题

- 无
