# 仿真器拟真渲染设计（WebGL 统一 / 双光源模型 / 材质体系 / 路径追踪引擎）

> 决策来源：wayfinder 地图 #737（研究 #738/#739，裁决 #741/#742/#743/#747），实施母票 #752（四分期）；后续演进 #795（双光源模型 + 畸变 GLSL 后处理，2026-08-23 grilling 裁决）。
> **2026-08-24 大演进：路径追踪出图引擎（§8）**——用户目标「渲染与真实世界分不清楚真假」，引入 three-gpu-pathtracer（WebGL2 蒙特卡洛路径追踪）作为 CAPTURE 默认引擎；面积光连续软阴影 + IBL 环境 + 程序纹理 + 镜头收尾 pass。本文是这套渲染体系的**设计思想全集**——面向后续维护者，记录的不只是"做了什么"，更是"为什么这样做、调参怎么调、坑在哪里"。

## 1. 目标与验收口径

让仿真 CAPTURE 出图与 3D 观察窗在光照、阴影、材质上逼近真实世界，服务于两个目的：视觉算法在仿真里面对接近真实的光照条件（sim-to-real），以及人眼看面板/出图时的真实感。

验收口径（#743 用户裁决）：**纯人工人眼对比**，不搞像素级/数值指标——同布局下仿真图与真机参照图（反伽马还原版）并排，"按真实世界渲染、看到什么是什么"。首次验收在 PR 合入前做，材质/光影大改时复验。**默认场景保持「好识别」**（六色对准视觉检测色域，webgl 语义测试锁定），拟真是可切换项，不允许以拟真为名把默认场景调到检测色域外。

## 2. 架构：WebGL 统一（#741）

### 2.1 为什么是 WebGL 而不是原生 C++

#739 实测（RTX 5060 Laptop）：three.js 渲染 3072×2048 PBR+阴影全管线 5.8ms（瓶颈在像素回读与 PNG 编码，不在光栅化），比旧 numpy 软渲染（~430ms）快约两个数量级；headless Edge 默认经 ANGLE/D3D11 走独显。three.js 已 vendored 在仓库（**r185**，2026-08-24 自 r170 升级——路径追踪库 three-gpu-pathtracer 0.0.24 要求 three ≥0.180；同批 vendor three-mesh-bvh 0.9.14 与 examples 的 Pass.js，获取方式见 `web/README.md`）、零新增构建链，符合「能抄就抄」原则。原生 C++（Filament+pybind11）的完整选型评估存档在 `docs/research/2026-08-22-原生GPU渲染选型.md`。后续演进：原生路线以 **OptiX/CUDA sidecar wheel** 形式落地为 CAPTURE 第二后端（`native/`，#924/#925，ADR 0025）——`backend: auto` 分级链首选 OptiX、WebGL pathtrace/raster 依次兜底（§8.1），两后端共享同一份快照与程序纹理字节。

### 2.2 形态

- 渲染唯一实现 = `src/simulator/web/static/scene/` three.js 场景模块，**双宿主共用**：面板页（index.html/app.js，交互观察窗）与出图页（capture.html/capture.js，常驻 headless Edge 加载，暴露 `window.__ready`/`window.__capture`）。
- Python 侧 `render/webgl/` 三层：`renderer.py`（WebGLRenderer，SceneRenderer 实现）、`browser.py`（HeadlessBrowser，playwright sync API 专属工作线程持有——**同步 playwright 与 asyncio 事件循环不能同线程**）、`protocol.py`（CapturePayload，Python↔JS 契约单一来源）。
- `SceneRenderer` 抽象保留（render/renderer.py）；PinholeRenderer 已删（少兼容：随切换 PR 直接删，不留开关）。
- **投影数学单一来源在 Python `render/camera.py`**：JS 不推导内参/外参，fx/fy/cx/cy 与 view_matrix 由 Python 组装直传。关键推导：camera.py 相机系 +z 沿光轴，three 相机视线沿 -Z，view_matrix 须含绕 x_cam 翻转 π（`R_T = R·diag(1,-1,-1)`，det=+1）；three 渲染会用相机默认 position 重算 matrixWorld，故用 camRig Group 承载（matrixWorldAutoUpdate=false），见 protocol.py 与 scene/index.js 的长注释。

### 2.3 已知边界与坑

