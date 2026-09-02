# 2026-09-02 GUI 前端构建产物退出版本库

## 背景

此前按 issue #631 的约定，`frontend/dist/` 构建产物随源码入库（`.gitignore` 对上方 `dist/` 通配忽略取反），避免现场机器拉代码后页面陈旧。本次按项目发展取向调整：构建产物退出版本库，改由本地 / CI 自跑 `npm run build` 生成。

## 改动

- `.gitignore`：删除 `src/embodied_agent/gui/frontend/dist/` 的取反例外（含 issue #631 注释），`dist/` 恢复由根通配忽略；注释改为说明"产物不入库，本地/CI 自跑 npm run build"。
- `git rm -r --cached src/embodied_agent/gui/frontend/dist/`：三个跟踪文件（`index.html`、`assets/index.js`、`assets/index.css`）取消跟踪，本地磁盘文件保留。
- `src/embodied_agent/gui/AGENTS.md`：三处同步——结构地图 `frontend/` 行、构建/运行节、注意事项节，把"已入库/随 PR 提交"改为"不入库（gitignore，本地/CI 自行构建）"。
- 后端无代码改动：`cli.py::serve` 本就 `if frontend_dist.exists()` 防御性挂载，dist 缺失时静默跳过、不报错；`tests/embodied_agent/gui/test_static_files.py` 自建临时 dist，不依赖仓库产物。

## 影响

- 语义：fresh checkout 或现场机器拉代码后需先 `cd frontend && npm run build` 才有页面；未构建时服务正常起、只是无前端页面。
- CI 的 `frontend` job 本就执行 `npm run build`（构建门禁保留），产物不随 CI 分发，属纯校验。
- 消除构建产物 diff 噪音与"改 src 忘 rebuild 提交旧 dist"的 stale 风险。

## 遗留 / 下一步

- 无。若现场机器确需免构建即可用页面，可后续引入"CI 构建产物作为 release 附件/部署包随发"的发布机制（本次不引入）。
