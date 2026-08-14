# 2026-08-14 仿真 Web 面板（issue #407）

## 修改文件

- `src/embodied_agent/simulator/web/__init__.py`（新增）— 子包出口
- `src/embodied_agent/simulator/web/app.py`（新增）— `create_panel_app(world, renderer)` FastAPI 工厂
- `src/embodied_agent/simulator/web/static/index.html` / `static/app.js`（新增）— 无构建 three.js 前端
- `src/embodied_agent/simulator/web/README.md`（新增）— three.js vendor 获取步骤与目录说明
- `src/embodied_agent/simulator/entities.py` — ToolHead 新增 `light_on` 字段
- `src/embodied_agent/simulator/world.py` — snapshot 的 toolhead 增加 `light_on`
- `src/embodied_agent/simulator/robot_server.py` — LIGHT_ON/OFF 真值下沉到 `world.toolhead.light_on`（`light_on` 属性改读世界，对外接口不变）
- `tests_simulator/test_panel_app.py`（新增）— REST 契约测试 16 例
- `src/embodied_agent/simulator/AGENTS.md` — 文件地图追加 `web/` 条目
- `.gitignore` — vendor three.js 目录条目

## 新增/变更功能点

- 面板 REST：`GET /api/snapshot`、`GET /api/frame.jpeg`、裁判操作（blocks/tray/cards/workbench move、workbench lock、cards image 上传/取回、randomize 带种子、reset 就地重置）。
- 通信方案：REST 轮询（快照 10Hz、相机 ~2Hz），V1 不上 Socket.IO——低频人机界面，轮询无连接生命周期要维护；理由写在 `app.py` docstring。
- 任务卡图片上传用裸字节体（python-multipart 不在依赖，禁止新依赖）；GET 按魔数嗅探 Content-Type。
- 工作台锁定时 `workbench/move` 返回 409；被吸住方块拒动（409）；拖方块入槽自动判 IN_SLOT（复用 Tray.slot_at）。
- reset 语义：就地逐字段重置为 default_world 布局，不替换世界/实体对象（引用注入不断裂）；任务卡图片与灯光一并复位。
- 灯光状态从 robot_server 私有字段下沉到 ToolHead.light_on，快照可见，面板状态栏可显示。
- 前端：three.js 观察窗（OrbitControls）、桌面/六方块/托盘+槽色块/任务卡贴图/工具头组合体（被吸方块粘吸盘，z 复用弹簧解算）、腕部相机 img 轮询、裁判拖拽（raycast 到基系 z=0 平面，pointerup POST）、随机（可填种子）/重置/锁定开关/任务卡上传。
- three.js r170 vendor 到 `static/vendor/`（gitignore 不入库，现场无网可跑），README 给出固定版本 CDN 获取命令。

## 测试结果

- `uv run pytest tests_simulator/ -v`：56 passed（含新增 test_panel_app.py 16 例）
- `uv run ruff check src/embodied_agent/simulator/ tests_simulator/`：All checks passed
- `uv run ruff format`：1 file reformatted（测试文件排版），复跑通过

## 遗留问题 / 下一步

- uvicorn 启动入口归 CLI ticket（issue #408），本 ticket 只到 app 工厂（默认端口常量 `PANEL_DEFAULT_PORT=8090` 已就位）。
- 前端 JS 无自动化测试设施，仅真机浏览器手验；vendor 文件缺失时页面有兜底提示。
- 拖拽只改 x/y（yaw 保留原值）；运动中位姿平滑动画若需要可后续加 Socket.IO 通道（快照契约不变）。
