# tests/ 模块指南

全量 pytest 测试套件，按 src 三大顶层包分块：`embodied_agent/`、`simulator/`、`robot_protocol/`。

## ⚠️ 核心纪律（写/改测试前必读；常开指导票 #689）

1. **先判层再写**——分层模型与各层替身/数据/断言边界固定，同一生产数学只在一层锁（L0 锁数学后，L1/L2 只断行为，不再重复断言数值）：

   | 层 | 测什么 | 替身 | 数据来源 | 断言边界 |
   |------|------|------|------|------|
   | L0 纯数学单测 | 能力原子/纯函数 | 无替身，直接 import 生产数学 | 手工构造值 | 独立 oracle（如 cv2.projectPoints）或闭式解，禁复刻生产公式 |
   | L1 服务对象测试 | 服务对象高阶方法 | fake 只伪造 I/O 边界（TCP/WS/子进程/相机），复用生产数学与共享 testkit | 模块 testkit 单一事实来源 | 只断公开接口，禁 `._` 私有 |
   | L2 集成/回放 | 全栈装配（冒烟服务 + 真实业务服务对象） | 冒烟服务（tools/，业务代码经 TCP 接入，真假不可分） | 回放数据集 | 端到端结果 + 关键中间产物 |
   | L3 live/数据集回归 | 真实资源（LM Studio、真机照片、GPU 模型） | 无 | 真实采集 | 同 L1/L2 |

   （模块设计规范配套：[`docs/design/11-pluggable-module-spec.md`](../docs/design/11-pluggable-module-spec.md)——插拔的前提是接口稳定，测试只锁接口）

2. **断言只走公开接口**：测试不得读写生产对象的 `._` 私有属性/内部结构——锁死实现细节的测试会惩罚接口后面的一切重组，与插拔化直接冲突。存量锁私有的测试在对应模块插拔迁移时同 PR 改为接口断言（迁移必然触发其变红）；刻意锁装配关系的"接线锁"（如 `embodied_agent/agent/test_agent_wiring.py`）豁免，但须注释标明豁免原因。

3. **测试与数据同生共死**：依赖真实数据集的测试随数据集存亡——数据集退役则测试同批删除，不留 skip 僵尸；新数据集采集时随数据一起恢复。可本地构造的数据必须补环境创建环节，不加 skip。环境在线性例外（LM Studio 在线与否、浏览器/GPU 硬件与模型文件在不在、CI 无 GPU）：允许 skipif 守卫，但守卫条件与依赖资源须注释登记。单元测试无需 GPU 即可跑。

4. **替身只伪造 I/O，共享替身收敛 testkit**：fake 不得重写业务算法或位姿合成逻辑——复刻生产公式等于让测试给自己的副本背书；生产逻辑难以在测试中复用时，抽成不依赖 I/O 的独立模块供测试直接 import。**tools/ 侧冒烟服务同样受约束**：可 import `src/robot_protocol` 复用底座数学，禁止复制常量（如工作半径），防两处数值漂移。同模块复用的 fake 家族与测试数据收敛到模块级 testkit 文件（`*_testkit.py` / `testkit_data.py`，命名不用 `conftest`，避免与根 `tests/conftest.py` 同名遮蔽），同目录不得各自复制；新模块测试第一天就建 testkit；GUI 路由测试的 app/TestClient 搭建走 `embodied_agent/gui/conftest.py` 共享 fixture。

5. **裸 sleep 只允许两类**：`sleep(0)` 让权、会被 cancel 的行为挂起替身。等状态就绪一律 `wait_until`/`wait_until_sync`（显式条件 + 超时兜底，fixture 见 `tests/conftest.py`）；时序语义本体测试（退避/看门狗/心跳间隔）例外但须注释标明被测对象就是时间。

## 子目录地图

### embodied_agent/