- **镜头畸变（#795 已落地）**：非零畸变经出图页 GLSL 后处理 pass 应用（先渲染无畸变离屏图，再按 OpenCV 五系数模型逐像素扭曲采样，`scene/distortion.js`；反向不动点迭代 = `project_camera` 正向模型的逆，同一数学模型两处实现、webgl 语义测试对拍锁定）。全零畸变走直通路径零开销。畸变五系数可在面板「镜头畸变」区实时调参 + 保存写回 `simulator.yaml`（复用 #469 调参模式，逐参数带注释）。畸变 warp 把边缘内容外推后，画面四角采样出界取边缘像素（ClampToEdge 拉边）——真机畸变照片的边角内容本就来自更大视场，仿真复现不了，属可接受边界。
- **事件循环死锁（已踩过两次）**：出图页加载/取任务卡贴图要访问面板 HTTP 服务，若在同一事件循环线程同步调 `render_jpeg` 则面板无法响应、整帧超时。一切调用点必须 `asyncio.to_thread`（vision_server CAPTURE、面板 frame.jpeg、测试/脚手架同此）。
- **headless 浏览器懒启动有互斥锁**（threading.Lock，串行化"检查-启动-等就绪"临界区）；start() 返回即出图页就绪。
- **vendor three.js 已入库**（`web/static/vendor/`，现场无网可跑；2026-08-24 起含 three r185 双件（three.module.min.js + three.core.min.js）、OrbitControls.js、Pass.js、three-gpu-pathtracer 0.0.24、three-mesh-bvh 0.9.14——新增依赖同步 docs/THIRD_PARTY_LICENSES.md）。
- GPU 渲染跨机器不保证逐字节一致：旧「同种子逐字节一致」断言已退役，改语义断言（世界状态不变/色域命中/投影数学单测）。

## 3. 双光源模型（#795；原 #747 整档光影模式拆分）

### 3.1 设计哲学

现场光照 = **两个正交来源**：①外部世界光（现场顶灯/环境亮度，随现场变化、机器不可控）②设备腕部光源（相机旁 LED，真机实训台唯一受机器控制的光源，DO_00 协议开关，赛题任务书「光源」设备）。#747 的「整档光影模式」把两者混在一档里，病根是 `LIGHT_ON`/`LIGHT_OFF` 整档切换会把面板选好的环境档一起冲掉（#795 owner 指出后裁决拆分）。拆分后：环境光层做一组可切换预设吸收现场不确定性（同 #747 哲学），腕部光层只做开/关、由协议独占驱动——**协议为源、渲染为果**（#763 裁决在双层模型下的演进）。

### 3.2 环境光层三档预设

环境光/腕部光/阴影/路径追踪光参数的**唯一真相源 = `simulator.yaml` `lighting:` 节**（#923 / ADR 0025：原 `scene/lights.js` 的 `LIGHTING_PRESETS`/`WRIST_LIGHT` 常量表已退役，参数全部搬进 yaml；`config/mount.py DEFAULT_LIGHTING` 内置回退表与 yaml 逐键同值，#1418——改值两处同改并同步测试锚）。`lights.js` 只消费 Python 推入的完整定义（面板页经视图载荷、出图页经 `CapturePayload.lighting`），不自持参数。**新增现场变体 = 往 yaml `lighting.presets` 表加一档**（并同步内置回退表），不改任何其他代码。

| 档位 | 语义 | 参数依据 |
| --- | --- | --- |
| `default` 标准顶光 | 对标真机顶灯 | 现行参数（yaml）：ambient 0.95 + sun 1.55、position (−0.55, 0.55, 1.8)、target 偏托盘工作区 (−0.2, 0, 0)——反伽马参照图分析定初值（阴影落方块图像左上方），后经真机对照重调 |
| `dim` 压暗档 | 现场遮光/弱光 | 主光 0.45 偏暖 + ambient 0.28，阴影保留 |
| `ambient_only` 残余环境光 | 现场无顶光（夜间/全遮光） | 仅残余环境光 0.15 偏冷，无主光无阴影；颜色勉强可辨。**原 `lights_off` 档参数语义改造而来**（#795：DO_00 关的是腕部光不是环境光——「关灯后漆黑一片」= `ambient_only` 环境档 × 腕部光关 的组合表达） |

### 3.3 腕部光层

