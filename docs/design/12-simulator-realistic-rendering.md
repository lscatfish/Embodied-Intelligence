# 仿真器拟真渲染设计（WebGL 统一 / 双光源模型 / 材质体系）

> 决策来源：wayfinder 地图 #737（研究 #738/#739，裁决 #741/#742/#743/#747），实施母票 #752（四分期）；后续演进 #795（双光源模型 + 畸变 GLSL 后处理，2026-08-23 grilling 裁决）。
> 本文是这套渲染体系的**设计思想全集**——面向后续维护者与 PR-3/PR-4 施工者，记录的不只是"做了什么"，更是"为什么这样做、调参怎么调、坑在哪里"。

## 1. 目标与验收口径

让仿真 CAPTURE 出图与 3D 观察窗在光照、阴影、材质上逼近真实世界，服务于两个目的：视觉算法在仿真里面对接近真实的光照条件（sim-to-real），以及人眼看面板/出图时的真实感。

验收口径（#743 用户裁决）：**纯人工人眼对比**，不搞像素级/数值指标——同布局下仿真图与真机参照图（反伽马还原版）并排，"按真实世界渲染、看到什么是什么"。首次验收在 PR 合入前做，材质/光影大改时复验。**默认场景保持「好识别」**（六色对准视觉检测色域，webgl 语义测试锁定），拟真是可切换项，不允许以拟真为名把默认场景调到检测色域外。

## 2. 架构：WebGL 统一（#741）

### 2.1 为什么是 WebGL 而不是原生 C++

#739 实测（RTX 5060 Laptop）：three.js 渲染 3072×2048 PBR+阴影全管线 5.8ms（瓶颈在像素回读与 PNG 编码，不在光栅化），比旧 numpy 软渲染（~430ms）快约两个数量级；headless Edge 默认经 ANGLE/D3D11 走独显。three.js 已 vendored 在仓库（r170）、零新增构建链，符合「能抄就抄」原则。原生 C++（Filament+pybind11）的完整选型评估存档在 `docs/research/2026-08-22-原生GPU渲染选型.md`——**若 WebGL 路线将来被证伪（如部署机无独显/无 Edge），那是第一手的备选方案**。

### 2.2 形态

- 渲染唯一实现 = `src/simulator/web/static/scene/` three.js 场景模块，**双宿主共用**：面板页（index.html/app.js，交互观察窗）与出图页（capture.html/capture.js，常驻 headless Edge 加载，暴露 `window.__ready`/`window.__capture`）。
- Python 侧 `render/webgl/` 三层：`renderer.py`（WebGLRenderer，SceneRenderer 实现）、`browser.py`（HeadlessBrowser，playwright sync API 专属工作线程持有——**同步 playwright 与 asyncio 事件循环不能同线程**）、`protocol.py`（CapturePayload，Python↔JS 契约单一来源）。
- `SceneRenderer` 抽象保留（render/renderer.py）；PinholeRenderer 已删（少兼容：随切换 PR 直接删，不留开关）。
- **投影数学单一来源在 Python `render/camera.py`**：JS 不推导内参/外参，fx/fy/cx/cy 与 view_matrix 由 Python 组装直传。关键推导：camera.py 相机系 +z 沿光轴，three 相机视线沿 -Z，view_matrix 须含绕 x_cam 翻转 π（`R_T = R·diag(1,-1,-1)`，det=+1）；three 渲染会用相机默认 position 重算 matrixWorld，故用 camRig Group 承载（matrixWorldAutoUpdate=false），见 protocol.py 与 scene/index.js 的长注释。

### 2.3 已知边界与坑

