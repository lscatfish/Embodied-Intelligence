# tests/ 模块指南

本目录是项目的全量 pytest 测试套件，按业务域分子目录组织。

## ⚠️ 核心纪律（写/改测试前必读；常开指导票 #689）

1. **先判层再写**——分层模型与各层替身/数据/断言边界固定，同一生产数学只在一层锁（L0 锁数学后，L1/L2 只断行为，不再重复断言数值）：

   | 层 | 测什么 | 替身 | 数据来源 | 断言边界 |
   |------|------|------|------|------|
   | L0 纯数学单测 | 能力原子/纯函数 | 无替身，直接 import 生产数学 | 手工构造值 | 独立 oracle（如 cv2.projectPoints）或闭式解，禁复刻生产公式 |
   | L1 服务对象测试 | 服务对象高阶方法 | fake 只伪造 I/O 边界（TCP/WS/子进程/相机），复用生产数学与共享 testkit | 模块 testkit 单一事实来源 | 只断公开接口，禁 `._` 私有 |
   | L2 集成/回放 | 全栈装配（冒烟服务 + 真实业务服务对象） | 冒烟服务（tools/，业务代码经 TCP 接入，真假不可分） | 回放数据集 | 端到端结果 + 关键中间产物 |
   | L3 live/数据集回归 | 真实资源（LM Studio、真机照片、GPU 模型） | 无 | 真实采集 | 同 L1/L2 |

   （模块设计规范配套：[`docs/design/11-pluggable-module-spec.md`](../docs/design/11-pluggable-module-spec.md)——插拔的前提是接口稳定，测试只锁接口）

2. **断言只走公开接口**：测试不得读写生产对象的 `._` 私有属性/内部结构——锁死实现细节的测试会惩罚接口后面的一切重组，与插拔化直接冲突。存量锁私有的测试在对应模块插拔迁移时**同 PR 改为接口断言**（迁移必然触发其变红）；刻意锁装配关系的"接线锁"（如 `test_agent_wiring.py`）豁免，但须注释标明豁免原因。

3. **测试与数据同生共死**：依赖真实数据集的测试随数据集存亡——数据集退役则测试同批删除，不留 skip 僵尸；新数据集采集时随数据一起恢复。可本地构造的数据必须补环境创建环节，不加 skip。环境在线性例外（LM Studio 在不在线、GPU 模型文件在不在、CI 无 GPU）：允许 skipif 守卫，但守卫条件与依赖资源须注释登记。单元测试无需 GPU 即可跑。

4. **替身只伪造 I/O，共享替身收敛 testkit**：fake 不得重写业务算法或位姿合成逻辑——复刻生产公式等于让测试给自己的副本背书；生产逻辑难以在测试中复用时，抽成不依赖 I/O 的独立模块供测试直接 import。**tools/ 侧冒烟服务同样受约束**（可 import `src/robot_protocol` 复用底座数学，禁止复制——已发生数值漂移事故：冒烟侧 `ARM_REACH` 与生产 `AUBO_I5_WORK_RADIUS_M` 不一致）。同模块复用的 fake 家族与测试数据收敛到模块级 testkit 文件（`*_testkit.py` / `testkit_data.py`，命名沿用 step_testkit 先例，避免与 conftest 同名遮蔽），同目录不得各自复制；新模块测试第一天就建 testkit；GUI 路由测试的 app/TestClient 搭建走 `gui/conftest.py` 共享 fixture。

5. **裸 sleep 只允许两类**：`sleep(0)` 让权、会被 cancel 的行为挂起替身。等状态就绪一律 `wait_until`/`wait_until_sync`（显式条件 + 超时兜底，fixture 见 `tests/conftest.py`）；时序语义本体测试（退避/看门狗/心跳间隔）例外但须注释标明被测对象就是时间。

## 子目录地图

按 src 三大顶层包分块：`embodied_agent/`（Agent 主控全量测试，内部按功能模块分子目录）、`simulator/`、`robot_protocol/`。

