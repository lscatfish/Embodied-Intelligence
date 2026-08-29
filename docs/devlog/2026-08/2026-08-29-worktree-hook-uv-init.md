# 2026-08-29 worktree post-checkout 钩子自动初始化 uv 环境

## 变更点

- `.githooks/post-checkout`：在既有"新建 worktree 自动初始化"块（分支式 checkout + 旧 HEAD 全零 + 排除主仓库/clone）中，在代码图谱索引之前新增 uv 环境初始化：
  - `uv sync --frozen --extra speech --extra dev --extra vision --extra webgl --extra optix`，与根 AGENTS.md 强制的全 extras 同步命令一致
  - `--frozen` 按已提交的 `uv.lock` 安装，钩子不改写锁文件，避免在新建 worktree 中产生锁文件差异
  - **optix 回退（单层）**：全 extras 同步失败（无 GPU/缺 MSVC+CUDA 构建链的机器）时，打印警告并回退为不含 optix 的同步；OptiX 渲染为显式 opt-in，缺包由运行期 `optix_available` 探测自动降级 WebGL，venv 照常可用。回退同步自身失败则错误照常抛出，不做二级兜底
  - 未安装 uv 时打印警告并跳过，不影响 worktree 创建（与 codebase-memory-mcp 的跳过策略一致）
- 根 `AGENTS.md`：`.githooks/` 速查行补充 post-checkout 的 uv 同步职责

## 测试结果

- `sh -n` 语法检查通过
- scratch worktree 端到端演练（按 git 传参惯例 `post-checkout <全零旧HEAD> <新HEAD> 1` 完整调用）：
  - **正常环境**：退出码 0，全程 48s；113 包安装，native wheel（embodied-simulator-optix，CUDA 构建）30s 内构建完成；`import simulator_optix`、`import embodied_agent` 均正常；`--frozen` 生效，`uv.lock` 未被改写
  - **模拟缺构建链**（`env -u INCLUDE -u LIB`）：native 构建如期失败（LNK1104），警告打出后回退同步 112 包（不含 simulator_optix），钩子退出码 0，仅 30s
  - **回退后升级回全量**：同一 venv 再跑正常路径，增量补装 native wheel（28ms）成功
  - 后续的代码图谱索引初始化照常执行
- 测试 scratch worktree 已删除，索引已同步清理

## 遗留问题

- uv 缓存（C 盘）与 worktree（D 盘）跨盘无法硬链接，每次建树会打印 "Failed to hardlink files; falling back to full copy" 警告（仅影响安装速度，不影响正确性）。如觉得噪音可全局 `setx UV_LINK_MODE copy` 压掉，未在钩子中代设
