# 仿真器拟真渲染设计（WebGL 统一 / 光影模式 / 材质体系）

> 决策来源：wayfinder 地图 #737（研究 #738/#739，裁决 #741/#742/#743/#747），实施母票 #752（四分期）。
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

- **镜头畸变非零不支持**：WebGL 路径构造即抛 SimulatorError（真机链路默认零畸变 #504）；需要时走畸变 shader 后处理（迷雾项，未做）。
- **事件循环死锁（已踩过两次）**：出图页加载/取任务卡贴图要访问面板 HTTP 服务，若在同一事件循环线程同步调 `render_jpeg` 则面板无法响应、整帧超时。一切调用点必须 `asyncio.to_thread`（vision_server CAPTURE、面板 frame.jpeg、测试/脚手架同此）。
- **headless 浏览器懒启动有互斥锁**（threading.Lock，串行化"检查-启动-等就绪"临界区）；start() 返回即出图页就绪。
- **vendor three.js 是 gitignore 的**：新 worktree 要从已有 worktree 复制 `web/static/vendor/`（或按 web/README 重新获取），否则出图页 404、headless 启动超时。
- GPU 渲染跨机器不保证逐字节一致：旧「同种子逐字节一致」断言已退役，改语义断言（世界状态不变/色域命中/投影数学单测）。

## 3. 光影模式体系（#747）

### 3.1 设计哲学

现场光照不确定性太大（光源 DO_00 可控开关、环境光随现场变），**不做单一精确对标，做一组可切换的预设吸收不确定性**。预设表 `scene/lights.js` 的 `LIGHTING_PRESETS` 是唯一数据源：面板页、出图页、面板 UI 全部从它读，Python 只传预设 id（不复制清单）。**新增现场变体 = 往表里加一档**，不改任何其他代码。

### 3.2 三档预设与参数依据

| 档位 | 语义 | 参数依据 |
| --- | --- | --- |
| `default` 标准顶光 | 对标真机顶灯 | 反伽马参照图分析：阴影落方块图像左上方 → 由「图像 u=基系+X、v=基系−Y」推得**光源在基系 (+X,−Y) 侧**（sun position (0.9,−0.9,1.5)，target 偏托盘工作区 (−0.2,0,0)）；ambient 0.6 + sun 1.0 对齐参照图明亮均匀的观感 |
| `dim` 压暗档 | 现场遮光/弱光 | 主光 0.45 偏暖 + ambient 0.28，阴影保留 |
| `lights_off` | DO_00 关灯 | 仅残余环境光 0.15 偏冷，无主光无阴影；颜色勉强可辨（对齐真实关灯观感） |

### 3.3 阴影

PCFSoft 软阴影常驻启用（切换阴影开关不需要重编译材质，关阴影 = 预设里 `castShadow: false`）；2048 阴影图、正交相机 ±0.9m 罩住工作台；`bias -0.0003 / normalBias 0.005` 防阴影痤疮。投影：方块/托盘板/工具头四件；接收：台面/槽色块/任务卡（方块自身也 receiveShadow，翻倒堆叠时自遮挡正确）。

### 3.4 切换链路

`simulator.yaml` 的 `lighting:` 节给启动初值 → runner 注入两个 WebGLRenderer；`POST /api/render/lighting {preset}` 运行时切换；面板页经 `/api/panel/view` 载荷附加字段（#457 先例）轮询跟随。

**DO_00 协议联动（#763 已打通——协议为源、渲染为果）**：真机 DO_00 是机械臂控制器输出点，仿真侧对齐机械臂协议而非另造开关。`LIGHT_ON`/`LIGHT_OFF` 在写 `world.toolhead.light_on` 之后，经 `SimRobotTcpServer` 可选构造参数 `on_light_change(light_on)` 回调对 CAPTURE 与面板预览两个渲染器同步 `set_lighting`（LIGHT_ON → `default`、LIGHT_OFF → `lights_off`；渲染器不进 net 层，同 #481 motion_executor 注入先例，回调由 runner 闭包接线，缺省不注入不联动）。**启动一次性对齐**（协议状态优先）：`light_on` 初值 false → 强制 `lights_off`（忽略 yaml）；true 且 yaml 初值为 `lights_off`（矛盾态）→ 强制 `default`；其余尊重 yaml 初值（`dim` 保留——「开机前现场遮光」假设的唯一持久化入口）。`light_on` 初值默认 true（灯开是现场常态，保住「好识别默认场景」红线）。**反向不打通**：面板/API 切光影预设不回写 `light_on`（dim 档无协议对应物，状态栏灯光只反映协议状态）；面板 reset 把灯态回默认开但不接渲染联动，下一次 LIGHT_ON/OFF 命令即自愈对齐。

### 3.5 光源挂基系根组

光源（含 target）挂在 baseGroup 内、位置用基系坐标：面板页的显示旋转（rotation.x=−π/2）由根组吸收，两宿主同一组数值。不要写成「面板页一套坐标、出图页一套坐标」的宿主分支（PR-1 曾有过这个 hack，PR-2 已消灭）。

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
- WebGL 语义测试（tests/simulator/render/webgl/）：真实 headless Edge 出图，锁形状/dtype、世界状态不变、六色色域命中、按位姿出图、检测全链路；skipif(webgl_available()) 门控，登记在 tests/AGENTS.md；
- 联动 e2e（tests/embodied_agent/e2e/ 三件）：linked_rig_testkit 起 WebGLRenderer + 面板托管出图页，同一 skipif 守卫；
- 协议层（落盘/命名/上限/故障注入）：FakeJpegRenderer（render_testkit，只伪造 I/O），CI 无浏览器也跑；
- 逐字节确定性断言已退役（GPU 跨机不一致），语义断言替代。

## 7. 遗留与迷雾

- 畸变非零的 shader 后处理（需要时才做）；
- 机械臂/吸盘/围栏是否入渲染（现状渲染器不含机械臂几何；入渲对遮挡真实性有收益，待裁决）；
- ~~抗锯齿档位与分辨率策略（PR-4）~~ **PR-4 裁决不做**（2026-08-23，#752 评论）：两宿主已 `antialias: true`（WebGL2 MSAA），终验图边缘无可见锯齿；CAPTURE 固定 3072×2048 对齐真机 VM（#640）、VirtualCamera 本已参数化，无低分辨率消费者——档位是投机功能；
- ~~眩光后处理 bloom~~ **裁决不做**：漆面光泽带由材质侧表达（painted_steel clearcoat），终验图无过曝；bloom 属后处理链，与 §5 线性直出裁决冲突；
- 真机基准照片补拍（#745，非阻塞）：光源开/关 × 台面材质矩阵，锁曝光、留原图——到位后按 #743 口径复核调参。