- **镜头畸变（#795 已落地）**：非零畸变经出图页 GLSL 后处理 pass 应用（先渲染无畸变离屏图，再按 OpenCV 五系数模型逐像素扭曲采样，`scene/distortion.js`；反向不动点迭代 = `project_camera` 正向模型的逆，同一数学模型两处实现、webgl 语义测试对拍锁定）。全零畸变走直通路径零开销。畸变五系数可在面板「镜头畸变」区实时调参 + 保存写回 `simulator.yaml`（复用 #469 调参模式，逐参数带注释）。畸变 warp 把边缘内容外推后，画面四角采样出界取边缘像素（ClampToEdge 拉边）——真机畸变照片的边角内容本就来自更大视场，仿真复现不了，属可接受边界。
- **事件循环死锁（已踩过两次）**：出图页加载/取任务卡贴图要访问面板 HTTP 服务，若在同一事件循环线程同步调 `render_jpeg` 则面板无法响应、整帧超时。一切调用点必须 `asyncio.to_thread`（vision_server CAPTURE、面板 frame.jpeg、测试/脚手架同此）。
- **headless 浏览器懒启动有互斥锁**（threading.Lock，串行化"检查-启动-等就绪"临界区）；start() 返回即出图页就绪。
- **vendor three.js 是 gitignore 的**：新 worktree 要从已有 worktree 复制 `web/static/vendor/`（或按 web/README 重新获取），否则出图页 404、headless 启动超时。
- GPU 渲染跨机器不保证逐字节一致：旧「同种子逐字节一致」断言已退役，改语义断言（世界状态不变/色域命中/投影数学单测）。

## 3. 双光源模型（#795；原 #747 整档光影模式拆分）

### 3.1 设计哲学

现场光照 = **两个正交来源**：①外部世界光（现场顶灯/环境亮度，随现场变化、机器不可控）②设备腕部光源（相机旁 LED，真机实训台唯一受机器控制的光源，DO_00 协议开关，赛题任务书「光源」设备）。#747 的「整档光影模式」把两者混在一档里，病根是 `LIGHT_ON`/`LIGHT_OFF` 整档切换会把面板选好的环境档一起冲掉（#795 owner 指出后裁决拆分）。拆分后：环境光层做一组可切换预设吸收现场不确定性（同 #747 哲学），腕部光层只做开/关、由协议独占驱动——**协议为源、渲染为果**（#763 裁决在双层模型下的演进）。

### 3.2 环境光层三档预设

预设表 `scene/lights.js` 的 `LIGHTING_PRESETS` 是唯一数据源（面板页、出图页、面板 UI 全部从它读，Python 只传预设 id）。**新增现场变体 = 往表里加一档**，不改任何其他代码。

| 档位 | 语义 | 参数依据 |
| --- | --- | --- |
| `default` 标准顶光 | 对标真机顶灯 | 反伽马参照图分析：阴影落方块图像左上方 → 由「图像 u=基系+X、v=基系−Y」推得**光源在基系 (+X,−Y) 侧**（sun position (0.9,−0.9,1.5)，target 偏托盘工作区 (−0.2,0,0)）；ambient 0.6 + sun 1.0 对齐参照图明亮均匀的观感 |
| `dim` 压暗档 | 现场遮光/弱光 | 主光 0.45 偏暖 + ambient 0.28，阴影保留 |
| `ambient_only` 残余环境光 | 现场无顶光（夜间/全遮光） | 仅残余环境光 0.15 偏冷，无主光无阴影；颜色勉强可辨。**原 `lights_off` 档参数语义改造而来**（#795：DO_00 关的是腕部光不是环境光——「关灯后漆黑一片」= `ambient_only` 环境档 × 腕部光关 的组合表达） |

### 3.3 腕部光层

聚光灯（SpotLight）参数唯一数据源 = `scene/lights.js` 的 `WRIST_LIGHT`：挂**工具头相机盒**（`attachWristLight`，实体首帧构建时挂载），随法兰动、沿相机光轴（相机盒局部 +Z）朝下打；半锥角 0.6 rad 罩住台面工作区、decay=2 物理反平方衰减、独立投影（`castShadow`）。**开/关唯一源 = DO_00 协议命令**（`LIGHT_ON`/`LIGHT_OFF`），面板/API 不提供写入口（状态栏「灯光」行只读反映 `toolhead.light_on`）。出图页初始默认**关**：未收到显式 `wrist_light` 载荷的出图请求保持关闭（确定性默认值——生产 runner 恒显式下发光态，不携光态的调用方得到「无腕部光」的旧观感基线）。强度/角度/色温由主会话对照真机反伽马基准照片调（#743 口径，#745 照片补拍到位后复核）。

### 3.4 阴影

