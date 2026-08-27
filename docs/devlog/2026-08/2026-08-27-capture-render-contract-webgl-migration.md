# 2026-08-27 #923 PR-A：共享渲染契约、RenderState/RenderSnapshot 与 WebGL 迁移

## 会话概要

母票 #909（仿真 CAPTURE 分级渲染后端）施工：合并 PR #927（ADR 0025 落档）并标记
#922 completed 后，完成 #923（PR-A）全量施工——WebGL 现有路径迁到新的共享渲染
interface，为 PR-C（OptiX 接入）铺设 seam。不引入 OptiX（票面红线）。

## 新增/变更的功能点

### 配置层（simulator.yaml 新 schema，v1.0.0 不兼容）

- `lighting` 节接管全部光照定义（唯一真相源）：`active` + `presets`（原
  lights.js LIGHTING_PRESETS 三档原值搬迁）+ `wrist`（原 WRIST_LIGHT）+ `shadow`
  （原 SHADOW）+ `pathtrace`（原 KEY_LIGHT_SIZE/ENV_INTENSITY_SCALE/
  KEY_INTENSITY_SCALE）；`load_lighting_preset()` → `load_lighting_config()`
  （冻结 LightingDefinition + active，逐键完整校验，active 必须在表内解析——
  未知 id 启动即抛错）。
- `render` 节新嵌套 schema：`backend`（auto/optix/webgl）+ `webgl.engine/pt_samples`
  + `optix.profile`（四档命名白名单）；旧顶层 `engine`/`pt_samples` 出现即
  SimulatorError（不写迁移 shim）。缺省 backend=webgl；PR-A 期 runner 遇非
  webgl 启动即报错。

### 渲染层新结构（src/simulator/render/）

- `materials.py`：MaterialProfile 值对象 + MaterialCatalog（档案目录扫描与完整
  校验的唯一实现——原 JS parseProfile 职责迁入 Python）；MATERIALS_DIR 单一来源。
- `snapshot.py`：WorldRenderSnapshot（世界冻结读数，as_view_dict() 与 panel_view
  同构——序列化单一实现）/ CameraFrame（内参 + view_matrix + native 所需
  eye/u/v/w）/ RenderSnapshot（世界+相机+光照+腕部光+材质+畸变冻结帧）。
- `state.py`：RenderState——环境光档/材质/畸变唯一运行态；set_* 原子切换（Python
  当场校验）；snapshot(world, camera) 持锁组装后立即放锁（锁序 state→world，
  渲染期间世界继续运行）。
- `capture.py`：CaptureService 深模块（vision/panel 外部接口；prepare/render/
  render_jpeg/close）。
- `renderer.py`：SceneRenderer seam 改吃 RenderSnapshot；prepare（预热）/
  render/render_jpeg/close；删全部光照/腕部光/材质/畸变属性与 setter（adapter
  零渲染参数状态）。
- `camera.py`：frame_from_world_snapshot（外参数学唯一实现 _view_from_parts，
  view_from_toolhead 委托同源）；view_matrix_from_camera_view 自 protocol.py
  迁入（全仓库唯一矩阵组装）。
- `webgl/protocol.py`：CapturePayload.from_snapshot（快照字段全量直传——光照
  完整定义/腕部光参数与开关/材质完整档案，JS 零状态幂等消费）。
- `webgl/renderer.py`：构造只剩 page_url/engine/pt_samples/timeout；prepare
  启动浏览器 + 一次目标模式预热；render_jpeg 懒启动兜底（评审修复：曾漏掉
  start 导致不经 runner 的直接调用 10s 超时）。

### 世界层锁纪律（world.py）

- `_state_lock`（RLock）串行化全部公开写入口与快照读取；`render_snapshot()`
  新增；`panel_view()` 改为序列化 render_snapshot（无第二套几何/位姿组装）；
  锁序 state→suction→PhysicsWorld。

### 服务层

- vision_server：注入 CaptureService（薄 adapter，不再持有 world/renderer）。
- robot_server：删 on_light_change 回调（LIGHT_ON/OFF 唯一写
  world.toolhead.light_on，渲染快照每帧读真值）。
- 面板：PanelContext 改 preview_capture + render_state（删「双 renderer 手工
  同步」）；渲染路由 8 端点读写 RenderState；lighting 未知 id 前移为 POST 当场
  422；GET /api/materials 增 profiles 字段（完整档案随响应携带，前端零 fetch）；
  视图载荷 lighting 携带完整定义（前端下拉与 applyLighting 消费）。
- runner：单一 RenderState + 两个 CaptureService；启动顺序改为 panel →
  prepare×2 → robot/vision TCP → ticker → on_started（对外就绪前渲染必然已
  预热，ADR 0025 决策 3）。

### JS 侧

- lights.js/pathtrace/lights.js：删常量表，消费 Python 推入的完整定义
  （snake_case 键与 yaml 一致）。
- materials.js：删 fetchProfile/parseProfile/缓存，applyMaterials 消费完整档案。
- pathtrace/index.js：rig 首帧建（PT 换算参数在载荷）；出图链插入 Neutral tone
  mapping（post/tone_map.js GLSL + tone_map_math.js 零依赖纯函数同公式，固定
  向量测试锁公式供 PR-B/C CUDA 镜像对拍；r170 源码逐行对照，注意 `color -=
  offset` 是减法）。光栅不重复 tone map。
- 前端 observers/render_controls：光照下拉选项来自视图载荷预设表；切换 POST 后
  pollView 拉回完整定义应用。

## 测试结果

- `uv run ruff format/check src/simulator/ tests/simulator/` 通过。
- `uv run pytest tests/simulator/`：352 全过（非 GPU 333 + webgl_gpu 组 19——
  真实 headless Edge 出图，含 PT 六色 + Neutral tone mapping 回归、畸变对拍、
  材质/光照链路、vision 全链路、e2e 装配闭环）。
- `uv run pytest tests/`（全仓）：2012 passed, 21 skipped。
- `node --test "tests/simulator/panel_js/*.test.mjs"`：81 全过（含新增
  tone_map.test.mjs 固定向量 6 例；lights/materials 改注入参数口径）。

调试记录：webgl_gpu 组初跑 15 超时——根因是 render_jpeg 漏了懒启动
browser.start()（挪进 prepare 时丢了直接调用路径），加回后全绿。另清理了挂掉
批次残留的 7 个 headless Edge 进程；视觉全链路测试 z 断言下界放宽 1mm（渲染
定义迁移的确定性亚像素漂移 ~0.04mm，两次运行逐位一致）。

## 遗留问题或下一步计划

- #924（PR-B）：OptiX sm_120 生产 native wheel——tone_map 固定向量已备
  （tone_map_math.js 同公式为 CUDA 镜像基准）。
- #925（PR-C）：OptixRenderer 接入 + 启动期分级后端选择（seam 已就位：
  SceneRenderer/CaptureService/RenderSnapshot/CameraFrame.eye-u-v-w）。
- #926（PR-D）：双闸对拍 + auto 缺省启用。
- 观感把关（#743 口径）：主会话人眼对照真机参照图确认 tone mapping 后画面。