| 目录 | 覆盖范围 |
|------|----------|
| `agent/` | 编排流程（test_agent_flow）、接线锁（test_agent_wiring）、核心模块、机械臂 client/service、运动枢纽（心跳租约/僵持自动释放）、config 持久化 golden 与热更、视觉服务、航点/workspace、AUBO lua TCP server 脚本 |
| `ai/` | AI 客户端：`test_ai_live` 需 LM Studio 在线；`test_ai_mock`/`test_ai_probe`/`test_ai_retry` 离线 |
| `calibration/` | 标定域纯测试：compensation（数学/经验/会话/归中/报告/存档）、placement（校正数学/迁移/会话）、verticality、homography sweep 会话/取消/可达性、斜角自检（数学 L0 + 会话集成，test_homography_selfcheck*.py，issue #1863）、plane 测量输入发布（test_plane_publish，#1878）、tool 会话（杯尖偏心双触，test_tool_session）、序列引擎与 store 标记、杯偏心；跨域集成（gui 标定路由/前端契约、agent 编排）归 `gui/`、`agent/` |
| `camera/` | 全局相机模块：`test_camera_model` 合成几何 L0、`test_camera_model_store` 持久化含字节级 golden；场景常数与投影 oracle 复用 `vision/camera_model_testkit.py` |
| `cli/` | CLI 服务入口冒烟（test_serve_browser） |
| `data/` | 测试数据集：issue141 照片、kws_samples 唤醒词样本、pack4_task2 检测回归照片集（真机照片 + 颜色档案，仅服务视觉检测回归，勿手工改动） |
| `debug/` | 机械臂调试路由 |
| `deploy/` | EAI_BOX 环境检测、部署包完整性与部署器（bridge_dist 日志/.env 读写） |
| `e2e/` | 端到端冒烟与任务主链路 L2 联动：冒烟主链路（真实 TCP 客户端 ↔ 仿真双服务端）+ 任务一/任务二 orchestrator 全栈真实服务对象联动（任务二以注册表全任务 done 的 ALL_DONE 收口）；全栈 rig 装配共享 `linked_rig_testkit.py` |
| `gui/` | Web 路由、日志查看器/心跳/可见性、预检、服务状态、垂直度/航点区域接口、前后端契约 |
| `infra/` | 基础设施：分级日志、lm_studio 锁、env 编辑、运行时关停、wait_until |
| `net/` | TCP 行协议客户端、HTTP 客户端工厂（共享 SSLContext）、语音服务端点值对象 |
| `speech/` | 语音全链路：ASR/TTS/VAD/唤醒/会话/协议/eai_bridge/服务管理；模型文件类 skipif 为环境在线性守卫，依赖资源注释登记 |
| `vision/` | 视觉链路：OpenCV 检测、Homography 标定、后端协议、多采样、GUI 标定 API 集成与数据集回归；`vm/` 子包镜像 src `vision/vm/`（VmClient/适配器/断线重连/协议策略） |

### simulator/

详见 [AGENTS.md](simulator/AGENTS.md)。仿真世界模型测试：e2e 装配联调、面板端点、渲染、布局存档、panel_js node 单测。

