# simulator/web — 仿真 Web 面板（three.js 观察窗 + 裁判模式 + 机械臂控制）

一句话定位：`app.py` 是 FastAPI 应用工厂 `create_panel_app(world, renderer, executor=None,
layout_store=None, capture_renderer=None)`（REST 快照/裁判操作/机械臂控制/场景锁/环境
光档（双光源模型 #795）+ 腕部相机 JPEG + 静态前端）；`static/` 是无构建纯静态 three.js
前端。uvicorn
启动归 CLI ticket（issue #408），默认地址常量 `PANEL_DEFAULT_HOST` /
`PANEL_DEFAULT_PORT`（8090）在 `app.py`。

## 运行前提：vendor three.js 生态

前端无构建、无 npm；three.js 及路径追踪依赖以 ES module 直接 vendor 到本地
（**已入库（git 跟踪），clone 即有**，现场无网可跑）。缺失时页面会提示本 README。

获取步骤（仅重新 vendor / 升级 three 版本时执行；正常 clone 已自带，版本固定 three r185）：

```bash
# 在仓库根目录
mkdir -p src/simulator/web/static/vendor
# three r185 双件：three.module.min.js 内部 `import ... from "./three.core.min.js"`，
# 两个文件都要
curl -L -o src/simulator/web/static/vendor/three.module.min.js \
  https://cdn.jsdelivr.net/npm/three@0.185.0/build/three.module.min.js
curl -L -o src/simulator/web/static/vendor/three.core.min.js \
  https://cdn.jsdelivr.net/npm/three@0.185.0/build/three.core.min.js
curl -L -o src/simulator/web/static/vendor/OrbitControls.js \
  https://cdn.jsdelivr.net/npm/three@0.185.0/examples/jsm/controls/OrbitControls.js
curl -L -o src/simulator/web/static/vendor/Pass.js \
  https://cdn.jsdelivr.net/npm/three@0.185.0/examples/jsm/postprocessing/Pass.js
# 路径追踪两库：npm tgz 解包 src/ 树 + LICENSE + package.json（--strip-components=1）
mkdir -p src/simulator/web/static/vendor/three-gpu-pathtracer \
         src/simulator/web/static/vendor/three-mesh-bvh
curl -L -o /tmp/three-gpu-pathtracer.tgz \
  https://registry.npmjs.org/three-gpu-pathtracer/-/three-gpu-pathtracer-0.0.24.tgz
tar -xzf /tmp/three-gpu-pathtracer.tgz -C src/simulator/web/static/vendor/three-gpu-pathtracer \
  --strip-components=1 package/src package/LICENSE package/package.json
curl -L -o /tmp/three-mesh-bvh.tgz \
  https://registry.npmjs.org/three-mesh-bvh/-/three-mesh-bvh-0.9.14.tgz
tar -xzf /tmp/three-mesh-bvh.tgz -C src/simulator/web/static/vendor/three-mesh-bvh \
  --strip-components=1 package/src package/LICENSE package/package.json
```

> **本地补丁（#948，重新 vendor 时必须保留）**：
> `three-gpu-pathtracer/src/core/utils/sceneUpdateUtils.js` 的 `getLights()` 先按
> Three.js `renderOrder`、再按 vendor 原有 UUID 排序。低采样 `stableNoise` 会把灯
> 索引差异固化成不同画面；只按每进程随机 UUID 排序会造成橙黄串色双态。
> `tests/simulator/panel_js/lights.test.mjs` 锁定该补丁。

放置后目录形态：