聚光灯（SpotLight）参数唯一定义源 = `simulator.yaml` `lighting.wrist`（#923 后 `lights.js` 不再自持参数，`attachWristLight` 消费 Python 推入的定义）：挂**工具头相机盒**，随法兰动、沿相机光轴（相机盒局部 +Z）朝下打；现行参数 = 暖白 0xfff2e0、intensity 0.8、半锥角 1.0 rad 宽锥柔光（对齐真机观察位无可见光斑，0.3m 近距仍罩住工作区）、penumbra 1.0、decay=1.0（#1348：实测工作距离 0.25~0.6m 内真机出图曝光稳定——腕部 LED 带扩散罩属近场扩展源，衰减慢于点源反平方；decay=2 曾在 0.25m 近距照度虚高 ~4 倍致色块洗白。decay 只影响 WebGL 两引擎，OptiX 无对应语义）、独立投影（`castShadow`，1024 阴影图）。**开/关唯一源 = DO_00 协议命令**（`LIGHT_ON`/`LIGHT_OFF`），面板/API 不提供开关写入口（状态栏「灯光」行只读反映 `toolhead.light_on`）。出图页初始默认**关**：未收到显式 `wrist_light` 载荷的出图请求保持关闭（确定性默认值——生产 runner 恒显式下发光态，不携光态的调用方得到「无腕部光」的旧观感基线）。强度/角度/色温由主会话对照真机反伽马基准照片调（#743 口径，#745 照片补拍到位后复核）。

### 3.4 阴影

环境主光：PCFSoft 软阴影常驻启用（切换阴影开关不需要重编译材质，关阴影 = 预设里 `castShadow: false`）；2048 阴影图、正交相机 ±0.9m 罩住工作台；`bias -0.0003 / normalBias 0.005` 防阴影痤疮。腕部光：独立 1024 阴影图（近距聚光，`near 0.05 / far 2.0`）——残余环境光环境下腕部光是唯一主光源时方块阴影仍真实。投影：方块/托盘板/工具头四件；接收：台面/槽色块/任务卡（方块自身也 receiveShadow，翻倒堆叠时自遮挡正确）。

### 3.5 切换链路

**环境光层**：`simulator.yaml` 的 `lighting:` 节给启动初值 → runner 注入两个 WebGLRenderer；`POST /api/render/lighting {preset}` 运行时切换（只动环境层）；面板页经 `/api/panel/view` 载荷 `lighting` 字段轮询跟随。面板/API 切换不写回 yaml（只作启动初值）。

**腕部光层（DO_00 协议联动，#763「协议为源」在双层下的形态）**：`LIGHT_ON`/`LIGHT_OFF` 唯一写 `world.toolhead.light_on`；**#923 起联动机制 = 渲染快照每帧从世界读灯态真值**（渲染器零状态，旧 `on_light_change` 联动回调已删除）——CAPTURE 与面板预览两渲染器每次出图即带最新灯态，无需任何回调接线。**启动初值 = 协议灯态**：腕部光开关无 yaml 入口（参数定义在 `lighting.wrist`，开关仍 DO_00 协议独占），`world.toolhead.light_on` 初值（默认 true，灯开是现场常态，保住「好识别默认场景」红线）直接作腕部光初态——旧「启动一次性对齐」（灯态与 yaml 整档预设矛盾态强制改写）随整档模型退役，环境档与灯态正交后不存在矛盾态。**反向不打通**：面板/API 切环境档不回写 `light_on`（环境档无协议对应物）；面板 reset 把灯态回默认开（`reset_to_default` 还原），下一帧快照即生效。面板 3D 观察窗经视图载荷 `wrist_light` 字段轮询同步。

### 3.6 环境光源挂基系根组

环境光源（含 target）挂在 baseGroup 内、位置用基系坐标：面板页的显示旋转（rotation.x=−π/2）由根组吸收，两宿主同一组数值。不要写成「面板页一套坐标、出图页一套坐标」的宿主分支（PR-1 曾有过这个 hack，PR-2 已消灭）。腕部光挂相机盒（局部坐标），不受此约束。

## 4. 材质体系（#742，PR-3 施工依据）

### 4.1 参数模型 = glTF metallic-roughness

baseColor + metallic + roughness（涂漆面加 clearcoat）。理由：three.js MeshStandardMaterial、Filament、pygfx 原生全是这套参数，材质档案任何引擎零翻译消费（「能抄就抄」）。PR-2 已把全场景材质从 Lambert/Basic 换成 MeshStandardMaterial 作为打底（六色色感保持，webgl 语义测试锁定）。

