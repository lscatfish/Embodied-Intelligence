# CI uv 缓存预热工作流（2026-08-19）

## 背景

排查发现 CI 的 uv 依赖缓存跨 PR 从未命中：抽查最近 12 次含 Python job 的运行，仅 2 次命中（均为同一 PR 分支上的第二次运行）。根因是 `ci.yml` 只有 `pull_request` 触发，缓存一律保存到各 PR 自己的 `refs/pull/N/merge` 作用域下，其他 PR 与 base 分支（building/main）读不到；合并时刻又无 push 触发运行，base 分支名下永远没有缓存。副作用是每个 PR 重复保存一份 ~305MB 同 key 缓存，加速 10GB 配额 LRU 逐出。

## 修改文件

- 新增 `.github/workflows/warm-cache.yml`

## 功能点

- 新增「预热依赖缓存」工作流：push 到 `building`/`main`（即 PR 合并）或手动触发时，仅执行 checkout + setup-python + setup-uv + `uv sync --locked --extra speech --extra dev --extra vision`，把依赖缓存写入 base 分支作用域
- 缓存键与 extras 与 `ci.yml` 完全一致，PR 运行可直接命中 base 分支缓存，`uv sync` 预期从 1~4 分钟降到十几秒
- 刻意不跑 lint/测试：合并时刻不触发重型 CI；`ci.yml` 本身未改动，PR 检查行为不变

## 测试结果

- 未跑测试（纯 CI 配置变更，无代码改动）；工作流语法待合并后首次 push 验证

## 遗留问题

- 合并后第一次 push 到 building/main 才会产生首份 base 分支缓存；此前的 PR 仍冷启动一次
- `astral-sh/setup-uv@v6` 有 Node.js 20 弃用警告（被强制跑在 Node 24），后续可升 v7 消除