| 目录 | 覆盖范围 |
|------|----------|
| `embodied_agent/` | Agent 主控全量测试，内部按功能模块分子目录（见下表各行） |
| `embodied_agent/agent/` | Agent 编排流程、核心模块（config/pose/transform/intent）、机械臂 client/service/全局操作租约、AUBO/VM 冒烟服务 |
| `embodied_agent/ai/` | 大模型连通性（`test_ai_live` 需 LM Studio 在线，`test_ai_mock` 离线） |
| `embodied_agent/calibration/` | 标定域纯测试（#720 镜像收尾）：compensation 四件套（数学/经验/会话/存档）、placement（校正数学/迁移/会话）、verticality（数学/存储/会话）、homography sweep 会话/取消/可达性、plane 会话、序列引擎与 store 标记；`testkit_verticality`、`calibration_session_testkit` 与 `compensation_testkit` 三个会话 testkit 随域同居（compensation 会话测试按 会话行为/归中集成/报告渲染 拆三文件，共享装配收敛 `compensation_testkit`，issue #783）。跨域集成（gui 标定路由/前端契约、agent 编排、REST 端点测试）留原目录 |
| `embodied_agent/camera/` | 全局相机模块直测（`test_camera_model.py` 合成几何 L0 / `test_camera_model_store.py` 持久化含字节级 golden；共享替身仍在 `vision/camera_model_testkit.py`，issue #717 随模块随迁） |
| `embodied_agent/cli/` | CLI 服务入口冒烟（`test_serve_browser`） |
| `embodied_agent/data/` | 测试数据集（issue141 照片、kws_samples 唤醒词样本、pack4_task2 检测回归照片集——照片+颜色档案供 vision 回归；#573 定案：e2e 回放套件已随 aubo 冒烟退役（PR #698），照片资产保留；数据集类 skipif 守卫条件与依赖资源已逐处注释登记（#686）） |
| `embodied_agent/debug/` | 调试路由（机械臂调试接口） |
| `embodied_agent/deploy/` | EAI_BOX 环境检测、部署包完整性与部署器（bridge_dist/.env 读写） |
| `embodied_agent/e2e/` | 端到端冒烟与任务主链路 L2 联动（#697：四接缝冒烟 + 任务一/任务二 orchestrator 全栈真实服务对象 ↔ 仿真双服务端，任务二含 ALL_DONE 双任务轮；全栈 rig 装配共享 `linked_rig_testkit.py`） |
| `embodied_agent/gui/` | Web 路由、日志查看器/心跳/可见性、预检、服务状态、放置校正与航点区域接口（app/TestClient 装配走 `gui/conftest.py` 共享 fixture，#683） |
| `embodied_agent/infra/` | 分级日志装饰器与 lm_studio 锁（基础设施） |
| `embodied_agent/net/` | TCP 行协议客户端 |
| `embodied_agent/speech/` | 语音全链路（ASR/TTS/VAD/唤醒/会话/协议/eai_bridge/服务管理；模型文件类 skipif 为环境在线性守卫，已注释登记依赖资源（#686）） |
| `embodied_agent/vision/` | 视觉链路（OpenCV 检测、Homography schema v2 目录/用途层/无回退、后端协议、多采样、GUI 标定 API 集成与数据集回归；`vm/` 子包镜像 src `vision/vm/`：VmClient/适配器/断线重连，VM 协议策略测试随迁 `vision/vm/test_vm_protocol.py`（#931）；数据集类测试守卫已登记（#686）） |
 | 视觉链路（OpenCV 检测、Homography schema v2 目录/用途层/无回退、后端协议、多采样、GUI 标定 API 集成与数据集回归；`vm/` 子包镜像 src `vision/vm/`：VmClient/适配器/断线重连，VM 协议策略测试平铺本目录；数据集类测试守卫已登记（#686）） |
