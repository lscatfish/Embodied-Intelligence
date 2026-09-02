# 2026-08-29 前端构建产物固定文件名 + 静态托管 no-cache 缓存头

## 动机

dist 入库但产物带 content hash（`index-CibXeSx-.js`），每次构建 git 里"删旧 hash 文件 + 加新 hash 文件"，diff 噪音大（用户提出）。

## 变更点

- `frontend/vite.config.js`：build 段固定产物名（`entryFileNames: 'assets/index.js'`、`assetFileNames: 'assets/[name][extname]'`），构建产物从此恒为 `index.html` + `assets/index.js` + `assets/index.css` 三个文件。
- `gui/static_files.py`（新增）：`NoCacheStaticFiles`（StaticFiles 子类，starlette 1.3.1 的 `file_response` 为同步方法），所有静态响应带 `Cache-Control: no-cache`——文件名固定后缓存破坏唯一依赖此头（配合 ETag revalidate），否则浏览器启发式缓存会拿旧 JS。
- `cli.py::serve`：dist 挂载改用 `NoCacheStaticFiles`（函数内就近导入，保持 cli.py 重依赖延迟导入风格）；删除不再使用的 `StaticFiles` 导入。
- `gui/AGENTS.md`：结构地图补 `static_files.py` 条目、`frontend/` 行注明固定文件名。
- `tests/embodied_agent/gui/test_static_files.py`（新增）：锁 no-cache 头契约（`/`、`/index.html`、`/assets/index.js` 三路径）。
- `frontend/dist/`：重建为固定名产物（最后一次 hash 文件更替）。

## 测试结果

- 前端 vitest：42/42 通过。
- 后端 `tests/embodied_agent/gui/` 全量：318/318 通过（含新增缓存头契约测试）。
- ruff check/format：通过。

## 备注

- starlette `file_response` 签名随版本可能变（本机 1.3.1 为同步），子类用 `*args/**kwargs` 转发降低耦合。