### 4.2 材质档案

- 独立 JSON 档案目录入库（`simulator_materials/*.json`），`simulator.yaml` 只写**激活材质名**（保持该文件"现场手工调参"单一职责）；`config/mount.py` 白名单登记新节。
- 切换入口 = 面板 UI + 对外 API 双通道（API 面向 Agent 测试脚本回归）。
- 桌面四档：**喷漆钢板**（真机现状：metallic 适中 + 低 roughness 或 clearcoat 表现漆面光泽带——参照图顶部边缘可见）/ **白纸**（metallic 0、roughness 高；注意纸面中央眩光斑，roughness 略降或后处理）/ **反光面**（低 roughness）/ **泡沫板**（#1415：albedo 细颗粒 + 低频粗糙度光泽斑驳）。托盘一档：**A4 纸**（真机托盘面为 A4 打印纸：白、金属度 0、高 roughness 哑光，与白纸桌面档同族参数）。
- **方块侧面按真机改白/浅灰哑光**（现状中灰 0x646464 与真机不符）——物理上方块会翻倒（mujoco 已支持），翻倒后侧面朝上可见，不是"看不见的面"；白色侧面天然保持「翻倒方块视觉检测不到」语义（#503：彩色只在局部 +Z 贴纸面）。
- 不开放切换的表面（托盘槽色块、任务卡底板等）：写死默认哑光参数，不占切换入口。

### 4.3 参数来源与调参流程

文献经验初值 + 对参照照片手调迭代，不上仪器。**参照照片一律用反伽马还原版**（`data/benchmark_photos/degamma/`，处理链路与不确定性见该目录 README——真机原始输出非 gamma，手头照片经数字增强提亮；g=2.2 为标准假定，主参照用指认图 `00_20260801114212066.jpg`，过曝图 `00_20260801113901127.jpg` 不可用）。调参脚手架模式见 `_scratch/tune_lighting.py`（起面板 + WebGLRenderer + `asyncio.to_thread(render_jpeg)`，不入库）。

**分工（用户定）**：光照/材质的视觉参数与观感把关由主会话（AI，有视觉能力）亲自负责——子代理无视觉，只做管线接线；子代理 PR 一律主会话评审后合入。

## 5. 色彩空间口径（#743；2026-08-24 拟真目标下演进）

用户裁决（#743）：渲染**线性直出**、不做任何相机后处理仿真（曝光/白平衡/噪声建模全部砍掉）。实现口径：three.js 默认输出（sRGB）即"正常渲染、看到什么是什么"，不额外加显示变换；真机照片侧经反伽马还原后作为调参基准。验收对比时若肉眼比选，两侧做相同显示变换。此口径如与后续真机对照发现系统性偏差（整体偏亮/偏暗），**只允许在材质/光照参数侧修正，不引入后处理链**。

**2026-08-24 演进（用户「分不清楚真假」目标，明示可不计代码代价）**：#743 的「不引入后处理链」裁决收窄为「**不做曝光/白平衡/风格化调色**」；相机恒有物理特征（镜头暗角、传感器固定模式噪声颗粒）不再视为"后处理链"，由镜头收尾 pass（`scene/post/finish.js`，OptiX 侧为 native 后处理内核同语义）在线性域应用（暗角 = 辐照度乘性衰减的物理效应，角部衰减 12%；颗粒 = 逐像素坐标哈希的确定性固定模式噪声——六色检测色域不受影响量级，webgl 语义测试锁定）。畸变 warp 仍在最后（镜头光学在传感器之前：场景 → 收尾 → 畸变 → 画布）。**同显示变换对比口径澄清**：仿真出图 = 线性→sRGB，真机原始出图 = 线性→gamma 提亮 ≈ sRGB——肉眼比选应对照**原始照片**（tests/embodied_agent/data/pack4_task2/photos/），反伽马还原版（data/benchmark_photos/degamma/）只做线性域参数分析用。

**2026-09 再演进**：收尾链两个参数转正为可调渲染档案项——**通光量 exposure**（#1414：0.25~4.0，Neutral tone mapping 曲线前乘，光栅与 PT 共用同一 `tone_map` pass、OptiX 后处理内核同映射——真机光圈/曝光的手动物理旋钮，默认 1.0）与**出图颗粒 grain**（#1419：默认 0.012 真机实测对齐、范围 0~0.05、0=关闭，逐帧经快照下发 WebGL finish pass 与 OptiX 后处理内核，tone map 后线性域加噪）。两者均落激活渲染档案（`data/sim_profiles/`）camera 节，面板实时调参 + 显式保存，不进 simulator.yaml。