```
static/
    index.html            # 页面骨架 + importmap（three → ./vendor/...）
    app.js                # 启动装配（issue #872）：构建 scene → 建 PanelState → 逐件
                          # init 控制器 → 轮询 → animate（交互逻辑迁 controllers/）
    capture.html          # 出图页（issue #752）：无 UI，由 headless Edge 加载，暴露 __ready/__capture
    capture.js            # 出图页脚本：createScene(interactive=false) + window.__capture
                          # ({payload, texture_updates})→base64——同一调用先应用任务卡纹理
                          # 增量进页面缓存并校验 refs、再出图（#960：渲染零网络请求）
    scene/                # 面板与出图页共用的 three.js 场景模块（issue #752）
    index.js            # createScene(container, opts) / applyView(scene, view) / renderCapture(scene, payload)
    entities.js         # 由 panel_view geometry 建 mesh + 工具头（六色 RGB 单一颜色源）
    card_texture.js     # 任务卡贴图（#960 双路径：CAPTURE 消费 Python 下发的规范化
                        # RGB8 纹理增量（页面持久缓存 + refs 校验）；面板观察窗走
                        # GET API + canvas 占位——渲染真值唯一来源在 Python
                        # CardTextureService，出图页不再请求 /api/cards/{slot}/image）
    camera_math.js      # 相机矩阵纯逻辑（投影矩阵组装/NDC↔像素，node 单测覆盖）
    distortion.js       # 镜头畸变 GLSL 后处理（#795）：OpenCV 五系数反向不动点迭代逐
                        # 像素扭曲采样，与 camera.py project_camera 同一数学模型（全零直通）
    lights.js           # 双光源模型（#795）：环境光档预设表 LIGHTING_PRESETS（唯一数据源）
                        # + 腕部光 WRIST_LIGHT/attachWristLight/applyWristLight（DO_00
                        # 协议独占开关，挂工具头相机盒）——createLights/applyLighting 光照
                        # 装配（面板页与出图页共用）
    materials.js        # 表面材质档案消费（#752 PR-3）：校验/工厂/applyMaterials 归属校验
    pathtrace/          # 路径追踪出图引擎（拟真渲染）：index.js 单发出图编排 + lights.js
                        # PT 光配装（IBL 环境 + 矩形面积光）+ post.js 智能降噪
    textures/           # 程序纹理族（拟真渲染）：prng.js 噪声基元 / paper.js 纸纹理 /
                        # steel.js 喷漆钢板 / grain.js 方块颗粒 / tray_print.js 托盘打印纹
                        # decal + index.js 纹理族注册表
    post/               # post/finish.js 镜头收尾 pass（暗角 + 固定颗粒，两引擎共用）
                        # + post/tone_map.js/tone_map_math.js Neutral tone mapping
                        # 双实现（#908/#923：#1414 起 exposure uniform 在 Neutral
                        # 曲线前乘，光栅与 PT 两条链共用同一 pass）
  panel_logic.js        # 拖拽纯逻辑模块（issue #487，node 单测覆盖，见下）
  panel_state.js        # PanelState 共享状态容器（issue #872）：createPanelState() 产出
                        # latestView/currentLighting/currentWristLight/currentMaterials，
                        # 各控制器读写同一实例
  pump_audio.js         # 吸盘工作音独立件（issue #871）：PumpAudio（WebAudio 三节点 +
                        # 首次手势解锁）+ applyPumpSound（判定走 panel_logic 单一实现）
  controllers/          # 面板交互控制器（issue #872）：app.js 启动装配逐件 init(state, deps)
    observers.js        # 轮询 + 视图→面板 UI 更新（applyView：灯光/材质同步——#1415 起
                        # 材质按 surface 循环同步双下拉 + 状态栏 +
                        # 场景锁回写 + 泵音 + gripBtn 变色）+ postJson/postView 共享件
    drag_select.js      # 裁判拖拽 + 点选 + 选择面板 + 随机/重置/任务卡上传 + 锁定键
    arm_panel.js        # 机械臂点动/直达/读位姿
    mount_panel.js      # 工具头安装参数调参
    render_controls.js  # 灯光/材质下拉 change（材质下拉按 surface 双下拉：桌面 +
                        # 托盘板，surface 集单一来源 scene/materials.js SURFACES，#1415）
                        # + 镜头畸变调参 + 相机视场角调参（#1413）
                        # + 通光量调参（#1414）+ 托盘框线线宽调参（#1350）
                        # + 方块高度调参（#1422）+ OptiX 档位
                        # 应用/保存/重置（#961）
    panel_actions.js    # 吸盘/扶正/yaw 步进 + 面板消息
    layout_panel.js     # 布局存档
    profile_panel.js    # 设备档案（新建/切换/保存/删除，issue #1411）
  package.json          # {"type": "module"}：使 node 按 ES module 解析 panel_logic.js
  vendor/               # 已入库（git 跟踪），clone 即有
    three.module.min.js # r185 主件（内部 import ./three.core.min.js）
    three.core.min.js   # r185 核心件，three.module.min.js 的同目录依赖
    OrbitControls.js    # 官方 examples/jsm 版，内部 `import ... from "three"` 由 importmap 解析
    Pass.js             # three examples 后处理基类（three/examples/jsm/postprocessing/Pass.js）
    three-gpu-pathtracer/  # 0.0.24（MIT，src/ 全树 + LICENSE）
    three-mesh-bvh/        # 0.9.14（MIT，src/ 全树 + LICENSE）
```

> OrbitControls 官方文件 `import { ... } from 'three'`，index.html 的
> importmap 把 `three` 映射到本地 `three.module.min.js`，无需改动文件内容。
> capture.html 的 importmap 额外新增三个映射：`three/examples/jsm/postprocessing/Pass.js`
> → `./vendor/Pass.js`、`three-mesh-bvh` → `./vendor/three-mesh-bvh/src/index.js`、
> `three-gpu-pathtracer` → `./vendor/three-gpu-pathtracer/src/index.js`（路径追踪出图页专用，
> 面板页 index.html 不加载）。

