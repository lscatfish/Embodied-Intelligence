# 仿真器双光源模型 + 畸变 GLSL 后处理（issue #795）

日期：2026-08-23。分支 `feat/795-dual-light-distortion`。issue #737 §7 裁决落地：
把仿真器「整档光影模式」拆成双光源模型（环境光层 × 腕部光层，正交两层），并落地
畸变 GLSL 后处理。wayfinder 地图 #737 裁决 / 母票 #752 之后的演进，详见
`docs/design/12-simulator-realistic-rendering.md`。

## 新增/变更的功能点

1. **双光源模型**：光照 = 环境光层 × 腕部光层，正交两层。
   - 环境光层 = `lights.js` `LIGHTING_PRESETS` 三档（default 标准顶光 / dim 压暗 /
     ambient_only 残余环境光）——原 `lights_off` 档参数语义改造为环境光设计，
     preset id `lights_off` 已不存在；面板下拉 / POST `/api/render/lighting` /
     `simulator.yaml` `lighting:` 节切换，只动环境层、不写回 yaml；
   - 腕部光层 = 聚光灯挂工具头相机盒（`lights.js` `WRIST_LIGHT` 参数唯一数据源，
     `attachWristLight` 实体首帧挂载，出图页初始默认关）；开/关唯一源 = DO_00 协议
     命令（`LIGHT_ON`/`LIGHT_OFF` 经 `robot_server` 的 `on_light_change` 回调 →
     runner 闭包对 CAPTURE + 面板预览两渲染器 `set_wrist_light`）；面板/API 无写入口
     只读（视图载荷 `wrist_light` 字段同步 3D 观察窗，状态栏灯光行反映
     `toolhead.light_on`）；
   - 启动语义：环境档 = yaml 原样；腕部光初值 = `world.toolhead.light_on`（默认
     true）。旧「启动一次性对齐」`runner.align_lighting_with_light_on` 与
     `_LIGHT_ON_PRESET`/`_LIGHT_OFF_PRESET` 常量已退役删除，不再存在矛盾态；
   - 反向不打通：面板/API 切环境档不回写 `light_on`。
2. **畸变 GLSL 后处理**：`WebGLRenderer` 构造不再拒绝非零畸变（旧「构造抛
   SimulatorError」已删）；新模块 `src/simulator/web/static/scene/distortion.js`
   （全屏 shader 按 OpenCV 五系数 (k1,k2,p1,p2,k3) 反向不动点迭代逐像素扭曲采样，
   与 `render/camera.py` `project_camera` 同一数学模型，webgl 语义测试对拍）；
   零畸变走直通路径零开销。`CapturePayload` 新增 `distortion` 字段（每次出图全量
   直传）；`WebGLRenderer` 新增 `distortion` property / `set_distortion`（非 5 元素
   抛 SimulatorError）；`SceneRenderer` 基类新增 `distortion`/`set_distortion`
   默认空实现。
3. **面板「镜头畸变」调参区**（`index.html` `#distortionPanel`，纯数值输入 + 逐参数
   注释 `panel_logic.js` `DISTORTION_PARAMS`，改动即 POST 生效）四端点：
   `GET /api/camera/distortion`（回显，无畸变能力渲染器各键 null）、
   `POST /api/camera/distortion`（五系数全量，缺字段/非数值 422，对两渲染器同步）、
   `POST /api/camera/distortion/save`（`save_camera_distortion` 写回 simulator.yaml
   camera 节五键，ruamel round-trip 保留注释/其他键；无畸变能力渲染器 409）、
   `POST /api/camera/distortion/reload`（从文件重读重置运行态）。`mount.py` 新增
   `save_camera_distortion`（与 `save_toolhead_mount` 各管各的键）。
4. **CapturePayload 另新增 `wrist_light` 字段**（None = 出图页保持当前）；
   `SceneRenderer` 基类新增 `wrist_light`/`set_wrist_light` 默认空实现；
   `LightingRecordingRenderer` 替身同步扩展。
5. **§7 裁决**：机械臂/围栏入渲染裁不做（落档设计文档）——真机拍照在静止观察位、
   臂体在腕部相机视野外，无臂遮挡语义；围栏物理隐形不进相机视野，观感无收益。

## 设计文档同步

- `docs/design/12-simulator-realistic-rendering.md`：§2.3 畸变边界（GLSL 后处理落地、
  ClampToEdge 拉边可接受边界）、§3 全章重写双光源（3.2 环境光层三档 / 3.3 腕部光层
  / 3.4 阴影 / 3.5 驱动链路 / 3.6 环境光源挂基系根组）、§6 测试策略（双光源两层亮度
  + 畸变对拍）、§7 裁决落档（畸变已落地 / 机械臂·围栏入渲染裁不做）。

## 测试结果

- `uv run pytest tests/ -v`：全量 **1994 passed / 16 skipped**（16 个 skipif 为既有
  登记守卫，webgl_available 门控）。
- WebGL 真实出图语义测试 **15/15**：含双光源两层亮度（`ambient_only` 显著暗于
  `default` + 残余环境光下腕部光开/关亮度差并锁正交性）、畸变对拍（`set_distortion`
  后出图与 `VirtualCamera.project_camera` 逐像素对拍）。
- `node --test tests/simulator/panel_js/`：**76/76**（含新增 `distortion.test.mjs`）。
- `uv run ruff check src/ tests/` 与 `uv run ruff format --check`：全绿。

## 遗留问题 / 下一步

- 腕部光强度/角度/色温待 #745 真机基准照片（光源开/关 × 材质矩阵）到位后按 #743
  口径复核（设计文档 §3.3 已注明）；
- 畸变边角 ClampToEdge 拉边为已知可接受边界（真机畸变照片的边角内容本就来自更大
  视场，仿真复现不了）。