## 6. 测试策略

- 投影/协议数学：纯 Python 单测（test_protocol）+ JS 矩阵组装 node 单测（scene_math），L0 锁定；
- WebGL 语义测试（tests/simulator/render/webgl/）：真实 headless Edge 出图，锁形状/dtype、世界状态不变、六色色域命中、按位姿出图、检测全链路、**双光源两层独立亮度语义**（环境档对比 + 腕部光开关对比，#795）、**畸变 warp 与 project_camera 对拍**（非零畸变出图逐方块像素采样，畸变预测像素命中色域、针孔预测像素不命中，#795）；skipif(webgl_available()) 门控，登记在 tests/AGENTS.md；
- OptiX 语义/性能测试（tests/simulator/render/optix/）：与 WebGL 共用 `render/contract.py` 单点业务契约（色域命中/双光源两层/按位姿出图），另锁四档性能矩阵（红线 mean ≤200ms / P95 ≤220ms）与纹理闸；`pytest.mark.optix_gpu` 与 WebGL GPU 同组串行（`xdist_group("render_gpu")`），importorskip/find_spec 守卫整体跳过；
- 联动验证：历史 e2e 三件（linked_rig_testkit 起渲染）已于 2026-10-01 随 rig 退役；现行黑盒验证（tools/task2_verify，生产双进程）由 sim 自行出图，预热纪律同本决策；
- 协议层（落盘/命名/上限/故障注入）与面板 API（环境档/腕部光/畸变调参端点）：FakeJpegRenderer 及记录型替身（render_testkit，只伪造 I/O），CI 无浏览器也跑；
- 前端纯逻辑：panel_logic.js 的 node 单测（环境档选项映射、畸变参数表/载荷契约等，tests/simulator/panel_js/）；
- 逐字节确定性断言已退役（GPU 跨机不一致），语义断言替代。

## 7. 遗留与迷雾

- ~~畸变非零的 shader 后处理（需要时才做）~~ **#795 已落地**（2026-08-23）：GLSL 后处理 pass（§2.3 首条）+ 面板五参数调参（逐参数注释）+ 保存写回 simulator.yaml；GLSL 与 `project_camera` 同一数学模型，webgl 语义测试逐方块像素采样对拍。
- ~~机械臂/吸盘/围栏是否入渲染~~ **裁决不做**（2026-08-23，#795）：真机拍照在静止观察位、臂体在腕部相机视野外，无臂遮挡语义（docs 中全部"遮挡"均为块/托盘互挡）；仿真 world 无关节状态数据源（MOVEJ/MOVEL 只有末端位姿，ADR 0019 决策 10 臂不建碰撞体）——入渲要先造整条关节数据链，为一个不存在的遮挡场景投入。围栏物理隐形、不进相机视野，观感无收益。吸盘（工具头组：法兰盘/吸盘柱/吸嘴/相机盒）本就已入渲。
- ~~抗锯齿档位与分辨率策略（PR-4）~~ **PR-4 裁决不做**（2026-08-23，#752 评论）：两宿主已 `antialias: true`（WebGL2 MSAA），终验图边缘无可见锯齿；CAPTURE 固定 3072×2048 对齐真机 VM（#640）、VirtualCamera 本已参数化，无低分辨率消费者——档位是投机功能；
- ~~眩光后处理 bloom~~ **裁决不做**：漆面光泽带由材质侧表达（painted_steel clearcoat），终验图无过曝；bloom 属后处理链，与 §5 线性直出裁决冲突；
- 真机基准照片补拍（#745，非阻塞）：光源开/关 × 台面材质矩阵，锁曝光、留原图——到位后按 #743 口径复核调参（含 #795 腕部光强度/角度/色温）。

## 8. 路径追踪出图引擎（2026-08-24，用户目标「分不清楚真假」）

### 8.1 引擎分工与切换