环境主光：PCFSoft 软阴影常驻启用（切换阴影开关不需要重编译材质，关阴影 = 预设里 `castShadow: false`）；2048 阴影图、正交相机 ±0.9m 罩住工作台；`bias -0.0003 / normalBias 0.005` 防阴影痤疮。腕部光：独立 1024 阴影图（近距聚光，`near 0.05 / far 2.0`）——残余环境光环境下腕部光是唯一主光源时方块阴影仍真实。投影：方块/托盘板/工具头四件；接收：台面/槽色块/任务卡（方块自身也 receiveShadow，翻倒堆叠时自遮挡正确）。

### 3.5 切换链路

**环境光层**：`simulator.yaml` 的 `lighting:` 节给启动初值 → runner 注入两个 WebGLRenderer；`POST /api/render/lighting {preset}` 运行时切换（只动环境层）；面板页经 `/api/panel/view` 载荷 `lighting` 字段轮询跟随。面板/API 切换不写回 yaml（只作启动初值）。

**腕部光层（DO_00 协议联动，#763「协议为源」在双层下的形态）**：`LIGHT_ON`/`LIGHT_OFF` 在写 `world.toolhead.light_on` 之后，经 `SimRobotTcpServer` 可选构造参数 `on_light_change(light_on)` 回调对 CAPTURE 与面板预览两个渲染器同步 `set_wrist_light`（渲染器不进 net 层，同 #481 motion_executor 注入先例，回调由 runner 闭包接线，缺省不注入不联动）。**启动初值 = 协议灯态**：腕部光无 yaml 入口，`world.toolhead.light_on` 初值（默认 true，灯开是现场常态，保住「好识别默认场景」红线）直接作腕部光初态——旧「启动一次性对齐」（灯态与 yaml 整档预设矛盾态强制改写）随整档模型退役，环境档与灯态正交后不存在矛盾态。**反向不打通**：面板/API 切环境档不回写 `light_on`（环境档无协议对应物）；面板 reset 把灯态回默认开但不接渲染联动，下一次 LIGHT_ON/OFF 命令即自愈对齐。面板 3D 观察窗经视图载荷 `wrist_light` 字段轮询同步。

### 3.6 环境光源挂基系根组

环境光源（含 target）挂在 baseGroup 内、位置用基系坐标：面板页的显示旋转（rotation.x=−π/2）由根组吸收，两宿主同一组数值。不要写成「面板页一套坐标、出图页一套坐标」的宿主分支（PR-1 曾有过这个 hack，PR-2 已消灭）。腕部光挂相机盒（局部坐标），不受此约束。

## 4. 材质体系（#742，PR-3 施工依据）

### 4.1 参数模型 = glTF metallic-roughness

baseColor + metallic + roughness（涂漆面加 clearcoat）。理由：three.js MeshStandardMaterial、Filament、pygfx 原生全是这套参数，材质档案任何引擎零翻译消费（「能抄就抄」）。PR-2 已把全场景材质从 Lambert/Basic 换成 MeshStandardMaterial 作为打底（六色色感保持，webgl 语义测试锁定）。

### 4.2 材质档案

- 独立 JSON 档案目录入库（`simulator_materials/*.json`），`simulator.yaml` 只写**激活材质名**（保持该文件"现场手工调参"单一职责）；`config/mount.py` 白名单登记新节。
- 切换入口 = 面板 UI + 对外 API 双通道（API 面向 Agent 测试脚本回归）。
- 桌面三档：**喷漆钢板**（真机现状：metallic 适中 + 低 roughness 或 clearcoat 表现漆面光泽带——参照图顶部边缘可见）/ **白纸**（metallic 0、roughness 高；注意纸面中央眩光斑，roughness 略降或后处理）/ **反光面**（低 roughness）。托盘一档：**A4 纸**（真机托盘面为 A4 打印纸：白、金属度 0、高 roughness 哑光，与白纸桌面档同族参数）。
- **方块侧面按真机改白/浅灰哑光**（现状中灰 0x646464 与真机不符）——物理上方块会翻倒（mujoco 已支持），翻倒后侧面朝上可见，不是"看不见的面"；白色侧面天然保持「翻倒方块视觉检测不到」语义（#503：彩色只在局部 +Z 贴纸面）。
- 不开放切换的表面（托盘槽色块、任务卡底板等）：写死默认哑光参数，不占切换入口。

### 4.3 参数来源与调参流程

