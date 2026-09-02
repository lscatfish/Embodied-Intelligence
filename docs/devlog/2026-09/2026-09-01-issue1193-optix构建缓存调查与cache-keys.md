# 2026-09-01 issue #1193：OptiX wheel 构建缓存调查与 uv cache-keys 落地

## 背景

每次 `git worktree add` 触发 `.githooks/post-checkout` 的 `uv sync --frozen ... --extra optix`
都会重编 OptiX native wheel；本机 uv 全局缓存里明明存着每个 commit 一个的
`embodied_simulator_optix-0.9.1.devN+g<hash>` 构建档，却复用不上。

## 调查结论（实测 + uv 源码）

1. **`uv sync` 不消费 `dist/*.whl`**：optix extra 走 `[tool.uv.sources]` 源码路径源，每次从
   源码目录构建；`dist/` 是 `vsdev uv build` 的产物，仅测试闸 `uv run --with` 引用且按铁律不入库。
2. **跨 worktree 复用不可行（uv 架构限制）**：file 类 cache-key 记录的是匹配文件的
   **ctime 时间戳**而非内容哈希（`uv-cache-info` crate 源码）；新 worktree 的新 checkout
   ctime 必然"更新"→ 必然重建。实测同 commit 第二棵树（走真实建树钩子）仍全量重编（36s）。
3. **worktree 下 git commit 键失效**：uv 把 worktree 的 gitdir 目录当文件打开（os error 5）
   → commit 恒为 null → 永不因 commit 前进失效；上游已知 bug astral-sh/uv#19705。
4. **默认行为有陈旧安装隐患（本票修的点）**：默认仅按 native 目录 pyproject 的 mtime 判
   失效，主仓 building 前进 commit 后 sync 毫无动作，venv 里装着远落后 tip 的 wheel
   （实测一例 dev182+ge8789ae3a，tip 已 dev231+）——测量/测试可能跑在旧 native 内核上而不自知。

## 变更

- `native/simulator_optix/pyproject.toml`：`[tool.uv] cache-keys` = 构建输入
  （pyproject/CMakeLists/cmake/cpp/cuda/include/python/third_party）ctime + git commit（tags）。
- `native/AGENTS.md`：铁律补「uv 构建缓存键」条目。

## 改后行为（真 clone 与 worktree 实测）

- 真 clone 首次 sync：构建 dev232+gde23a36d7，commit 键读取成功（`Some(Commit("de23a36d…"))`）。
- 真 clone 同 commit 二次 sync：no-op（`Checked 69 packages in 10ms`）。
- commit 前进（空提交，文件零变化）后再 sync：正确重建并装新版本（真 clone
  dev233+gc0323a238；worktree + uv 0.12.8 亦重建 dev233+gc3e34bbf0）。
- worktree 需 uv ≥0.11.20（上游 [#19706](https://github.com/astral-sh/uv/pull/19706) 修复
  #19705）：0.11.16 下实测空提交后 no-op（陈旧），升级 0.12.8 后正确重建。
- 新 worktree 每树仍需构建一次（本机 ~36s，含主包构建）——uv 架构限制。

## 测试结果

- 真 clone 三段验证（构建/no-op/commit 前进重建）全部符合预期。
- 原生验证闸：`vsdev uv build --project native/simulator_optix --wheel` +
  装轮跑 `native/simulator_optix/tests` 通过。
- 四档正式测量未跑：本票仅改 uv 缓存元数据，不触及内核代码路径，渲染性能不受影响。

## 遗留

- 跨 worktree 复用已编 wheel：uv 0.11.x 做不到（ctime 键 + 路径源按树判定）；上游出现
  内容寻址键后可重评。
- 建树钩子若去掉 `--extra optix`（需要 OptiX 的树手动全 extras 同步一次）可让无关树免付
  构建，语义变化待拍板（见 issue #1193 评论）。
