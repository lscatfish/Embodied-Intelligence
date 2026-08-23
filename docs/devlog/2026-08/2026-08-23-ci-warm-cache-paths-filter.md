# 2026-08-23 CI 预热缓存按 uv.lock 过滤触发

## 新增/变更的功能点

- `.github/workflows/warm-cache.yml`：push 触发器增加 `paths: [uv.lock]` 过滤，只有 `uv.lock` 变更合入 building/main 时才跑预热；`workflow_dispatch` 保留作手动兜底（base 分支缓存被 LRU 淘汰时补预热）。
- 原理：setup-uv 缓存键 = `uv.lock` 内容哈希（`cache-dependency-glob: uv.lock`），lock 不变则已有缓存持续有效，空跑预热只是 restore 同键缓存、零效果。

## 测试结果

- 仅 CI 工作流 YAML 变更，不涉及生产代码，未跑本地测试；正确性由合并后首次 push 验证。

## 遗留问题或下一步计划

- 若 GitHub 缓存 10GB 配额 LRU 淘汰 base 分支缓存，在下次 `uv.lock` 变更前新 PR 会冷启动一次；届时手动 dispatch 本工作流即可，必要时再加低频 schedule 定时预热。
