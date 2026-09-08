# 2026-09-07 final 前端构建产物 dist 退出版本库（反转 issue #631，摘取 building 06164ff2）

## 背景与决策

final 自 issue #631（2026-08-21）起把 `frontend/dist/` 随源码入库（`.gitignore`
用 `!` 取反解除全局 `dist/` 忽略），每次前端变更都要重建并同 PR 提交，合并常因
dist 冲突需重跑 npm build（如 88197c28）。building 分支在冻结前（2026-09-02
commit 06164ff2）已把 dist 退出版本库；本次按「存量变更按需摘取到 final」移植，
并补齐 gui/AGENTS.md 文档同步（building 的摘取 commit 未带文档）。

影响面核实：
- CI 无 wheel 打包/artifact 环节，frontend job 自跑 `npm ci` + `npm run build`，
  不依赖提交的 dist 也不回写——CI 结果不受影响。
- 主 agent 在 PC 上 uv 源码运行，不发布主包 wheel；EAI_BOX 只收
  `deploy/linux/` 的 `speech_dist`/`bridge_dist` 纯 Python sidecar，不打主包 wheel。
- 真实影响只剩：fresh checkout / 新机器无 dist 时 `cli.py::serve` 静默跳过挂载
  （无前端页面、不报错），本地自跑 `npm run build` 即恢复——与 building 一致。

## 变更点

- `.gitignore`：删除 issue #631 的取反例外 `!src/embodied_agent/gui/frontend/dist/`
  与注释，恢复全局 `dist/` 通配忽略（文案对齐 building 06164ff2）。
- `git rm --cached`：取消 `frontend/dist/` 三文件（`index.html`/`assets/index.css`/
  `assets/index.js`）跟踪，本地磁盘保留。
- `src/embodied_agent/gui/AGENTS.md`：frontend 表行 / 构建运行 / 注意事项三处
  同步「dist 不入库，本地/CI 自跑 `npm run build`，缺失时静默跳过挂载」。
- 无后端代码改动（`cli.py::serve` 本就防御性挂载）。

## 测试结果

- `uv build --wheel`：通过（wheel 不含 dist 为接受行为，同 building；主包无自动化
  wheel 分发，PC 上 uv 源码运行）。
- `uv sync`/editable 安装：不受影响（无构建钩子介入）。
- gui/AGENTS.md 文档同步完成。

## 遗留

- 后续前端变更不再提交 dist；改 `frontend/src/` 后本机 `npm run build` 生效。
- 历史 devlog（2026-08-21 起 #631 相关「dist 重建入库」记录）为当时事实，不改写。
