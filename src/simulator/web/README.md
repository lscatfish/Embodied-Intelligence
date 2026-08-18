# simulator/web — 仿真 Web 面板（three.js 观察窗 + 裁判模式 + 机械臂控制）

一句话定位：`app.py` 是 FastAPI 应用工厂 `create_panel_app(world, renderer, executor=None)`
（REST 快照/裁判操作/机械臂控制/场景锁 + 腕部相机 JPEG + 静态前端）；`static/` 是无构建
纯静态 three.js 前端。uvicorn 启动归 CLI ticket（issue #408），默认地址常量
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
  含 z/四元数，与对外 snapshot 并行）+ app 层附加会话态场景锁 `scene_locked`，
  裁判 POST 返回体统一切为视图载荷；
  任务卡图片上传为**裸字节体**（python-multipart 不在依赖里）。
  **机械臂控制（issue #457）**：`POST /api/arm/jog`（点动：axis/dir/step/gear，
  平移 mm / 旋转 °，相对当前法兰）与 `POST /api/arm/goto`（XYZ 米 + RX/RY/RZ 度，
  固定 FAST 挡）经注入的 `MotionExecutor`（`create_panel_app(..., executor=...)`，
  缺省 None 时端点 503；runner 注入同一实例与 TCP 通道共用运动语义）。
  **场景锁定键（issue #457）**：`POST/GET /api/scene/lock` 会话态内存锁（重启回
  默认不锁），锁定后拖拽类端点（blocks/tray/cards/workbench move）返 409，机械臂
  端点不受限（锁场景不锁臂）。
  **工具头安装参数调参（issue #469）**：`GET /api/toolhead/mount` 回显当前九参数
  （camera/suction 两节，滑块回显源）+ `POST /api/toolhead/mount`（全量或部分；
  吸盘参数 → `world.rematerialize` 重建引擎场景，相机参数 → 字段直写；
  `MotionExecutor.busy` 时 409 运动中拒调，非法吸盘倾角 422）+ `POST
  /api/toolhead/mount/save`（`save_toolhead_mount` 写回 simulator.yaml，ruamel
  round-trip 保留注释）+ `POST /api/toolhead/mount/reload`（重读文件重置运行态，
  吸盘同样走 rematerialize）。
- `static/index.html` / `static/app.js` — 观察窗（轨道视角）、腕部相机画面
  （img 轮询 `/api/frame.jpeg`）、裁判拖拽（raycast 到桌面平面，pointerup
  时 POST 写世界）、随机/重置/锁定/任务卡上传控件、状态栏（法兰位姿 RPY、
  吸盘持有、灯光、工作台锁定、场景锁定）。**机械臂控制区（issue #457）**：
  12 个点动按钮（X±/Y±/Z±/RX±/RY±/RZ±，一次点击走一步）+ 速度挡位（五挡默认
  MEDIUM）+ 平移/旋转步长选择（平移 0.1/0.5/1/2/5/10 mm、旋转 0.1/0.5/1/2/5°，
  默认 0.5）+ 目标位姿直达表单（mm/°，读取当前/执行，固定 FAST 挡）+ 场景锁定
  键。**工具头安装参数区（issue #469）**：九参数滑块 + 数值输入（相机五参 + 吸盘
  四参，按 simulator.yaml 分组）；滑块给宽松范围（不预设硬边界），数值输入可超出
  滑块范围，非法值由服务端 SuctionSpring 校验经 409/422 透出显示；滑块松手/数值
  回车即调参生效（相机直写 + 吸盘 rematerialize，即时生效不落盘），「保存到
  simulator.yaml」/「重置为文件值」按钮显式持久化与回读。前端是**纯渲染 + 事件
  回传**：渲染直接消费视图 pose3d/geometry（基系 3D
  位姿含真实 z 与翻倒四元数），不再自建平行世界模型（z 启发式/几何常量表/坐标
  换算已删除），拖拽提交仍用局部系 x/y/yaw（POST 载荷不变）。