- **CAPTURE 渲染后端三级**（#923/#925，ADR 0025；`simulator.yaml` `render:` 节 `backend` ∈ `auto`/`webgl`/`optix`，`config/mount.py load_render_config` 服务端单一来源）：`optix` = 显式 OptiX（native sidecar wheel，需 optix extra + sm_120 GPU，不可用即报错不降级）；`webgl` = 严格 WebGL（`render.webgl.engine` 指定引擎，不可用启动即报错）；`auto` = **OptiX → WebGL pathtrace → raster 分级降级**（探测到可用档为止，#961 起缺省即 auto）。启动期选择唯一入口 = `render/selection.py select_capture_renderer`；运行期无切换通道（引擎是渲染器构造参数，改 yaml 重启生效；OptiX 渲染档除外——面板经 `CaptureService.replace_renderer` 帧边界热切）。
- **WebGL 后端内部** `render.webgl.engine` ∈ `pathtrace`/`raster`：`pathtrace` 路径追踪（`pt_samples: 16`）= 面积光连续软阴影 + IBL 环境 + 蒙特卡洛累积 + 降噪；`raster` 光栅直出 ~50ms/帧，保留为无 GPU 环境/调试快路径（auto 降级链末档含 SwiftShader 软件渲染）。
- **OptiX 后端渲染档** `render.optix.profile` 四选一（`performance`/`balanced`/`quality`/`full_resolution`，数值唯一事实源在 `simulator_optix.profiles`）：前三档经 NIS 放大到 3072×2048 出图，`full_resolution` 原分辨率直出（auto 首选默认档）。
- **面板预览渲染器恒为光栅**（runner 接线）：frame.jpeg 是交互轮询路径，不吃路径追踪的单帧采样累积与着色器编译耗时；面板 3D 观察窗同理（OrbitControls 交互）。
- WebGL 引擎选择随 `CapturePayload.engine` 直传出图页（协议扩展字段，`engine`/`pt_samples`），出图页 `renderCapture` 按字段分支（scene/index.js）；路径追踪引擎懒建（动态 import——光栅单引擎页面不加载路径追踪依赖链）。

### 8.2 技术形态：three-gpu-pathtracer（WebGL2 计算着色器路径追踪）

不选 WebGPU/RT core（浏览器无 RT core 暴露；headless Edge 的 WebGPU 支持不稳），选 three-gpu-pathtracer 0.0.24（MIT，three-mesh-bvh 加速 BVH，WebGL2 fragment shader 蒙特卡洛路径追踪）——与现有 three 场景零阻抗（MeshStandard/PhysicalMaterial 原生消费），vendor 进仓库不入构建链。

管线（`scene/pathtrace/`）：`index.js` 引擎编排（`WebGLPathTracer` 单发出图：renderToCanvas 关闭、renderDelay/fadeDuration 归零、stableNoise 锁定噪点种子——同世界状态重复出图确定）；`lights.js` PT 光配装（环境光层 → GradientEquirectTexture IBL 天光渐变，主光 → ShapedAreaLight 矩形面积光——**连续半影软阴影的物理来源**，0.65m 见方 @ 1.8m 高对 30mm 方块产生 ~1cm 半影，对照参照图）；`post.js` glslSmartDeNoise 智能降噪（边缘保持双边滤波）。

**照明一致性纪律**：光参数唯一定义源 = `simulator.yaml` `lighting:` 节（#923 / ADR 0025，详见 §3.2）——pathtrace/lights.js 只做物理映射，换算系数定义在 `lighting.pathtrace`（ambient → 环境贴图强度 ×`env_intensity_scale` 0.80、sun → 面积光强度 ×`key_intensity_scale` 6.5、面积光尺寸 `key_light_size` 0.65，量纲换算系数由主会话对照真机原始出图目测定稿）；腕部光 SpotLight 两引擎共用（PT 原生 MIS 采样，开关语义不变）；`sun.cast_shadow=false` 的档位（ambient_only）面积光强度归零——PT 里阴影不是开关而是光的自然结果。PT 灯纹理顺序必须显式固定为面积主光 `renderOrder=0`、腕灯 `renderOrder=1`；vendor `getLights()` 先按该字段、再按 UUID 排序，禁止退回随机 UUID 独占排序。

### 8.3 实测性能与预算（RTX 5060 Laptop，3072×2048）