| `simulator/` | 仿真世界模型测试（原 tests_simulator/ 并入，issue #528；e2e 装配联调/面板端点/渲染/布局存档/panel_js node 单测；详见 tests/simulator/README.md）。**WebGL 渲染语义测试在 `simulator/render/webgl/`**（`test_webgl_renderer.py`/`test_pathtrace_renderer.py`/`test_vision_webgl.py`/`test_webgl_available.py`（#925 能力探测：硬件 raster/pathtrace、SwiftShader raster、软件渲染器 pathtrace 物理排除、raster 硬件→SwiftShader 降级链）真实 headless Edge 出图 + `test_protocol.py` 纯数学；`render_testkit.py` 提供 FakeJpegRenderer 等共享替身）。**skipif 登记（#752 WebGL，环境在线性例外）**：真实 WebGL 出图测试以 `render_testkit.webgl_available()`（playwright 可 import 且系统 Edge 存在）为守卫，无浏览器/GPU 环境（CI、他机）跳过——依赖资源为「playwright + 系统 Edge（Windows 标配）+ 独显 GPU」，真机部署机有 Edge；本地带 extras 同步后必跑。runner 集成测试（test_sim_cli 三件套起停清理/布局恢复）经 run_sim 的 capture_renderer/panel_renderer 注入缝用 FakeJpegRenderer，无浏览器环境也跑（不再被门控）；panel_js/lights.test.mjs（#795 双光源正交性）动态 import vendor three（已入库 git 跟踪），vendor 缺失时整体 skip（node:test skip 守卫）；test_mount_config 面板帧预览分辨率接线验证真 WebGL 渲染器接线，保留 skipif。tests/embodied_agent/e2e/ 联动三件套（test_assembly_smoke / test_task1_linked_flow / test_task2_linked_flow，linked_rig_testkit 起 WebGLRenderer + 面板托管出图页）同一守卫整体 skipif。**GPU 并发串行化（2026-08-24；#926 统一 render_gpu 组）**：上述真 headless Edge 出图测试（render/webgl 四个文件 + e2e 三个文件）与 OptiX GPU 测试全部打 `pytest.mark.xdist_group("render_gpu")`，配合 pyproject addopts 的 `--dist loadgroup` 收敛到单一 worker 串行（WebGL/OptiX 两 adapter 不并发抢独显）——多个浏览器并发抢独显会互相拖超时（路径追踪着色器编译 ~10s 尤甚），未标记测试照常多 worker 负载均衡。测试基建：`start_panel_server` 起面板服务（静态托管 capture.html + 任务卡 API），WebGLRenderer.page_url 指向它。**渲染后端选择/探测（#925）**：`render/test_selection.py` 选择矩阵（严格/降级/后端故障不 fallback/清理）纯注入 probes/factories 全环境可跑；`render/optix/test_optix_available.py` 探测分类（缺包/无驱动/无设备/非 sm_120/驱动过老→unavailable，坏 wheel/异常/非法数据→SimulatorError）注入 fake `simulator_optix` 模块 CI 安全；`render/optix/test_optix_params.py`/`test_optix_renderer.py` 需要 optix extra 的 wheel Python 门面（`find_spec("simulator_optix")` 守卫整体跳过，未装 optix extra 的普通 CI 不跑——选择矩阵与 WebGL 降级测试不受影响）。**共享渲染契约与 OptiX GPU 闸（#926）**：`render/contract.py` 是 WebGL/OptiX 单点业务契约（形状/无副作用/生产 ColorDetector 六色各恰 1/双光源正交/材质档只影响对应 surface/畸变方向对拍 project_camera——非收集文件，helper 供三处消费），`render/webgl/test_webgl_renderer.py`（raster）与 `test_pathtrace_renderer.py` 收敛为「契约 + WebGL 专属」（旧六节重复断言已删）；`render/optix/test_optix_gpu.py` 以 `optix_available()` skipif + `pytest.mark.optix_gpu` 在真 wheel + sm_120 上跑契约与四档性能矩阵（#961：含 full_resolution，统一红线 mean ≤200ms/P95 ≤220ms，optix_gpu 快速通道标记）+ full_resolution 纹理稳态/换图交替闸；`test_panel_optix_profile.py`（#961）锁 OptiX 档位 4 端点与切换服务（路由 422/409、候选先就绪再换入、并发切档拒绝、close/replace 竞态不泄漏不复活、事件循环不被阻塞），纯替身全环境可跑 |
| `robot_protocol/` | robot_protocol 中立协议底座直测（pose 姿态数学：四元数/RPY/旋转矩阵 + RobotPose 序列化指纹/挡位归一化，原 protocol/ + infra/test_robot_protocol.py 收编） |