- **渲染测试分层**：`render/webgl/` 四件（`test_webgl_renderer`/`test_pathtrace_renderer`/`test_vision_webgl`/`test_webgl_available`）真 headless Edge 出图，`test_protocol`（出图协议纯数学 L0）/`test_texture_sync`（L1 fake browser）/`test_webgl_fallback`（L1 probe 注入，webgl_available 分级降级编排，#1150）无需浏览器；`render/test_selection.py` 选择矩阵与 `render/optix/test_optix_available.py` 探测分类纯注入、全环境可跑；`render/optix/test_params.py`/`test_optix_renderer.py` 需 optix extra（`find_spec("simulator_optix")` 收集期守卫，纯 Python 无 GPU）；`render/optix/test_optix_gpu.py` 在真 wheel + sm_120 GPU 上跑契约与四档性能矩阵（红线 mean ≤200ms / P95 ≤220ms）；`render/contract.py` 是 WebGL/OptiX 单点业务契约（形状/无副作用/六色检出/双光源正交/材质档/畸变方向），两 adapter 的 GPU 测试经 `assert_renderer_contract` 消费（`sample_hsv` 像素采样原语公开，e2e 九色锁色测试跨树复用），非 pytest 收集文件。
- **skipif 登记（环境在线性例外）**：WebGL 出图测试以 `render_testkit.webgl_available()`（playwright 可 import 且系统 Edge 存在）为守卫，依赖资源为 playwright + 系统 Edge（Windows 标配）+ 独显 GPU，无浏览器/GPU 环境（CI、他机）跳过，本地带 extras 同步后必跑；OptiX 出图测试以 `optix_available()` 为守卫，依赖 optix extra wheel + sm_120 GPU；`e2e/test_bj1_layout_rig.py` 的 B 层慢测另依赖主仓库 `runtime_config/`（gitignored 真机示教本地资产，经 `default_runtime_config_root()` 解析：环境变量 `EMBODIED_RUNTIME_CONFIG` 显式指定或缺省 `git rev-parse --git-common-dir` 定位），缺失整组 skip（#1850，口径同 webgl 门控）；`e2e/test_bj1_layout_rig.py` 全模块（含 A 层 4 个纯逻辑快测——虽无渲染仍与 B 层同门控）以 `webgl_available()` 模块级 skipif 整组跳过（用户裁决 2026-09-18：#1849 链新增 e2e 包整体不进 CI，本地全量唯一验收）；`e2e/test_task2_sim_chain.py`（#1892 后续实机数据链，7 场景）同门控：webgl_gpu + render_gpu 组 + 依赖主仓库 `runtime_config/`（经 `default_runtime_config_root()` 解析，缺失整组 skip，口径同 test_bj1_layout_rig B 层）；`e2e/test_task2_partial_view.py`（#1917 拍不全 + 补充挂载点位，3 场景）同门控（webgl_gpu + render_gpu 组 + 依赖主仓库 `runtime_config/`）；panel_js 依赖 three vendor（`src/simulator/web/static/vendor/`，git 跟踪入库，fresh checkout 自带）；`lights`/`card_texture`/`post`/`camera_box` import three，以 vendor 在场为守卫、缺失整体 skip，其余 panel_js 测试零依赖纯逻辑。**GPU/e2e 用例不进 CI（用户裁决 2026-08-31）**：CI 永远 skip 这些用例，**本地全量是唯一验收口径**——改渲染/纹理/net/视觉链路的 PR 合并前必须本地跑过 `uv run pytest tests/ -q`（#923/#1014：此类回归只在本地可见）。
- **GPU 并发串行化**：真 headless Edge 出图测试（render/webgl 四件 + `test_e2e_assembly` + `test_mount_config` 面板帧预览 + e2e 联动三件套）与 OptiX GPU 测试统一打 `pytest.mark.xdist_group("render_gpu")`，配合 pyproject addopts 的 `--dist loadgroup` 收敛到单一 worker 串行（WebGL/OptiX 两 adapter 不并发抢独显）；未标记测试照常多 worker 负载均衡。conftest 的 `pytest_collection_modifyitems` 把 render_gpu 组前排起跑（#901：组名必须与 `xdist_group` 一致，曾因匹配旧组名 webgl_gpu 静默失效）；跨会话互斥由 conftest 两个互补粒度的 autouse 锁 fixture 承担——机器级 filelock（`%TEMP%/embodied-intel-render-gpu.lock`，路径必须机器固定，per-worktree `.pytest_cache` 跨树互不可见故不可用）：纯 GPU 模块（模块级 pytestmark 整模块编组，如 webgl 四件/optix/e2e）由 `_render_gpu_module_lock` 整模块持锁（罩住模块级 GPU 资源 fixture 的 prepare）；混合模块的函数级标记条目（如 test_mount_config 面板帧预览）由 `_render_gpu_item_lock` 按测试持锁（此类条目 GPU 资源必须函数内自持）。守卫走收集期登记的纯模块路径集（Stash），勿改回节点标记判定——function 级 xdist_group 标记在 Module 节点不可见会静默逃逸（#1180 评审 P1），亦勿改用 collection 钩子 add_marker(usefixtures) 挂载——Function 创建时 fixture 闭包已定型挂不上。GPU 串行长尾可经 `-m "not webgl_gpu and not optix_gpu"` 跳过（见「运行」；marker 名 webgl_gpu 是快速通道开关，与组名 render_gpu 是两个概念）。
- runner 集成测试（test_sim_cli）经 run_sim 的 capture_renderer/panel_renderer 注入缝用 FakeJpegRenderer，无浏览器环境也跑；`start_panel_server` 起面板服务（静态托管 capture.html + 任务卡 API），WebGLRenderer.page_url 指向它。

### robot_protocol/

中立协议底座直测：pose 姿态数学（四元数/旋转矩阵原语）+ 协议契约（`float()` 序列化指纹、RPY 往返、速度挡位归一化）。

## 共享 testkit 与数据单一事实源

