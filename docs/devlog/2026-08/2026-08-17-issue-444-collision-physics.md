# 2026-08-17 issue #444：添加碰撞体积（全量重构，mujoco 3D 刚体动力学）

> 本文件为 issue #444 全量重构批次（`.scratch/issue-444-collision/` 下 7 张串行票）的共用开发日志，
> 每票施工后追加对应小节。分支 `feat/issue-444-collision-physics`（基于 sim @ 554773c）。
> GitHub 不可用期间仅本地提交、不开 PR；最终由主会话统一 PR 到 sim 并关联 #444。

## 背景

issue #444 要求方块/吸盘/板子之间补充碰撞体积。grilling 结论：现世界是 2.5D 解析模型
（`Block`/`Tray` 只有 x,y,yaw、方块无 z、板尺寸只在渲染层常量），互相穿透，与其打补丁
不如全量重构为 mujoco 全 3D 刚体动力学（ADR 0019）。全局共识、现状事实、票拆分见
`.scratch/issue-444-collision/README.md`。

---

## 票 01：ADR 落笔 + mujoco 依赖引入

**施工日期**：2026-08-17

### 修改文件

- `docs/adr/0019-simulator-3d-physics-mujoco.md`（新增，由主会话 grilling 写就，本票不改动）
- `pyproject.toml`：主依赖 `dependencies` 新增 `mujoco>=3.11`（插在 loguru 与 numpy 之间，保持字母序）
- `uv.lock`：`uv sync` 解析后新增 mujoco 3.11.0（含 cp313 轮子）及相关传递依赖
- `docs/devlog/2026-08/2026-08-17-issue-444-collision-physics.md`（本文件，新增）

### 依赖分组取舍说明

- pyproject 现有分组：主依赖 `dependencies` + 可选 extra `speech-bridge` / `vision` /
  `speech-pc` / `speech` / `dev`；**没有 simulator 专用 extra**（simulator 属主包一部分，
  hatch wheel 直接打包 `src/simulator`）。故 mujoco 按 ADR 0019 决策放**主依赖**，不新建 extra。
- 版本下限 `>=3.11`：以 cp313 轮子可用为准，实际解析到 3.11.0（2026-07-28 发布，含
  cp313 win_amd64 / macosx_11_0_arm64 官方轮子），与 ADR「mujoco 3.11.0 有官方 cp313 轮子」事实一致。
- pybullet（无 cp313 轮子，源码编译不可接受）与自写动力学均已排除，理由落 ADR 0019
  Considered Options，此处不重复。

### 测试结果

- `uv sync --extra speech --extra dev --extra vision`：成功，自建 `.venv`
  （worktree 无 .venv，gitignore 不随 worktree），未用裸 `uv sync`（遵守根 AGENTS.md 铁律）。
- `uv run python -c "import mujoco; print(mujoco.__version__)"`：`mujoco 3.11.0` 通过。
- `uv run pytest tests_simulator/ -v`：**88 passed**（11.09s；16 条 fastapi/starlette
  testclient 弃用警告，与本次改动无关）。无任何运行时行为变化（本票未改运行时代码）。
- `uv run ruff check src/ tests/ tests_simulator/`：**All checks passed!**

### 遗留问题 / 下一步

- 无行为性遗留。下一步为票 02：`physics` 引擎封装模块 + 最小场景 tick
  （`.scratch/issue-444-collision/issues/02-physics-engine-wrapper.md`）。
- 本批后续票若变更 `src/simulator/AGENTS.md` 文件地图/弹簧/吸附/放下/碰撞语义，需同步
  更新该模块文档（ADR 0019 Consequences 已声明）。

---

## 票 02：physics 引擎封装模块 + 最小场景 tick

**施工日期**：2026-08-17

### 修改文件

- `src/simulator/physics/__init__.py`（新增）：包导出与包 docstring（封装纪律 / 纯 Python 无 I/O 无 asyncio / 坐标约定）
- `src/simulator/physics/world.py`（新增）：核心服务对象 `PhysicsWorld` + 值对象 `ContactReport`
- `src/simulator/physics/ticker.py`（新增）：后台常驻步进薄驱动 `PhysicsTicker`
- `tests_simulator/test_physics_world.py`（新增）：票面 6 条 checklist + ticker 契约，共 13 个测试
- `src/simulator/AGENTS.md`：头部一句话定位与文件地图增补 `physics/` 条目（含引擎封装纪律）
- `docs/devlog/2026-08/2026-08-17-issue-444-collision-physics.md`（本文件，追加本小节）