## 约定

- 新增测试文件放入对应功能目录，不要放在 tests/ 根目录。
- `tests/embodied_agent/agent/step_testkit.py` 是 agent step 级共享测试工具：生产深模块窄构造工厂（`make_follower`/`make_searcher`/`make_executor`/`make_prior_builder`）+ 记录型 I/O 替身 + 会话级 fake 家族（issue #682：补偿会话 `FakeCompensation*`、放置校正会话 `FakePlacement*`、运动目录 `FakeRobotService`，场景常量随迁，行为分叉保留不强行合类；#697 期 2 起 `MockAI` 与 `drive_orchestrator` 自 test_agent_flow 迁入，orchestrator 级 AI fake 与事件链驱动跨目录共用）。命名用 `step_testkit` 而非 `conftest`，避免被根 `tests/conftest.py` 同名遮蔽；agent 测试装配深模块一律复用这些工厂，不再各自复刻（#720 后 compensation/placement 会话测试迁入 `calibration/` 目录，经 sys.path.insert 跨目录复用本模块，fake 家族不拆分）。
- `tests/embodied_agent/e2e/linked_rig_testkit.py` 是联动 e2e 全栈装配单一事实来源（#697 期 2）：仿真机械臂/视觉双服务端（共享 SimWorld）+ 相机模型真值发布 + 真实客户端与服务对象（RobotService/VisionService/OpenCV 后端/WaypointManager）一体化搭建，e2e 目录内测试装配一律复用本 rig，不再各自复制装配代码；相机模型合成经 `tests/simulator/camera_ground_truth_testkit.py` 跨目录复用（期 1 先例）。
- `tests/embodied_agent/agent/testkit_data.py` 是 agent 测试数据单一事实来源（issue #575 首批）：点位名/位姿/fake 子点位只在此定义一次，step_testkit 装配与测试断言共用同一份符号。生产拥有的名字从生产常量 import 派生不重写——区主观察位经 `AREA_MAIN_STATIONS`，生产航点名常量全部经 `robot_protocol.waypoint_names` 派生（#578 收 SCENE_OBS 等、#618 补 home/spare_*，#679 下沉底座）；fake 子点位名经生产公式 `sub_station_name` 派生（公式锁在 `test_observation_stations.py`，#618：改名实验时该文件红为合法红）。测试引用点位名/位姿一律经此模块符号，不再手打字面量。
- `tests/simulator/sim_testkit_data.py` 是 simulator 测试数据单一事实来源（issue #607）：航点透传标签 `SOURCE_AREA_OBS`/`TARGET_AREA_OBS` 只在此定义一次，simulator 测试引用一律经此符号。名字为 building 侧生产航点常量的仿真镜像，受依赖方向约束（simulator 不依赖 embodied_agent）不做 import，改名需人工对齐；命名加 `sim_` 前缀避免与 agent 侧 `testkit_data` 同名遮蔽（step_testkit 同款先例）。
- `tests/embodied_agent/gui/payloads.py` 是 gui 测试请求体单一事实来源（issue #595 试点）：每个端点族一个工厂函数（`f(...核心语义参数..., **overrides)` 返回 dict），工厂实例化生产 Pydantic 请求模型并 `model_dump()`——字段名与字段默认值由生产模型单点拥有（改字段名/默认值只动模型，测试自动跟随），`overrides` 覆盖/追加个别字段（`{**Model(...).model_dump(), **overrides}`）。gui 路由测试的 HTTP 请求体一律经 payloads 工厂产出，不再手写 dict。
- `tests/embodied_agent/vision/color_testkit.py` 是 vision 测试颜色名单一事实来源（issue #611）：中文色名锚点（`ZH_RED` 等，测试侧唯一定义处）＋英文色名自生产 `robot_protocol.colors.ZH_TO_EN` 派生（#678 下沉底座，`vision/colors.py` 已删）（`EN_RED` 等，生产改名自动跟随）＋英文六色全集（`COLORS_EN`）。测试引用颜色名一律经此模块符号，不再手打字面量；数据集真值契约（检出数/像素/容差/照片名）不进本模块，留在各测试文件。
- `tests/embodied_agent/calibration/calibration_session_testkit.py` 是标定会话共享 I/O 替身单一事实来源（issue #682；#720 随 homography/plane 会话测试迁入 calibration 目录）：homography/sweep / plane/session 两会话测试共用的 `FakeRobot`/`FakeWaypoints`/`FakePlacementMotion`/`FakeMotionManager`/`FakeVision`/`FakeContext` 与缺省点位映射。缺省映射取 plane 版语义，sweep 场景观察位（SWEEP_OBS 可达性几何）由测试侧显式注入映射；两会话测试装配一律经此模块，不再各自复刻。跨目录消费方（`vision/test_calibration_api.py`）经 sys.path.insert 复用。
- `tests/embodied_agent/calibration/testkit_verticality.py` 是垂直度会话共享替身单一事实来源（issue #647；#720 随垂直度域测试迁入 calibration 目录）：calibration 侧 `test_verticality.py` 同目录 import，gui 侧 `test_verticality_routes.py` 经 sys.path.insert 复用（同 camera_model_testkit 跨目录先例）。
- `tests/embodied_agent/speech/speech_testkit.py` 是语音客户端替身单一事实来源（issue #682）：`FakeSpeechClient` 合并原四处 mock 变体——Announcer 单测（auto_finish=False + hold/release 测 FIFO/打断 gate 语义）、step_testkit StepEnv（auto_finish=True 即发即完）、test_agent_flow（emit_wakeup/emit_asr 驱动事件链）、replay 回放栈（全 API）。跨目录引用经 sys.path.insert 后 import；测试里的语音客户端 mock 一律复用此类（可子类化覆盖时序），不再各自复刻。
- 目录名不得与 Python 标准库重名（如 logging → infra）。
- 真实 LLM 用例（`lm_studio_online` fixture）跨 xdist worker 互斥串行（issue #365，filelock 文件锁，锁文件在 `.pytest_cache/`）：本地 2B 模型被并发打会 400 terminated；OS 级锁随进程释放，worker 崩溃不留 stale 锁；离线 skip 路径不触锁，零成本。
- 单测试目标 <5s；硬上限 220s（已配 pytest-timeout，见 `pyproject.toml`
  `[tool.pytest.ini_options]` 的 `timeout = 220`，挂死的测试会被杀掉并 dump 栈）。

## 运行

```bash
# 全量
uv run pytest tests/ -v

# 按块快跑
uv run pytest tests/simulator/ -v
uv run pytest tests/embodied_agent/ -v

# 模块级快跑（目录镜像）
uv run pytest tests/embodied_agent/vision/ -v

# 快速通道：跳过 webgl_gpu/optix_gpu 串行组（真实出图文件的 GPU 串行组，日常迭代用；#902 落地、#926 加 optix_gpu）
uv run pytest -m "not webgl_gpu and not optix_gpu"

# testmon 增量（详见根 AGENTS.md 开发命令，#904）
uv run pytest --testmon
```

更多 uv 环境与依赖命令见根目录 [AGENTS.md](../AGENTS.md)「开发命令」一节。