- `embodied_agent/agent/step_testkit.py`：agent step 级共享测试工具——生产深模块窄构造工厂（`make_follower`/`make_searcher`/`make_executor`/`make_prior_builder`/`make_station_provider`）+ 记录型 I/O 替身 + 会话级 fake 家族 + `MockAI`/`drive_orchestrator`（orchestrator 级 AI fake 与事件链驱动，跨目录共用）。agent 测试装配深模块一律复用这些工厂，不再各自复刻；calibration/ 域测试经 sys.path.insert 跨目录复用，fake 家族不拆分。
- `embodied_agent/agent/testkit_data.py`：agent 测试数据单一事实源——点位名/位姿/fake 子点位只在此定义一次，step_testkit 装配与测试断言共用同一份符号。生产拥有的名字从生产常量 import 派生不重写（区主观察位经 `AREA_MAIN_STATIONS`，航点名经 `robot_protocol.waypoint_names`，fake 子点位名经生产公式 `sub_station_name` 派生，公式由 `agent/test_observation_stations.py` 锁定——改名实验时该文件红为合法红）。测试引用点位名/位姿一律经此模块符号，不手打字面量。
- `embodied_agent/e2e/linked_rig_testkit.py`：联动 e2e 全栈装配单一事实源——仿真机械臂/视觉双服务端（共享 SimWorld）+ 相机模型真值发布 + 真实 RobotService/VisionService/WaypointManager 一体化搭建；e2e 目录内测试装配一律复用，不各自复制装配代码；相机模型合成经 `simulator/camera_ground_truth_testkit.py` 跨目录复用。
- `embodied_agent/e2e/e2e_trace.py`/`judge_actions.py`：#1852 任务二 E2E JSONL 追踪写手（E2ETraceWriter + image_fingerprint）与安全裁判移动（JudgeAction + apply_judge_action + world_truth）——e2e 内 JSONL 留痕与台面扰动注入一律复用，不各自手写文件写/世界写入。
- `embodied_agent/e2e/trace_recorder.py`：e2e 共享记录型 logger（#1853 自 test_finals_assembly 私有类提升）——`TraceRecorder`（entries 元组 `(module, action, data)` + `entries_with(action_substring)` 查询），注入需要 logger 的生产服务（AgentContext / 标定会话）做诊断留痕；与 #1852 的 E2ETraceWriter（JSONL 文件落盘）职责不同；e2e 测试消费记录型 logger 一律复用此类。
- `embodied_agent/gui/payloads.py`：gui 测试请求体单一事实源——每端点族一个工厂函数（核心语义参数 + `**overrides`），实例化生产 Pydantic 请求模型并 `model_dump()`，字段名与默认值由生产模型单点拥有；gui 路由测试 HTTP 请求体一律经 payloads 工厂产出，不手写 dict。
- `embodied_agent/vision/color_testkit.py`：vision 测试颜色名单一事实源——中文色名锚点（`ZH_RED` 等，测试侧唯一定义处）+ 英文色名自生产 `robot_protocol.colors.ZH_TO_EN` 派生（`EN_RED` 等，生产改名自动跟随）+ 英文全集 `COLORS_EN`（#1812 扩为九色；托盘域测试请用 `TRAY_COLORS_EN` 锁定六色）；测试引用颜色名一律经此符号；数据集真值契约（检出数/像素/容差/照片名）留各测试文件。
- `embodied_agent/vision/vm/smoke_testkit.py`：vm 冒烟服务端测试装配单一事实源（#1836）——importlib 加载 tools vm_smoke_server 为模块级 `smoke`（全进程单次）+ `start_smoke_server`/`SmokeServerHandle` 起停收口；vm/ 目录测试消费 vm_smoke_server 一律经此模块，不各自加载。
- `embodied_agent/vision/camera_model_testkit.py`：camera/ 域测试的场景常数与投影 oracle（project/flange_pose）单一定义处。
- `embodied_agent/calibration/` 三个会话 testkit：`calibration_session_testkit.py`（homography/sweep 族会话共用的 Fake 替身与缺省点位映射，sweep 场景观察位由测试侧显式注入；plane 随 #1878 测量输入制无会话，不再消费）、`testkit_verticality.py`（垂直度会话替身，gui 侧 `test_verticality_routes.py` 经 sys.path.insert 复用）、`compensation_testkit.py`（补偿会话共享装配）；同目录 `conftest.py` 提供 VISION_BACKEND=opencv 的 AppConfig fixture。会话测试装配一律经对应 testkit。
- `embodied_agent/speech/speech_testkit.py`：语音客户端替身单一事实源——`FakeSpeechClient`（auto_finish 可控节奏、emit_wakeup/emit_asr 驱动事件链、calls/spoken/files 留痕），供 announcer 单测、agent 流程/step 装配、e2e 联动复用，可子类化覆盖时序；语音客户端 mock 一律复用此类，不各自复刻。
- `embodied_agent/net/tcp_line_testkit.py`：假 TCP 行协议服务端单一事实源（issue #1297）——`FakeLineServer` 句柄（生命周期/端口/close 取消挂起 handler）+ 行回显（HOLD 挂起/首连即断）、延迟断开、读一行后挂起、持连接探活、拒连端口；net/agent/vision 测试树经 sys.path.insert 跨目录复用，假 TCP 服务端一律经此模块，不各自手写 `asyncio.start_server` 循环。
- `simulator/sim_testkit_data.py`：simulator 测试数据单一事实源——航点透传标签 `SOURCE_AREA_OBS`/`TARGET_AREA_OBS` 只在此定义一次；名字为 final 侧生产航点常量的仿真镜像，受依赖方向约束（simulator 不依赖 embodied_agent）不做 import，改名需人工对齐；`sim_` 前缀避免与 agent 侧同名遮蔽。
- `simulator/sim_world_testkit.py`：simulator 世界操作测试共享助手（issue #1143，单一实现）——抓取几何常量与流程助手（`GRIP_Z`/`HOVER_Z`/`_down_pose`/`_descend_to`/`_grip_block`/`_tip_block_side`），曾在 tests/simulator 九处逐字复制；测试引用一律经此模块符号，改抓取/放倒口径只动本文件。
- `simulator/render_testkit.py`：渲染测试共享替身——`FakeJpegRenderer`、`webgl_available()` 守卫、`start_panel_server`；`simulator/camera_ground_truth_testkit.py`：相机模型合成真值（含 round-trip 自检）。