- **~155ms/采样**（场景 ~3k 三角形、4 反弹、filterGlossyFactor 0.5 软化高光加速收敛）：8spp ≈ 1.4s、16spp ≈ 3.3s（含 setScene/降噪/收尾）、32spp ≈ 5.2s。
- **着色器异步编译 ~10s/变体**（KHR_parallel_shader_compile）：首帧一次性；**可见灯数量变化（腕部光开/关）触发重编译**——引擎首帧预热两个腕部光变体（编译进 three 程序缓存后 DO_00 运行时切换零停顿）；材质档案首次切换（Standard→Physical clearcoat define 变化）同样一次性重编译，程序缓存命中后秒回。
- **出图超时按引擎分档**：`WebGLRenderer(capture_timeout_ms=None)` → 光栅 10s（沿用既有口径）/ 路径追踪 120s（首帧编译 + 双变体预热 ~25s + 采样累积）。
- 蒙特卡洛残余噪点 = 真机传感器噪声的同形态物——低采样（8~16）+ 轻降噪在观感上反而是拟真资产；`pt_samples` 是现场性能/画质权衡旋钮。

### 8.4 三个踩过的坑（施工记录，后续维护必读）

1. **异步编译闸**：`WebGLPathTracer.renderSample()` 在材质着色器异步编译期间静默跳过采样（累积 0、出图全黑无报错）。必须在 setScene 后「打一发触发编译 → 事件循环让出等 `isCompiling` 归零 → 再正式累积」（pathtrace/index.js `triggerAndWaitCompile`）。
2. **多材质网格材质索引错位**：PathTracingSceneGenerator 合并场景时每个网格只产一个组（materialIndex = 网格序号），而材质数组按材质数摊平——方块用 BoxGeometry 六材质数组会让其后全部网格的材质索引整体漂移（实测托盘板染红、方块顶面全白）。**仿真场景的全部网格必须单材质**：方块拆为「白色本体 Box + 局部 +Z 彩色贴纸面片」组（entities.js；真机方块本就是白坯+顶面贴面形态，语义反而更真）。
3. **`projectionMatrixInverse` 不会随 `projectionMatrix.fromArray` 自动更新**：光栅渲染只读 projectionMatrix，路径追踪用逆矩阵反推每像素视线方向——不手动同步逆矩阵，PT 会停留在 createScene 初始 55° 视场的旧逆矩阵上（画面内容整体缩向中心 27%，且投影对拍测试全歪）。renderCapture 设投影矩阵时必须成对更新（scene/index.js）。
4. **随机 UUID 不能充当低采样灯顺序**（#948）：three-gpu-pathtracer 0.0.24 原版 `getLights()` 按每进程随机 UUID 排灯；`stableNoise=true` 的 16 spp 序列对灯索引不对称，面积主光→腕灯得到正确图（均值约 141.5、橙 H=17），腕灯→面积主光则稳定整图过亮（均值约 189、橙 H=28）。仓内 vendor 补丁改为 `renderOrder` 优先，场景固定面积主光 0、腕灯 1；重新 vendor 时必须保留，Node 回归锁对抗 UUID 顺序。

### 8.5 程序纹理与打印件（同一真实感来源：材质档案 + 确定性生成）

- **`scene/textures/`**：prng.js（mulberry32/hash2i/valueNoise/fbm 纯逻辑，node 单测）；paper.js（白纸/A4：纤维颗粒 ±2% + 低频斑驳 ±2.5% + 零星浅渍 + 粗糙度扰动图——半哑光 0.7 基准让面积光下出现参照图的成片缎面反光）；steel.js（喷漆钢板：albedo 细斑点 + 橘皮法线图——**橘皮泡径必须 2mm 量级**，波长大了就成锤纹钣金）；grain.js（方块白坯/贴纸细颗粒 ±1.5%）；tray_print.js（托盘槽位同心方环打印纹 decal：透明底独立网格，10 层嵌套 0.4mm 灰黑油墨线，版式数学纯函数 node 单测——打印内容独立于材质档案存续，换纸面材质环纹不丢）。
- **档案联动**：材质档案可选 `texture` 键声明纹理族（`paper`/`steel`，注册表唯一数据源在 textures/index.js——档案说「我是纸」，程序纹理负责「纸长什么样」）；parseProfile 校验非空字符串，族合法性应用时抛错（与 lighting 同分工）。
- 全部纹理种子确定性生成（同种子同图），CanvasTexture 懒生成 + 模块级缓存（2048² 逐像素 fbm 秒级一次性成本，切材质复用）。
- **UV/翻转坑**：PlaneGeometry 局部 +y 对 texture v=1，CanvasTexture flipY 使 canvas 行 0（顶）对 v=1——局部 y 到 canvas 行必须翻转，且非方形板面（A4 297×210）画布要按长宽比开，否则版式上下颠倒/拉伸（tray_print.js 注释即踩坑记录）。

