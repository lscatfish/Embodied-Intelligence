# GitHub Actions 持续集成

## 修改文件

- `.github/workflows/ci.yml`
- `docs/devlog/2026-08/2026-08-12-GitHub-Actions持续集成.md`

## 新增功能

- 新增 GitHub Actions 持续集成流程，在推送到 `building`、向 `building` 或 `main` 提交 PR 时运行，并支持手动触发。
- 仅修改 Markdown、Lua 脚本或 `docs/` 时跳过自动运行。
- 在 Windows runner 上并行执行 Python 与前端任务；Python 使用 3.13 和 uv 完整 extras，前端使用 Node.js 22 和 npm 锁文件。
- Python 任务执行 Ruff 格式检查、Ruff lint 和全量 pytest；前端任务执行 Vitest 和 Vite 构建。
- 启用 uv/npm 缓存、同分支旧运行自动取消、20 分钟任务超时和只读仓库权限。

## 测试结果

- `git diff --check`：通过。
- `uv run python -c "...yaml.safe_load(...)..."`：通过，workflow YAML 可解析，且包含 `python`、`frontend` 两个 job。
- 关键字段静态核对：通过，触发分支、忽略路径、工具链版本、依赖同步及测试/构建命令均存在。
- 未运行 Python 与前端业务测试：本次仅新增 GitHub Actions 配置和开发日志，没有修改业务代码。
- 本机未安装 `actionlint`，GitHub Actions 专用语义需由首次云端运行继续验证。

## 遗留问题或下一步计划

- 首次合入后观察 3 至 5 次 GitHub Actions 的实际耗时与稳定性，再决定是否将两个 job 配置为分支保护的必需检查。
- 云端测试延续仓库的 pytest `-n 8` 配置；后续根据 Windows runner 的实际耗时决定是否调整并发数。