- `static/panel_logic.js` — **面板纯逻辑模块（issue #487 + #457）**：不依赖
  three.js/DOM，node 单测覆盖。拖拽部分——抓取偏移（对象中心跟随鼠标，不吸附，
  #441）、拖拽会话（pointermove 不得把 z 置 0，#443 回归核心）、松手提交换算
  submitLocal（基系点 + 工作台位姿 → 局部系 x/y）、冻结/epoch 作废判定（#437）。
  机械臂控制/场景锁部分——步长选择（`jogStepFor`：平移轴用平移步长、旋转轴用
  旋转步长）、请求载荷组装（`jogRequest`/`gotoRequest`：mm/° → 服务端 REST 载荷）、
  拖拽允许判定（`canDrag`：场景锁 = 总闸，workbench.locked 只锁工作台）。
  工具头安装参数调参部分（issue #469）——参数分组（`MOUNT_GROUPS`：camera 五参 /
  suction 四参 + 滑块宽松范围，不预设硬边界）、载荷组装（`mountRequest`：平铺值 →
  POST 请求体）、回显铺平（`flattenMountResponse`：GET 响应 → 平铺值）。app.js
  只做事件监听 → 调纯逻辑 → 摆 three 对象。行为防护由 node 单测承担（见下）。

## 机械臂控制与场景锁（issue #457）

- 机械臂控制三形态：**点动**（12 按钮 + 挡位/步长，一次点击走一步，相对当前法兰；
  旋转为 ROTATE_REL 同口径——RPY 增量 Z-Y-X 序叠加当前姿态）、**目标位姿直达**
  （XYZ mm + RX/RY/RZ ° 全量输入，固定 FAST 挡，RPY→四元数用 `rpy_to_quaternion`）、
  鼠标拖拽（本票只定义代码接缝，拖拽手势 UI 留后续票）。运动中再发命令经执行器
  串行锁排队（与 TCP 通道同语义）；运动中反馈由视图轮询（10Hz）里法兰位姿实时
  变化承担。
- **场景锁定键**：服务端会话态锁（面板 app 内存，重启回默认不锁）。锁定后拖拽
  类端点返 409、机械臂端点不受限（锁场景不锁臂）；前端按锁定态禁用拖拽（canDrag
  拒绝 + 观察窗置灰叠加提示）。与既有 workbench.locked 两级叠加（场景锁 = 总闸，
  workbench.locked 语义不变）。锁状态经面板视图载荷 `scene_locked` 与
  `GET /api/scene/lock` 双通道可读。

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
  issue #457 新增 `panel_arm.test.mjs`：步长选择（平移/旋转）、点动/直达请求载荷
  组装（mm/° → REST 契约）、场景锁拖拽允许判定（canDrag 三级态）。
  issue #469 新增 `panel_mount.test.mjs`：参数分组（camera/suction 两节共九参 + 滑块
  宽松范围）、载荷组装（平铺值 → POST 请求体，字符串数值化）、回显铺平（GET 响应
  → 平铺值，与 mountRequest 互逆）。
- **真浏览器验证不交仓库自动化**（three.js/raycast/DOM 不在此纯逻辑内）：由用户
  按 issue #487 的浏览器手动验证清单执行（当前可验：拖拽方块全程贴台不沉 #443、
  拖拽托盘/任务卡/工作台、锁定开关、随机/重置、任务卡上传）。issue #457 后追加：
  12 个点动按钮走一步、挡位/步长切换、直达表单读取当前/执行（固定 FAST）、
  场景锁定键（拖拽置灰禁拖、机械臂仍可控制）。issue #469 后追加：工具头安装参数
  滑块拖动/数值输入即调参生效（3D 工具头几何与腕部相机图随新参数出图）、保存到
  simulator.yaml（文件注释保留）、重置为文件值（滑块回读）、运动中调参被拒提示
  （409）与非法值提示（422）。