## 目录说明

- `app.py` — 组合根（issue #868）：`create_panel_app(world, renderer, executor=None,
  layout_store=None, capture_renderer=None)` 构造 `PanelContext` + 注册 `web/routes/`
  七域路由 + SimulatorError 全局 handler + `/materials/` 与 `/` 静态挂载；REST 端点
  handler 实现已迁 `web/routes/`（见下条目），本条目的端点协议语义仍为准确参考。
  通信为 REST 轮询（V1 不上
  Socket.IO，理由见 `app.py` 模块 docstring）；**面板内部视图通道**
  （issue #482）：`GET /api/panel/view` 直出 `SimWorld.panel_view()`（引擎真值
  含 z/四元数，与对外 snapshot 并行）+ app 层附加会话态场景锁 `scene_locked`，
  裁判 POST 返回体统一切为视图载荷；
  任务卡图片上传为**裸字节体**（python-multipart 不在依赖里）；#960 起上传字节
  先经共享 `CardTextureService.validate_upload` 解码校验——坏图 422（旧图保持），
  空体 400；`GET /api/cards/{slot}/image` 返回原始上传字节（逐字节无损），仅保留
  给上传回显与面板 3D 观察窗（`scene/card_texture.js` 的 `refreshPanelCardTexture`），
  **CAPTURE 渲染不再是它的运行依赖**——任务卡内容经渲染快照
  `RenderSnapshot.card_textures` 规范化像素 + WebGL 增量纹理链（`texture_updates`）
  随出图请求原子下发，出图页零网络请求（面板停服后 renderer 仍可出图，测试锁定）。
  **机械臂控制（issue #457）**：`POST /api/arm/jog`（点动：axis/dir/step/gear，
  平移 mm / 旋转 °，相对当前法兰）与 `POST /api/arm/goto`（XYZ 米 + RX/RY/RZ 度，
  固定 FAST 挡）经注入的 `MotionExecutor`（`create_panel_app(..., executor=...)`，
  缺省 None 时端点 503；runner 注入同一实例与 TCP 通道共用运动语义）。
  **场景锁定键（issue #457）**：`POST/GET /api/scene/lock` 会话态内存锁（重启回
  默认不锁），锁定后拖拽类端点（blocks/tray/cards/workbench move）与场景级重摆端点
  （一键随机/场景重置/载入布局）返 409，机械臂端点不受限（锁场景不锁臂）。
  **吸盘按钮 + 姿态人工干预（issue #503）**：`POST /api/panel/grip`（吸取）/
  `POST /api/panel/release`（释放）直接调 `SimWorld.grip()/release()`——与 TCP
  `GRIP`/`RELEASE` 同一底层实现，面板 adapter 零抓放语义；返回 `{ok, holding,
  ...}`（ok 表达密封判定是否成功，未吸到/空吸盘/已持有 = ok:false + reason）。
  `POST /api/panel/right_block`（{color}）/ `POST /api/panel/right_all_blocks`
  扶正（保持 XY、彩色面朝上、物理沉降）；`POST /api/panel/rotate_yaw`
  （{target, delta_deg}）对象 yaw 步进（绕世界 Z 轴，±5/±45°），target =
  `block:<color>` / `tray` / `card:<slot>`。**拖拽钳制（issue #503）**：
  blocks/tray/cards move 落点一律钳到隐形围栏内（对象整体留在围栏内，工作台
  自身拖拽不钳制）；扶正/yaw 步进与拖拽同受场景锁约束，被拒返回 `ok:false +
  reason`（HTTP 200 结构化载荷，不抛 500），吸盘按钮是机械臂操作不受场景锁限制。
  **工具头安装参数调参（issue #469）**：`GET /api/toolhead/mount` 回显当前九参数
  （camera/suction 两节，滑块回显源）+ `POST /api/toolhead/mount`（全量或部分；
  吸盘参数 → `world.rematerialize` 重建引擎场景，相机参数 → 字段直写；
  `MotionExecutor.busy` 时 409 运动中拒调，非法吸盘倾角 422）+ `POST
  /api/toolhead/mount/save`（`save_toolhead_mount` 写回 simulator.yaml，ruamel
  round-trip 保留注释）+ `POST /api/toolhead/mount/reload`（重读文件重置运行态，
  吸盘同样走 rematerialize）。
  **环境光档（#795 双光源模型；原 #747 / #752 PR-2 整档光影模式拆分）**：`GET /api/render/lighting`
  （当前环境档 `{"preset": <id>}`，来自渲染器实例属性）+ `POST /api/render/lighting`
  （`{preset}` 对 CAPTURE 与面板预览两个渲染器同步 `set_lighting`——`capture_renderer`
  由 runner 注入，缺省 None 时只切 renderer；缺字段/非字符串 422、空串 400；未知
  预设 id 不在 Python 校验——预设表唯一数据源在 `scene/lights.js`，出图时由 JS 抛
  SimulatorError；**只动环境光层、不写回 simulator.yaml**，`lighting` 节只作启动初值）。
  腕部光层面板只读：开关唯一源 = DO_00 协议（`on_light_change` 回调切两渲染器
  `set_wrist_light`），面板/API 无写入口。当前环境档按 #457 `scene_locked` 先例由
  app 层附加到面板视图载荷（`lighting` 字段），腕部光开关同样附加（`wrist_light`
  字段，供 3D 观察窗同步），前端轮询后 `applyLighting`/`applyWristLight` 即时同步
  面板场景。
  **镜头畸变（#795）**：`GET /api/camera/distortion`（当前五系数
  `{"k1","k2","p1","p2","k3"}`，来自渲染器实例属性；无畸变能力渲染器各键 null）+
  `POST /api/camera/distortion`（五系数全量，对 CAPTURE 与面板预览两个渲染器同步
  `set_distortion`，下次出图经 CapturePayload.distortion 由 GLSL 后处理生效；缺字段/
  非数值 422；只改运行态不落盘）+ `POST /api/camera/distortion/save`（
  `ProfileStore.merge_into_active` 把五系数写入**激活渲染档案** distortion 节，其余
  节保留；无畸变能力渲染器 409）+ `POST /api/camera/distortion/reload`（从激活档案重读
  系数重置运行态，指针缺失自动补 default、档案损坏 409——写回目标自 simulator.yaml
  迁移至档案，issue #1412）。
  **相机视场角（#1413）**：`GET /api/camera/fov`（当前视场角
  `{"horizontal_fov_deg": 度}`，RenderState 运行态）+ `POST /api/camera/fov`
  （`{horizontal_fov_deg}`，物理变焦语义：只改运行态，下一帧快照 CameraFrame.fx/fy
  按新 FOV 重算直传——WebGL CapturePayload 与 OptiX CameraDesc 双端零改动消费；
  缺字段/非数值 422、越界 40~80° 422）+ `POST /api/camera/fov/save`（
  `ProfileStore.merge_into_active` 写入激活渲染档案 camera 节，其余节保留）+
  `POST /api/camera/fov/reload`（从激活档案重读重置运行态，指针缺失自动补 default、
  旧档案缺键按默认 60° 兼容加载）。焦距不进 simulator.yaml（#1409 裁决）；agent 侧
  `camera_focal_px` 是真机像素解算口径，与仿真视场角的关系见 #1408。
  **通光量（#1414）**：`GET /api/camera/exposure`（当前通光量 `{"exposure": 倍数}`，
  RenderState 运行态）+ `POST /api/camera/exposure`（`{exposure}`，线性域曝光增益：
  只改运行态，下一帧快照 exposure 字段直传 WebGL tone map uniform 与 OptiX
  后处理内核——Neutral 曲线前乘、两链同一语义；缺字段/非数值 422、越界 0.25~4.0
  422）+ `POST /api/camera/exposure/save`（`ProfileStore.merge_into_active` 写入
  激活渲染档案 camera 节，其余节保留）+ `POST /api/camera/exposure/reload`（从激活
  档案重读重置运行态，指针缺失自动补 default、旧档案缺键/空映射按默认 1.0 兼容
  加载）。不做自动曝光模拟（design/12 §5 修订口径）。
- `web/routes/` — 路由子包（issue #868）：app.py 单工厂拆出的 7 域路由，每域一个
  `register_xxx_routes(router, ctx)`（ctx = app.py 组合根构造的 `PanelContext`）；
  端点归属：`scene.py`（视图/画面/裁判拖拽/随机重置/任务卡/场景锁，14 端点）、
  `layouts.py`（布局存档，4 端点）、`render.py`（环境光档/表面材质/镜头畸变/相机视场角/通光量/OptiX 档位/托盘框线线宽/方块高度，28 端点），
  `panel.py`（吸盘按钮/扶正/yaw 步进，5 端点）、`arm.py`（机械臂点动/直达，2 端点）、
  `mount.py`（工具头安装参数，4 端点）、`profiles.py`（设备档案：列表/保存/载入/
  删除，4 端点，issue #1411）；HTTP 面与拆分前一字不差（既有测试零改动）。
- `static/index.html` / `static/app.js` — 观察窗（轨道视角）、腕部相机画面
  （img 轮询 `/api/frame.jpeg`）、裁判拖拽（raycast 到桌面平面，pointerup
  时 POST 写世界）、随机/重置/锁定/任务卡上传控件、状态栏（法兰位姿 RPY、
  吸盘持有、灯光、工作台锁定、场景锁定）。**环境光档下拉（#795 双光源模型）**：
  环境档下拉选项从 `Object.keys(scene/lights.js 的 LIGHTING_PRESETS)` 构建
  （唯一数据源，不硬编码第二份清单），切换即 POST `/api/render/lighting` 并立即
  `applyLighting` 面板场景；轮询带回视图载荷 `lighting`/`wrist_light` 字段变化时
  同样同步（与出图页共用 lights.js 预设参数；腕部光只读，由 DO_00 协议独占）。**机械臂控制区（issue #457）**：
  12 个点动按钮（X±/Y±/Z±/RX±/RY±/RZ±，一次点击走一步）+ 速度挡位（五挡默认
  MEDIUM）+ 平移/旋转步长选择（平移 0.1/0.5/1/2/5/10 mm、旋转 0.1/0.5/1/2/5°，
  默认 0.5）+ 目标位姿直达表单（mm/°，读取当前/执行，固定 FAST 挡）+ 场景锁定
  键。**工具头安装参数区（issue #469）**：九参数滑块 + 数值输入（相机五参 + 吸盘
  四参，按 simulator.yaml 分组）；滑块给宽松范围（不预设硬边界），数值输入可超出
  滑块范围，非法值由服务端 SuctionSpring 校验经 409/422 透出显示；滑块松手/数值
  回车即调参生效（相机直写 + 吸盘 rematerialize，即时生效不落盘），「保存到
  simulator.yaml」/「重置为文件值」按钮显式持久化与回读。**镜头畸变调参区（issue
  #795）**：五数值输入（k1/k2/p1/p2/k3，逐参数注释见 panel_logic.js
`DISTORTION_PARAMS`，纯数值无硬边界）实时调畸变（POST `/api/camera/distortion`，
改动即生效、不落盘），「保存到设备档案」/「重置为档案值」按钮显式持久化与回读
（save/reload 端点，写回激活渲染档案 #1412）。**相机视场角区（#1413）**：单数值
输入（度，范围/步进/默认见 panel_logic.js `CAMERA_FOV_UI`，40~80°）实时调视场角
（POST `/api/camera/fov`，改动即生效、不落盘），「保存到设备档案」/「重置为档案
值」按钮显式持久化与回读（save/reload 端点，写回激活渲染档案 camera 节；出图视场
随动——物理变焦语义）。**通光量区（#1414）**：单数值输入（倍数，范围/步进/默认见
panel_logic.js `EXPOSURE_UI`，0.25~4.0）实时调通光量（POST `/api/camera/exposure`，
改动即生效、不落盘），「保存到设备档案」/「重置为档案值」按钮显式持久化与回读
（save/reload 端点，写回激活渲染档案 camera 节；tone mapping 曲线前乘、双端同一
语义）。同样「托盘框线」区（#1350）与
「OptiX 渲染档」区的保存/重置文案同步为档案口径（#1412；OptiX 档位本身仍写回
simulator.yaml `render.optix.profile`）。**方块高度区（#1422）**：逐块数值输入
（毫米，范围/步进/默认见 panel_logic.js `BLOCK_HEIGHT_UI`，10~60mm；输入行按
GET `/api/blocks/height` 的世界块序动态建，不硬编码颜色清单）实时调单块高度
（POST `/api/blocks/height` `{color, height}`，改动即生效、不落盘——世界写端点：
物理碰撞体与双端渲染随高度重建引擎场景，运动中/持有中 409、未知颜色 404、越界
422），「保存到设备档案」/「重置为档案值」按钮显式持久化与回读（save/reload
端点，写回激活渲染档案 blocks 节 `{color: {height}}`；缺键/缺色 = 默认布局差异化
高度）。**OptiX 渲染档区（#961 / ADR 0025 决策 8）**：
原生 select 四档下拉 + 【应用】【保存】【重置】三命令（独立按操作回读
GET/POST `/api/render/optix-profile`，不进 10Hz panel view 轮询）——「应用」只改
运行态（候选 renderer prepare 就绪后帧边界换入，失败保留旧档），「保存」写
simulator.yaml `render.optix.profile`，「重置」读文件值走同一热切路径；非 OptiX
后端控件禁用（backend 运行期固定），切换期间禁用全部控件并显示状态，失败重新
GET 权威状态；中文 label 纯逻辑在 panel_logic.js `OPTIX_PROFILE_LABELS` 等
（full_resolution 固定「全分辨率」，node 单测覆盖）。**设备档案区（issue #1411）**：
档案名输入 + 保存 + 下拉选择 + 载入/删除（位置在「布局存档」之前）——保存当前
运行态（镜头畸变/托盘框线线宽/相机视场角/通光量/表面材质 + **方块高度 blocks 节
（#1422，从世界当前值读）**六节）为命名档案
（POST `/api/profiles/save`，同名覆盖六节保留其余节、成功写激活指针），载入
（`/api/profiles/load`）切换 RenderState 五节 + **尾部把 blocks 节应用到世界
（世界写——运动中 409、持有拒绝 ok:false，与 /api/blocks/height 同款前置）**并写
激活指针（未知名 404、损坏
ok:false + 原因），删除（`/api/profiles/delete`）清档案与激活指针；列表
`/api/profiles` 返回 `{names, active}`，active 指向的档案标注「当前」。载入后经
现有同步链路刷新面板（pollView 同步场景/材质 + render_controls 的
fetchDistortion/fetchCameraFov/fetchExposure/fetchTrayLineWidth/fetchBlockHeights
回读畸变/视场角/通光量/线宽/逐块高度输入），下次启动 runner 自动恢复激活档案
（issue #1410）；渲染域畸变/
线宽/视场角/通光量的 save/reload 端点（#1412/#1413/#1414）改写**激活档案**——与
档案区选择器是同一持久层（经 `ctx.profile_store` 读写）。**点选 + 姿态人工干预
  （issue #503）**：3D 观察窗单击方块/托盘板/任务卡（拖拽阈值内视为点选，位移 >
  阈值才走拖拽）选中对象，侧栏"选中对象"面板显示对象名，方块可【扶正】/【全部
  扶正】（【全部扶正】为一键把所有方块原地立正的全局操作，不依赖选中态；持有中
  由后端拒绝并提示 reason），方块/托盘/任务卡可 ±5/±45° yaw 步进（POST
  `/api/panel/right_block` /
  `/api/panel/right_all_blocks` / `/api/panel/rotate_yaw`，ok:false 时面板提示
  原因）；场景锁定时扶正/yaw 按钮禁用（与拖拽同一锁定态）。**吸盘按钮 + 工作音
  （issue #503）**：机械臂控制区新增【吸取】【释放】按钮（POST
  `/api/panel/grip` / `/api/panel/release`，机械臂操作不受场景锁约束），失败时
  面板提示；吸盘工作音用 WebAudio 程序合成（白噪声→带通 + 低频振荡调制，零素材
  文件，音量克制），以面板视图 `toolhead.holding` 为唯一真源决定播/停（TCP 协议
  侧抓放经视图轮询同样触发），AudioContext 在首次任意 pointerdown 时经一次性监听
  resume 满足自动播放策略。**拖拽钳制前端镜像（issue #503）**：拖拽过程/松手前把
  预览中心钳到隐形围栏内（工作台局部系每轴钳制，尺寸读视图 geometry），服务端为
  权威、前端做即时镜像避免"拖出去又弹回来"的跳变。**方块组形态（issue #503）**：
  方块 = 组（白色哑光本体 Box 单材质 + 局部 +Z 彩色贴纸面片，抬 0.1mm 防 z-fighting）——
  彩色面仍绑定局部 +Z 物理面（翻转随体转向、朝上为白色本体），与真机白坯 + 顶面贴面
  形态一致；拖拽语义 `userData.drag` 挂组，raycast 递归命中子网格（本体/贴纸）后向上
  归一到组，摆位/高亮一律作用在组上。
  **相机画面 + 状态栏钉顶（issue #503）**：右侧栏顶部 sticky 容器（沿用侧栏底色
  不透明背景 + z-index）钉住腕部相机与状态栏，下方控制区滚动时从底下滑过。
  前端是**纯渲染 + 事件
  回传**：渲染直接消费视图 pose3d/geometry（基系 3D
  位姿含真实 z 与翻倒四元数），不再自建平行世界模型（z 启发式/几何常量表/坐标
  换算已删除），拖拽提交仍用局部系 x/y/yaw（POST 载荷不变）。上述交互实现分件在
  `static/controllers/`（issue #872，见 panel_logic.js 条目后的控制器分区说明）。
- `static/panel_logic.js` — **面板纯逻辑模块（issue #487 + #457）**：不依赖
  three.js/DOM，node 单测覆盖。拖拽部分——抓取偏移（对象中心跟随鼠标，不吸附，
  #441）、拖拽会话（pointermove 不得把 z 置 0，#443 回归核心）、松手提交换算
  submitLocal（基系点 + 工作台位姿 → 局部系 x/y）、冻结/epoch 作废判定（#437）。
  机械臂控制/场景锁部分——步长选择（`jogStepFor`：平移轴用平移步长、旋转轴用
  旋转步长）、请求载荷组装（`jogRequest`/`gotoRequest`：mm/° → 服务端 REST 载荷）、
  拖拽允许判定（`canDrag`：场景锁 = 总闸，workbench.locked 只锁工作台）。
  工具头安装参数调参部分（issue #469）——参数分组（`MOUNT_GROUPS`：camera 六参 /
  suction 四参 + 滑块宽松范围，不预设硬边界）、载荷组装（`mountRequest`：平铺值 →
  POST 请求体，缺省全量两节 / 按变更分组只发对应节——#1106 相机直写与吸盘重建
  分治前端侧）、回显铺平（`flattenMountResponse`：GET 响应 → 平铺值）。
  环境光档部分（issue #795 双光源模型；原 #752 PR-2）——预设下拉选项映射
  （`lightingOptions`：选项集合
  由调用方从 `scene/lights.js` LIGHTING_PRESETS 键传入（唯一数据源）、label 文案
  `LIGHTING_LABELS` 覆盖/缺省回落键名，不硬编码第二份清单）、切换请求载荷
  （`lightingRequest`：{preset: 预设键}）。
  镜头畸变调参部分（issue #795）——五系数定义表 `DISTORTION_PARAMS`（键/标签/逐参数
  注释，纯数值无硬边界）、调参请求载荷（`distortionRequest`：五系数全量 POST 契约）、
  回显铺平（`flattenDistortionResponse`：GET 响应 → 平铺值，null 透传判定）。
  点选 + 钳制 + 吸盘音部分（issue #503）——拖拽钳制前端镜像（`clampToFence` 与服务端
  `SimWorld.clamp_point_to_fence` 同语义的每轴钳制、`dragHalfSize` 按 kind 读视图
  geometry 取半尺寸（方块半边长经第 3 参 blockEdge 由调用方按被拖块从 view.blocks[].edge
  传入，#1421 per-block——六色 0.03/青粉棕 0.028）、`clampDragPreview` 基系→局部系钳制→换回基系 + `tableToBase`
  逆变换，工作台不钳制）、点选按钮可用性矩阵（`selectionActions`：方块→扶正+yaw、
  托盘/任务卡→仅 yaw、无选中→仅全部扶正可用、场景锁→全禁）、rotate_yaw 载荷组装（`rotateYawRequest`
  target = block:&lt;color&gt; / tray / card:&lt;slot&gt;）、吸盘工作音播停判定
  （`shouldRunSuctionPump`：holding 非空开播、为空停播，唯一真源）。事件监听 →
  调纯逻辑 → 摆 three 对象的接线在 `static/controllers/`（issue #872），app.js 只做
  启动装配。行为防护由 node 单测承担（见下）。
- `static/panel_state.js` + `static/controllers/` — 面板控制器分区（issue #872）：app.js
  收窄为启动装配（构建 scene → 建 PanelState → 逐件 `init(state, deps)` → 启动两轮询
  间隔 → animate），交互逻辑按注释分区拆至 `static/controllers/`（每件 `export function
  init(state, deps)`，deps 传 scene 与跨控制器回调，不新增全局变量）：`observers.js`
  （轮询 + 视图 → 面板 UI 更新：applyView 含环境光档/腕部光/材质同步 + 状态栏 + 场景锁
  回写 + 泵音播停 + gripBtn 变色 + postJson/postView 共享件）、`drag_select.js`（裁判
  拖拽 + 点选 + 选择面板 + 随机/重置/任务卡上传 + 锁定键）、`arm_panel.js`（机械臂点动/
  直达/读位姿）、`mount_panel.js`（工具头安装参数调参）、`render_controls.js`（灯光/材质
  下拉 change + 镜头畸变调参）、`panel_actions.js`（吸盘/扶正/yaw 步进 + 面板消息）、
  `layout_panel.js`（布局存档）、`profile_panel.js`（设备档案：新建/切换/保存/删除，
  issue #1411）。共享轮询状态 `latestView`/`currentLighting`/
  `currentWristLight`/`currentMaterials` 收敛至 `static/panel_state.js` 的
  `createPanelState()`（各控制器读写同一实例）；拖拽冻结/epoch、点选、调参状态
  （mountValues/distortionValues）等留在各自控制器模块内。

## 机械臂控制与场景锁（issue #457）

- 机械臂控制三形态：**点动**（12 按钮 + 挡位/步长，一次点击走一步，相对当前法兰；
  旋转为 ROTATE_REL 同口径——RPY 增量 Z-Y-X 序叠加当前姿态）、**目标位姿直达**
  （XYZ mm + RX/RY/RZ ° 全量输入，固定 FAST 挡，RPY→四元数用 `rpy_to_quaternion`）、
  鼠标拖拽（本票只定义代码接缝，拖拽手势 UI 留后续票）。运动中再发命令经执行器
  串行锁排队（与 TCP 通道同语义）；运动中反馈由视图轮询（10Hz）里法兰位姿实时
  变化承担。
- **场景锁定键**：服务端会话态锁（面板 app 内存，重启回默认不锁）。锁定后拖拽
  类端点与场景级重摆端点（一键随机/场景重置/载入布局）返 409、机械臂端点不受限
  （锁场景不锁臂）；前端按锁定态禁用拖拽（canDrag 拒绝 + 观察窗置灰叠加提示），
  一键随机/场景重置被拒时控制台记录。与既有 workbench.locked 两级叠加（场景锁 =
  总闸，workbench.locked 语义不变）。锁状态经面板视图载荷 `scene_locked` 与
  `GET /api/scene/lock` 双通道可读。

## 前端纯逻辑测试（node，无需 npm）

前端交互里不依赖 three.js 的纯逻辑集中在 `static/panel_logic.js`，用 node 内置
test runner 单测覆盖（仓库无 npm 依赖，node v24 可用即可）：

```bash
# 仓库根目录运行
node --test "tests/simulator/panel_js/*.test.mjs"
```

- 测试目录 `tests/simulator/panel_js/`（pytest 不收集 .mjs，与 `uv run pytest
  tests/simulator/` 互不干扰）。测试文件直接 import `panel_logic.js`；`static/
  package.json` 声明 `"type": "module"`，使 node 按 ES module 解析该 .js 文件。
- 用例覆盖（issue #487）：#443 回归（pointerdown→move×N→up 序列断言被拖对象 z
  全程 = 初始 z）、抓取偏移语义（中心不吸附鼠标、多次 move 不漂移）、submitLocal
  换算（含工作台 yaw ≠ 0，与 SimWorld.base_to_table 一致）、冻结/epoch 作废语义。
  issue #457 新增 `panel_arm.test.mjs`：步长选择（平移/旋转）、点动/直达请求载荷
  组装（mm/° → REST 契约）、场景锁拖拽允许判定（canDrag 三级态）。
  issue #469 新增 `panel_mount.test.mjs`：参数分组（camera/suction 两节共九参 + 滑块
  宽松范围）、载荷组装（平铺值 → POST 请求体，字符串数值化）、回显铺平（GET 响应
  → 平铺值，与 mountRequest 互逆）。
  issue #503 新增 `panel_ux.test.mjs`：拖拽钳制（界内不动/界外钳边/四类对象半尺寸、
  工作台不钳制、yaw≠0 旋转后仍钳到围栏边、z 保持）、点选按钮可用性矩阵（方块→扶正
  +yaw、托盘/任务卡→仅 yaw、无选中→仅全部扶正可用、场景锁→全禁）、rotate_yaw 载荷组装（block/tray/
  card target 契约 + 未知类型抛错）、吸盘工作音播停判定（holding 非空开播/为空停播）。
  issue #752 新增 `scene_math.test.mjs`：`scene/camera_math.js` 纯逻辑（投影矩阵由
  fx/fy/cx/cy/近远面组装、NDC↔像素换算与针孔公式一致、视锥边由内参反推、近/远裁剪
  面 z_ndc 映射）。
  issue #752 PR-2 新增 `lighting.test.mjs`：环境光档纯逻辑（`lightingOptions` 预设
  键 → 下拉选项、无 label 文案回落键名、`lightingRequest` 载荷契约）。
  issue #795 新增 `distortion.test.mjs`：镜头畸变调参纯逻辑（`DISTORTION_PARAMS`
  五系数定义表、`distortionRequest` 五系数全量载荷契约、`flattenDistortionResponse`
  回显铺平 + null 透传）。
- **真浏览器验证不交仓库自动化**（three.js/raycast/DOM 不在此纯逻辑内）：由用户
  按 issue #487 的浏览器手动验证清单执行（当前可验：拖拽方块全程贴台不沉 #443、
  拖拽托盘/任务卡/工作台、锁定开关、随机/重置、任务卡上传）。issue #457 后追加：
  12 个点动按钮走一步、挡位/步长切换、直达表单读取当前/执行（固定 FAST）、
  场景锁定键（拖拽置灰禁拖、机械臂仍可控制）。issue #469 后追加：工具头安装参数
  滑块拖动/数值输入即调参生效（3D 工具头几何与腕部相机图随新参数出图）、保存到
  simulator.yaml（文件注释保留）、重置为文件值（滑块回读）、运动中调参被拒提示
  （409）与非法值提示（422）。