文献经验初值 + 对参照照片手调迭代，不上仪器。**参照照片一律用反伽马还原版**（`data/benchmark_photos/degamma/`，处理链路与不确定性见该目录 README——真机原始输出非 gamma，手头照片经数字增强提亮；g=2.2 为标准假定，主参照用指认图 `00_20260801114212066.jpg`，过曝图 `00_20260801113901127.jpg` 不可用）。调参脚手架模式见 `_scratch/tune_lighting.py`（起面板 + WebGLRenderer + `asyncio.to_thread(render_jpeg)`，不入库）。

**分工（用户定）**：光照/材质的视觉参数与观感把关由主会话（AI，有视觉能力）亲自负责——子代理无视觉，只做管线接线；子代理 PR 一律主会话评审后合入。

## 5. 色彩空间口径（#743）

用户裁决：渲染**线性直出**、不做任何相机后处理仿真（曝光/白平衡/噪声建模全部砍掉）。实现口径：three.js 默认输出（sRGB）即"正常渲染、看到什么是什么"，不额外加显示变换；真机照片侧经反伽马还原后作为调参基准。验收对比时若肉眼比选，两侧做相同显示变换。此口径如与后续真机对照发现系统性偏差（整体偏亮/偏暗），**只允许在材质/光照参数侧修正，不引入后处理链**。

## 6. 测试策略

- 投影/协议数学：纯 Python 单测（test_protocol）+ JS 矩阵组装 node 单测（scene_math），L0 锁定；
- WebGL 语义测试（tests/simulator/render/webgl/）：真实 headless Edge 出图，锁形状/dtype、世界状态不变、六色色域命中、按位姿出图、检测全链路、**双光源两层独立亮度语义**（环境档对比 + 腕部光开关对比，#795）、**畸变 warp 与 project_camera 对拍**（非零畸变出图逐方块像素采样，畸变预测像素命中色域、针孔预测像素不命中，#795）；skipif(webgl_available()) 门控，登记在 tests/AGENTS.md；
- 联动 e2e（tests/embodied_agent/e2e/ 三件）：linked_rig_testkit 起 WebGLRenderer + 面板托管出图页，同一 skipif 守卫；
- 协议层（落盘/命名/上限/故障注入）与面板 API（环境档/腕部光/畸变调参端点）：FakeJpegRenderer 及记录型替身（render_testkit，只伪造 I/O），CI 无浏览器也跑；
- 前端纯逻辑：panel_logic.js 的 node 单测（环境档选项映射、畸变参数表/载荷契约等，tests/simulator/panel_js/）；
- 逐字节确定性断言已退役（GPU 跨机不一致），语义断言替代。

## 7. 遗留与迷雾

- ~~畸变非零的 shader 后处理（需要时才做）~~ **#795 已落地**（2026-08-23）：GLSL 后处理 pass（§2.3 首条）+ 面板五参数调参（逐参数注释）+ 保存写回 simulator.yaml；GLSL 与 `project_camera` 同一数学模型，webgl 语义测试逐方块像素采样对拍。
- ~~机械臂/吸盘/围栏是否入渲染~~ **裁决不做**（2026-08-23，#795）：真机拍照在静止观察位、臂体在腕部相机视野外，无臂遮挡语义（docs 中全部"遮挡"均为块/托盘互挡）；仿真 world 无关节状态数据源（MOVEJ/MOVEL 只有末端位姿，ADR 0019 决策 10 臂不建碰撞体）——入渲要先造整条关节数据链，为一个不存在的遮挡场景投入。围栏物理隐形、不进相机视野，观感无收益。吸盘（工具头组：法兰盘/吸盘柱/吸嘴/相机盒）本就已入渲。
- ~~抗锯齿档位与分辨率策略（PR-4）~~ **PR-4 裁决不做**（2026-08-23，#752 评论）：两宿主已 `antialias: true`（WebGL2 MSAA），终验图边缘无可见锯齿；CAPTURE 固定 3072×2048 对齐真机 VM（#640）、VirtualCamera 本已参数化，无低分辨率消费者——档位是投机功能；
- ~~眩光后处理 bloom~~ **裁决不做**：漆面光泽带由材质侧表达（painted_steel clearcoat），终验图无过曝；bloom 属后处理链，与 §5 线性直出裁决冲突；
- 真机基准照片补拍（#745，非阻塞）：光源开/关 × 台面材质矩阵，锁曝光、留原图——到位后按 #743 口径复核调参（含 #795 腕部光强度/角度/色温）。
