# tests/simulator — 仿真测试骨架

本目录是 `tests/` 单树三块中的 simulator 块（原 `tests_simulator/` 并入，issue #528）：
`pyproject.toml` 的 `testpaths` 已含本目录，`uv run pytest tests/` 即全量；单块快跑用显式路径
`uv run pytest tests/simulator/`。测试只依赖
`src/simulator/`（仿真世界/渲染器/机械臂 TCP 服务/视觉 TCP 服务）
与 `src/` 侧**真实**硬件客户端与服务对象（RobotClient / VmClient / RobotService /
VisionService），不在测试里复刻生产算法。

## 运行命令

```bash
# 单块快跑（全量仿真测试）
uv run pytest tests/simulator/ -v

# 单文件（端到端装配联调，issue #409 验收核心）
uv run pytest tests/simulator/test_e2e_assembly.py -v
```

## 测试基建

### 测试数据单一事实来源（`sim_testkit_data.py`，issue #607）

`tests/simulator/sim_testkit_data.py` 是 simulator 测试数据的单一事实来源（仿
agent 侧 `tests/embodied_agent/agent/testkit_data.py` 口径，issue #576）。当前只
收编仿真视觉服务的航点透传标签：`SOURCE_AREA_OBS` / `TARGET_AREA_OBS`（值
`source_area_obs` / `target_area_obs`，building 侧生产航点常量的仿真镜像，受依赖
方向约束不做 import）。测试引用航点名一律经此模块符号，不再手打字面量。命名加
`sim_` 前缀唯一化，避免与 agent 侧 `testkit_data.py` 在扁平 sys.path 上被全量收集
遮蔽（tests/AGENTS.md 的 step_testkit 先例）。

### 起三件套的 fixture

装配联调 fixture（`test_e2e_assembly.py::assembly_rig`）只起装配闭环需要的两个
TCP 服务端（机械臂 + 视觉），**共享同一个 `SimWorld`**：

```python
world = default_world(seed=_SEED)
renderer = PinholeRenderer(seed=_SEED)
robot_server = create_robot_server(world, "127.0.0.1", 0, time_scale=100.0, step_hz=2.0)
vision_server = create_vision_server(world, renderer, image_dir, "127.0.0.1", 0)
```

- `port=0` 由系统分配临时端口，启动后经 `server.port` 读取真值，再构造真实客户端对接。
- Web 面板不参与装配闭环（无观察需求），其覆盖见 `test_panel_app.py` 与
  `test_sim_cli.py`（后者经 `run_sim` 起完整三件套）。三件套一键启动的集成验证在
  `test_sim_cli.py::test_run_sim_full_stack_and_graceful_shutdown`。

### 种子约定

- `world` 与 `renderer` 各用独立 `random.Random(seed)`，互不污染；固定 `_SEED = 42`
  使布局、渲染噪声、释放落点微扰全部可复现。
- `time_scale=100` 压缩运动墙钟；`step_hz=2` 压低插值步数（Windows 上
  `asyncio.wait_for` 每步 ~5ms 定时器开销，与墙钟无关），两者叠加保证单测 <5s。
- `AppConfig` 显式置 `grip_settle_s / release_settle_s = 0`（仿真无真空/残压物理，
  settle 只是真机盲等时序）、`z_lower_m = 0`（仿真工作台在 z=0，覆盖真机 `.env` 的
  0.1m）、挡位 `FAST`。

### 标定层 ground truth 生成

标定层由仿真世界 ground truth 生成（复用 #406 路子，非复刻生产数学）：方块/槽色块
所在平面的 3×3 网格世界点经 `VirtualCamera` 投影得像素，与基坐标 mm 真值配对喂
**真实 `HomographyModel.calibrate`**。装配闭环全程驱动**真实 `RobotService` +
`VisionService(OpenCV 后端) + HomographyCatalog`**，测试侧只做
`find_tray → find_block → pick_at → place_at → confirm_placed` 编排。

## 测试纪律

- 图片 fixture 全部由渲染器/cv2 现场生成，不依赖 `data/`（已 gitignore）。
- 测试替身只伪造 I/O（连接、拍照、运动下发），检测/位姿合成/homography 数学一律
  走生产实现；fake 里复刻生产公式是红线（见根 `tests/AGENTS.md`）。
