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
  app.js                # 3D 场景 / 拖拽 / 轮询 / 裁判控件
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
