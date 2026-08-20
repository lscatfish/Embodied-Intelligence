# tests/ 模块指南

本目录是项目的全量 pytest 测试套件，按业务域分子目录组织。

## 子目录地图

按 src 三大顶层包分块：`embodied_agent/`（Agent 主控全量测试，内部按功能模块分子目录）、`simulator/`、`robot_protocol/`。

| 目录 | 覆盖范围 |
|------|----------|
| `embodied_agent/` | Agent 主控全量测试，内部按功能模块分子目录（见下表各行） |
| `embodied_agent/agent/` | Agent 编排流程、核心模块（config/pose/transform/intent）、机械臂 client/service/全局操作租约、VM 协议与客户端、六自由度放置校正数学与会话、AUBO/VM 冒烟服务 |
| `embodied_agent/ai/` | 大模型连通性（`test_ai_live` 需 LM Studio 在线，`test_ai_mock` 离线） |
| `embodied_agent/cli/` | CLI 服务入口冒烟（`test_serve_browser`） |
| `embodied_agent/data/` | 测试数据集（issue141 照片、kws_samples 唤醒词样本、pack4_task2 检测回归照片集——照片+颜色档案供 vision 回归；e2e 回放数据集待新采 #573/#590，相关测试带缺数据 skip 守卫） |
| `embodied_agent/debug/` | 调试路由（机械臂调试接口） |
| `embodied_agent/deploy/` | EAI_BOX 环境检测、部署包完整性与部署器（bridge_dist/.env 读写） |
| `embodied_agent/e2e/` | 端到端冒烟（装配流程） |
| `embodied_agent/gui/` | Web 路由、日志查看器/心跳/可见性、预检、服务状态、放置校正与航点区域接口 |
| `embodied_agent/infra/` | 分级日志装饰器与 lm_studio 锁（基础设施） |
| `embodied_agent/net/` | TCP 行协议客户端 |
| `embodied_agent/replay/` | 回放式测试管线骨架：全栈回放栈（VM/aubo 冒烟 + 真实业务服务对象）装配与 e2e 回放用例；实测数据集已退役待新采（#573），测试带缺数据 skip 守卫 |
| `embodied_agent/speech/` | 语音全链路（ASR/TTS/VAD/唤醒/会话/协议/eai_bridge/服务管理） |
| `embodied_agent/vision/` | 视觉链路（OpenCV 检测、Homography schema v2 目录/用途层/无回退、VM 适配、后端协议、多采样） |
| `simulator/` | 仿真世界模型测试（原 tests_simulator/ 并入，issue #528；e2e 装配联调/面板端点/渲染/布局存档/panel_js node 单测；详见 tests/simulator/README.md） |
| `robot_protocol/` | robot_protocol 中立协议底座直测（pose 姿态数学：四元数/RPY/旋转矩阵 + RobotPose 序列化指纹/挡位归一化，原 protocol/ + infra/test_robot_protocol.py 收编） |

## 约定

- 新增测试文件放入对应功能目录，不要放在 tests/ 根目录。
- `tests/embodied_agent/agent/step_testkit.py` 是 agent step 级共享测试工具：生产深模块窄构造工厂（`make_follower`/`make_searcher`/`make_executor`/`make_prior_builder`）+ 记录型 I/O 替身。命名用 `step_testkit` 而非 `conftest`，避免被根 `tests/conftest.py` 同名遮蔽；agent 测试装配深模块一律复用这些工厂，不再各自复刻。
- `tests/embodied_agent/agent/testkit_data.py` 是 agent 测试数据单一事实来源（issue #575 首批）：点位名/位姿/fake 子点位只在此定义一次，step_testkit 装配与测试断言共用同一份符号。生产拥有的名字从生产常量 import 派生不重写——区主观察位经 `AREA_MAIN_STATIONS`，生产航点名常量全部经 `robot.waypoint` 派生（#578 收 SCENE_OBS 等、#618 补 home/spare_*）；fake 子点位名经生产公式 `sub_station_name` 派生（公式锁在 `test_observation_stations.py`，#618：改名实验时该文件红为合法红）。测试引用点位名/位姿一律经此模块符号，不再手打字面量。
- `tests/simulator/sim_testkit_data.py` 是 simulator 测试数据单一事实来源（issue #607）：航点透传标签 `SOURCE_AREA_OBS`/`TARGET_AREA_OBS` 只在此定义一次，simulator 测试引用一律经此符号。名字为 building 侧生产航点常量的仿真镜像，受依赖方向约束（simulator 不依赖 embodied_agent）不做 import，改名需人工对齐；命名加 `sim_` 前缀避免与 agent 侧 `testkit_data` 同名遮蔽（step_testkit 同款先例）。
- `tests/embodied_agent/gui/payloads.py` 是 gui 测试请求体单一事实来源（issue #595 试点）：每个端点族一个工厂函数（`f(...核心语义参数..., **overrides)` 返回 dict），工厂实例化生产 Pydantic 请求模型并 `model_dump()`——字段名与字段默认值由生产模型单点拥有（改字段名/默认值只动模型，测试自动跟随），`overrides` 覆盖/追加个别字段（`{**Model(...).model_dump(), **overrides}`）。gui 路由测试的 HTTP 请求体一律经 payloads 工厂产出，不再手写 dict。
- `tests/embodied_agent/vision/color_testkit.py` 是 vision 测试颜色名单一事实来源（issue #611）：中文色名锚点（`ZH_RED` 等，测试侧唯一定义处）＋英文色名自生产 `vision.colors.ZH_TO_EN` 派生（`EN_RED` 等，生产改名自动跟随）＋英文六色全集（`COLORS_EN`）。测试引用颜色名一律经此模块符号，不再手打字面量；数据集真值契约（检出数/像素/容差/照片名）不进本模块，留在各测试文件。
- 目录名不得与 Python 标准库重名（如 logging → infra）。
- 需要真实模型文件的集成测试会自动跳过，无需 GPU 即可跑单元测试。
- 真实 LLM 用例（`lm_studio_online` fixture）跨 xdist worker 互斥串行（issue #365，filelock 文件锁，锁文件在 `.pytest_cache/`）：本地 2B 模型被并发打会 400 terminated；OS 级锁随进程释放，worker 崩溃不留 stale 锁；离线 skip 路径不触锁，零成本。
- 测试替身只许伪造 I/O（连接、拍照、运动下发），不得重写业务算法或位姿合成逻辑——fake 里复刻生产公式，等于让测试给自己的副本背书；生产逻辑难以在测试中复用时，应将其抽成不依赖 I/O 的独立模块供测试直接 import，而不是抄一遍。
- 单测试目标 <5s；硬上限 220s（已配 pytest-timeout，见 `pyproject.toml`
  `[tool.pytest.ini_options]` 的 `timeout = 220`，挂死的测试会被杀掉并 dump 栈）。

## 运行

```bash
# 全量
uv run pytest tests/ -v

# 按块快跑
uv run pytest tests/simulator/ -v
uv run pytest tests/embodied_agent/ -v
```

更多 uv 环境与依赖命令见根目录 [AGENTS.md](../AGENTS.md)「开发命令」一节。
