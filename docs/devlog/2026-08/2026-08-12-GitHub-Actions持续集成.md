# GitHub Actions 持续集成

## 修改文件

- `.github/workflows/ci.yml`
- `docs/devlog/2026-08/2026-08-12-GitHub-Actions持续集成.md`

## 新增功能

- 新增 GitHub Actions 持续集成流程，在推送到 `building`、向 `building` 或 `main` 提交 PR 时运行，并支持手动触发。
- 仅修改 Markdown、Lua 脚本或 `docs/` 时跳过自动运行。
- 在 Windows runner 上并行执行 Python 与前端任务；Python 使用 3.13 和 uv 完整 extras，前端使用 Node.js 22 和 npm 锁文件。
- Python 任务执行 Ruff 格式检查、Ruff lint 和全量 pytest；前端任务执行 Vitest 和 Vite 构建。
- Python 任务检出 Git LFS 测试数据，确保视觉回归测试读取真实图片；前端任务不重复下载这些数据。
- 启用 uv/npm 缓存、同分支旧运行自动取消、20 分钟任务超时和只读仓库权限。

## 测试结果

- `git diff --check`：通过。
- `uv run python -c "...yaml.safe_load(...)..."`：通过，workflow YAML 可解析，且包含 `python`、`frontend` 两个 job。
- 关键字段静态核对：通过，触发分支、忽略路径、工具链版本、依赖同步及测试/构建命令均存在。
- 未运行 Python 与前端业务测试：本次仅新增 GitHub Actions 配置和开发日志，没有修改业务代码。
- 本机未安装 `actionlint`，GitHub Actions 专用语义需由首次云端运行继续验证。
- 首次云端运行：前端测试与构建通过；Python 因一处 Ruff 格式问题提前失败。
- 第二次云端运行：前端任务 56 秒通过；Python 格式与 lint 通过，pytest 为 `1344 passed, 24 skipped, 39 failed, 9 errors`，失败均指向 Git LFS 测试图片未被检出。Python job 总耗时 4 分 24 秒，其中依赖同步约 64 秒、pytest 约 3 分钟。
- 根据第二次运行修正 Python checkout，启用 `lfs: true`；修正后的完整云端结果待下一次推送验证。
- 根据 GitHub runner 的 Node.js 20 弃用警告，将 `actions/checkout`、`actions/setup-node`、`actions/setup-python` 升级到使用 Node.js 24 的 v7。
- 为试验完整 uv 下载缓存关闭 `setup-uv` 的 `prune-cache`；缓存会保留约 800 MiB 的 wheel，后续运行以缓存下载时间换取依赖下载时间。
- 修复两条云端偶发失败：健康监控测试改用第二次探活事件同步，AI 重试测试改用线程 HTTP 服务，避免固定 sleep 与单线程服务连接竞态。

## 遗留问题或下一步计划

- 修正 Git LFS 检出后继续观察 3 至 5 次 GitHub Actions 的实际耗时与稳定性，再决定是否将两个 job 配置为分支保护的必需检查。
- 云端测试延续仓库的 pytest `-n 8` 配置；后续根据 Windows runner 的实际耗时决定是否调整并发数。