### 8.6 面板联动与测试策略增量

- 方块拆组后：拖拽语义挂组（`userData.drag` 在组上，app.js 射线递归 + 命中向上归一）；setHighlight 改 traverse + 通用 emissive（顺手修复 PR-2 材质迁移 Lambert→Standard 后选中高亮静默失效、且拆组后 Group 无 material 会抛错的两处隐患）。
- 新增锁定：`tests/simulator/render/webgl/test_pathtrace_renderer.py`（PT 语义五连：形状/dtype、世界状态不变、六色色域命中（3×3 中位滤波抗低采样噪点）、双光源两层亮度语义 PT 镜像）；`tests/simulator/panel_js/textures.test.mjs`（prng 确定性/值域、trayRingLayout 版式与 applyView 同变换）；runner 引擎接线断言（test_sim_cli：CAPTURE 吃 render 节、面板预览恒 raster）；`load_render_config` 白名单/校验单测（test_mount_config）。
- 面板 3D 观察窗同样受益（打印纹/颗粒/纸钢纹理经共用 scene/ 模块进面板页），但面板不做路径追踪（交互帧率优先）。

### 8.7 贴纸半光膜微表面（2026-09 渲染对齐真机，print_mottle v2）

真机方块顶面贴纸是**覆膜半光打印件**：近拍呈明暗对称细砂斑驳 + 高光随相机高度/视角移动（参照 `data/real/00_20260921223008020074.jpeg` 叠放帧与 22:16/22:19 表面不平反光帧）。v1 纯 albedo 低幅斑驳 + 三管线贴纸纯漫反射无法复现（OptiX 侧缎面高光天然缺席）。v2 方案与调参结论：

- **三件套贴图**（print_mottle v2，Python 单源双端共享字节）：albedo 亮底暗斑（基准 0.985 + fbm 斑块 std 10% @≈2.1mm + 细砂 std 4.5% @≈0.4mm，正端截断成暗尾偏斜——真机形态 = 亮底 + 暗斑，亮部细闪归镜面通道不归 albedo）+ roughness 半光膜（基值 0.80 + 微起伏 std 0.15 高光细闪 + 低频 std 0.05 涂布不匀）+ normal 微起伏法线（steel 族同法，strength 0.09）。**合成场一律高斯柔化 σ=1.0~1.2px 再归一化补方差**——真机近拍斑块是相机离焦软斑，硬边 fbm 在针孔渲染下锐度过高（2026-09-24 用户评审），柔化在纹理生成侧做、不碰渲染链（红线 6 不引入后处理）。
- **标量 × 贴图**（glTF 语义三管线同口径）：贴纸标量 roughness 0.70（JS `STICKER_ROUGHNESS` ↔ OptiX `_BLOCK_STICKER_ROUGHNESS` 镜像 + test_params 锁）× 贴图基值 0.80 → 有效 ≈0.56 缎面。**强度上限由九色锁色红线定**：0.55 档绿块顶 S=79 贴检测门 S≥80、0.62 档紫块顶 V=157 出判别中段——宽域白光光泽双向洗白深色系，细闪靠贴图微起伏保留、宽域光泽让位检出。
- **槽色块与贴纸分叉**：真机槽色块是纸面哑光打印件，v2 幅度过强——槽色块保持 v1 低幅 albedo（`SLOT_PRINT_MOTTLE`），OptiX 侧拆 slot/{color} 独立材质（此前与贴纸共享 block/{color}，与 WebGL 侧两个材质对象的事实对齐）。
- **量化验收口径**：块顶 rel_std 必须去受光梯度后比（高斯高通，σ=25px）——真机 raw 20.2% 含梯度、纹理口径 9.7%，仿真定稿 raw 8.5%/纹理 7.8%（同一近拍机位）；缩略图目测会误判细纹理与侧面亮度，调参一律以渲染成图连通域统计为准。
- **高度依赖是物理涌现**：微表面模型下近距（z=0.18）高光细闪集中在光心对齐区、远距（z=0.50）回归饱和细砂，无需逐高度调参。
- 三管线同机位复核：raster/PT/OptiX 贴纸斑驳与高光观感一致（OptiX 略饱和属着色模型差异可接受范围）。