## 约定

- 新测试文件放入对应功能目录，不放 tests/ 根目录；目录名不得与 Python 标准库重名（如 logging → infra）。
- 真实 LLM 用例（`lm_studio_online` fixture，`tests/conftest.py`）跨 xdist worker 互斥串行：filelock 文件锁在 `.pytest_cache/`，OS 级锁随进程释放、worker 崩溃不留 stale 锁；离线 skip 路径不触锁。
- 单测试目标 <5s，硬上限 220s（pyproject `[tool.pytest.ini_options]` `timeout = 220`，挂死的测试被杀掉并 dump 栈）。

## 运行

```bash
# 全量
uv run pytest tests/ -v

# 按块/模块快跑（目录镜像）
uv run pytest tests/embodied_agent/ -v
uv run pytest tests/simulator/ -v
uv run pytest tests/embodied_agent/vision/ -v

# 快速通道：跳过 webgl_gpu/optix_gpu GPU 串行长尾（真实出图测试，日常迭代用）
uv run pytest -m "not webgl_gpu and not optix_gpu"

# testmon 增量（详见根 AGENTS.md「开发命令」）
uv run pytest --testmon

# e2e 定向：只跑改动面（单场景 20s~70s，替代 17min 全目录）
uv run pytest tests/embodied_agent/e2e/test_task2_sim_chain.py -k scene3 -q
uv run pytest "tests/embodied_agent/e2e/test_task2_partial_view.py::test_p1_source_area_partial_view" -q
```

**e2e 提速纪律（2026-09-24 用户反馈全量一轮 ~17min 太慢）**：

- **只跑受影响**：改动涉及哪条链就跑对应文件/场景（node id 或 `-k`）；**已跑过的场景不重复跑**
  （全量只在「改渲染/纹理/net/视觉链路」或发布前跑）；
- **依赖主仓 `runtime_config/` 的 e2e**（`test_bj1_layout_rig` B 层、`test_task2_sim_chain`、
  `test_task2_partial_view`、`test_task2_parsed_flow`）在**实机重示教/重标定后**几何锁会变——
  那种情况下只跑依赖组，并按新位重标定场景常量（做法见
  `docs/devlog/2026-09/2026-09-24-recheck-trust-reform.md`）；
- **GPU 组天然串行**（`render_gpu` 组，独显独占不可并行），长尾都在这里；纯逻辑层用
  `-m "not webgl_gpu and not optix_gpu"` 秒级通过；
- **结果缓存**：图池回归已有按源码/档案指纹的结果缓存（`pool_cache.py`）；新增重渲染回归
  可复用同型缓存思路（缓存 key 含被测源码字节，改码自动失效）。

更多 uv 环境与依赖命令见根目录 [AGENTS.md](../AGENTS.md)「开发命令」一节。
