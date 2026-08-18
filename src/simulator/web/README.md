# simulator/web — 仿真 Web 面板（three.js 观察窗 + 裁判模式）

一句话定位：`app.py` 是 FastAPI 应用工厂 `create_panel_app(world, renderer)`
（REST 快照/裁判操作 + 腕部相机 JPEG + 静态前端）；`static/` 是无构建纯静态
three.js 前端。uvicorn 启动归 CLI ticket（issue #408），默认地址常量
`PANEL_DEFAULT_HOST` / `PANEL_DEFAULT_PORT`（8090）在 `app.py`。

## 运行前提：vendor three.js

前端无构建、无 npm；three.js 以 ES module 直接 vendor 到本地（**gitignore
不入库**，现场无网可跑）。缺失时页面会提示本 README。

获取步骤（有网环境执行一次即可，版本固定 r170）：

```bash
# 在仓库根目录
mkdir -p src/simulator/web/static/vendor
curl -L -o src/simulator/web/static/vendor/three.module.min.js \
  https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.min.js
curl -L -o src/simulator/web/static/vendor/OrbitControls.js \
  https://cdn.jsdelivr.net/npm/three@0.170.0/examples/jsm/controls/OrbitControls.js
```

放置后目录形态：

```
static/
  index.html            # 页面骨架 + importmap（three → ./vendor/...）
  app.js                # 3D 场景 / 拖拽 / 轮询 / 裁判控件（three.js 壳层）
  panel_logic.js        # 拖拽纯逻辑模块（issue #487，node 单测覆盖，见下）
  package.json          # {"type": "module"}：使 node 按 ES module 解析 panel_logic.js
  vendor/               # gitignore，不入库
    three.module.min.js
    OrbitControls.js    # 官方 examples/jsm 版，内部 `import ... from "three"` 由 importmap 解析
```

> OrbitControls 官方文件 `import { ... } from 'three'`，index.html 的
> importmap 把 `three` 映射到本地 `three.module.min.js`，无需改动文件内容。

## 目录说明

- `app.py` — FastAPI 工厂与全部 REST 端点；通信为 REST 轮询（V1 不上
  Socket.IO，理由见 `app.py` 模块 docstring）；**面板内部视图通道**
  （issue #482）：`GET /api/panel/view` 直出 `SimWorld.panel_view()`（引擎真值
  含 z/四元数，与对外 snapshot 并行），裁判 POST 返回体统一切为视图载荷；
  任务卡图片上传为**裸字节体**（python-multipart 不在依赖里）。
- `static/index.html` / `static/app.js` — 观察窗（轨道视角）、腕部相机画面
  （img 轮询 `/api/frame.jpeg`）、裁判拖拽（raycast 到桌面平面，pointerup
  时 POST 写世界）、随机/重置/锁定/任务卡上传控件、状态栏（法兰位姿 RPY、
  吸盘持有、灯光、工作台锁定）。前端是**纯渲染 + 事件回传**：渲染直接消费
  视图 pose3d/geometry（基系 3D 位姿含真实 z 与翻倒四元数），不再自建平行
  世界模型（z 启发式/几何常量表/坐标换算已删除），拖拽提交仍用局部系
  x/y/yaw（POST 载荷不变）。
- `static/panel_logic.js` — **拖拽纯逻辑模块（issue #487）**：不依赖 three.js/DOM，
  从 app.js 抽出的拖拽交互纯函数——抓取偏移（对象中心跟随鼠标，不吸附，#441）、
  拖拽会话（pointermove 不得把 z 置 0，#443 回归核心）、松手提交换算 submitLocal
  （基系点 + 工作台位姿 → 局部系 x/y）、冻结/epoch 作废判定（#437）。app.js 只做
  事件监听 → 调纯逻辑 → 摆 three 对象。行为防护由 node 单测承担（见下）。

## 前端纯逻辑测试（node，无需 npm）

前端交互里不依赖 three.js 的纯逻辑集中在 `static/panel_logic.js`，用 node 内置
test runner 单测覆盖（仓库无 npm 依赖，node v24 可用即可）：

```bash
# 仓库根目录运行
node --test "tests_simulator/panel_js/*.test.mjs"
```

- 测试目录 `tests_simulator/panel_js/`（pytest 不收集 .mjs，与 `uv run pytest
  tests_simulator/` 互不干扰）。测试文件直接 import `panel_logic.js`；`static/
  package.json` 声明 `"type": "module"`，使 node 按 ES module 解析该 .js 文件。
- 用例覆盖（issue #487）：#443 回归（pointerdown→move×N→up 序列断言被拖对象 z
  全程 = 初始 z）、抓取偏移语义（中心不吸附鼠标、多次 move 不漂移）、submitLocal
  换算（含工作台 yaw ≠ 0，与 SimWorld.base_to_table 一致）、冻结/epoch 作废语义。
- **真浏览器验证不交仓库自动化**（three.js/raycast/DOM 不在此纯逻辑内）：由用户
  按 issue #487 的浏览器手动验证清单执行（当前可验：拖拽方块全程贴台不沉 #443、
  拖拽托盘/任务卡/工作台、锁定开关、随机/重置、任务卡上传）。