### 功能点 / 设计取舍

- **对外 API**：`PhysicsWorld(timestep=0.002, seed=None)` 提供 `add_plane(name, size, pose, friction)` /
  `add_box(name, size, pose, density, friction)` / `bodies()` / `step(n=1)` / `timestep` / `sim_time` /
  `get_pose(name)` / `set_pose(name, pose)` / `set_velocity(name, linear, angular)` / `weld(a, b)` /
  `unweld(a, b)` / `contacts()`；`PhysicsTicker(world)` 提供 `start(hz)` / `stop()` / `running`。
- **封装纪律**：mujoco 原生对象（MjSpec/MjModel/MjData）不出包外签名与返回值，位姿复用
  `robot_protocol` 的 `RobotPose`（x/y/z 米 + qw,qx,qy,qz，与 mujoco w,x,y,z 顺序一致），
  接触用新值对象 `ContactReport`——`uv run python -c` 验收通过（公共 API 全程不碰 mujoco）。
- **步进**：固定内部 timestep（默认 0.002s=500Hz），`step()` 为纯同步原语（测试直接驱动）；
  后台演进走 `PhysicsTicker`（daemon 线程按 hz 周期 step，每次 tick 推进
  `round(1/(hz*dt))` 步近似对齐墙钟；默认不启动，03 票接管时再 start）。
- **建模**：mjSpec 程序化建模（add_plane/add_box 往内部 MjSpec 建几何，不引 MJCF XML）；
  惰性编译 + 结构变更（add_*/weld 新对）带状态（qpos/qvel/time/eq_active）重编译，对外无感。
- **weld 取舍**：首次焊某对刚体补建 weld 等式并带状态重编译，之后同对仅切换运行时
  `data.eq_active`；weld 是软（等式）约束——整体平移时相对位姿锁定到 ~1e-6，跨体传力拉扯
  有有限 compliance（`WELD_SOLREF=(0.0001,1)` 已取较硬值）——下游吸取（05 票）按此取舍。
- **contacts 取舍**（写进 docstring 契约）：报告正在接触/穿透的接触（过滤 mujoco 接近接触
  dist>0），每条含接触点（基坐标系）/法向（geom_a→geom_b）/穿透深度（>0）/法向接触力
  （上一步求解结果，静止无穿透趋近 0，仅供参考不做力学精度承诺）。
- **set_velocity 说明**：票面示例方法清单之外的引擎原语（list 为"如"非穷举），由本票
  checklist 2「水平速度滑动」自身需要引入，供测试注入初始速度，03+ 票也会用到。

### 测试结果

- `uv run pytest tests_simulator/test_physics_world.py -v`：**13 passed**（3.37s），
  覆盖：自由落体静止台面（顶面 z≈0.03）、水平推动滑动摩擦停下、确定性逐位一致、
  各方法契约（重名/空名/未知刚体/静态台面/自焊/unweld 未焊）、weld 相对位姿锁定 /
  unweld 恢复自由、contacts 报告方块-台面接触（法向 +Z、总法向力≈方块重力 0.027kg·g）、
  ticker start/stop 推进与幂等。
- `uv run pytest tests_simulator/ -v`：**101 passed**（88 既有 + 13 新增；6.57s；
  16 条 fastapi/starlette testclient 弃用警告，与本次改动无关）。本票与 `world.py`/`entities.py`
  完全隔离，未改其任何行为。
- `uv run ruff check src/ tests/ tests_simulator/`：**All checks passed!**
- 包外验收：`uv run python -c` 走公共 API（PhysicsWorld/PhysicsTicker/ContactReport）无需 mujoco。

### 遗留问题 / 下一步

- `PhysicsWorld` 与 `PhysicsTicker` 并发调用（tick 步进 vs weld/set_pose）未加锁，属未定义
  行为（已写进 docstring）；tick 默认关闭，03 票接管连续演进时再定并发策略。
- weld 软约束在跨体传力（如吸取拖拽）时的 compliance 精度，需在 05 票按吸取场景实测取舍。
- 下一步为票 03：实体 3D 化 + Plate 实体升格 + snapshot/renderer 适配。
