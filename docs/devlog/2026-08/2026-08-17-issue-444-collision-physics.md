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

---

## 票 03：实体 3D 化 + Plate 实体升格 + snapshot/renderer 适配

**施工日期**：2026-08-17

### 修改文件

- `src/simulator/physics/world.py`：并发策略定稿（内部一把 threading.Lock 串行化 step 与
  set_pose/set_velocity/weld/unweld 及 get_pose/contacts/sim_time 读操作）；删除过渡常量
  `BLOCK_HALF_EDGE`（实体尺寸单一来源在 entities.py，主会话 code-review 票 02 发现必办）
- `src/simulator/physics/ticker.py`：墙钟对齐改 accumulator 累积余数方案（主会话 code-review
  发现必办：`round(1/(hz*dt))` 在 hz=200/dt=0.002 时退化为 80% 速率）；单次累积上限防卡顿追赶
- `src/simulator/physics/__init__.py`：去掉 `BLOCK_HALF_EDGE` 导出
- `src/simulator/entities.py`：新增一等实体 `Plate`（297×210×6mm，`PLATE_HALF_X/Y/THICKNESS`
  常量单一数据源，原渲染层 TRAY_BOARD_* 退役）；`Tray` 持有 `plate`；`Block` 新增 `z`（底高）
  字段
- `src/simulator/world.py`：SimWorld 持有 PhysicsWorld（构造时建引擎场景：z=0 台面 +
  plate 刚体 + 每方块一刚体）；新增引擎视图读写路径（`block_pose`/`refresh_block`/
  `_sync_block_to_engine`/`_sync_plate_to_engine`/`set_block_pose`/`sync_entities_to_engine`/
  `step(n)`/`ticker`）；grip/release/`_sync_holding` 旧解析语义保持并把位姿镜像到引擎；
  `randomize_layout` 改引擎内 3D 不重叠（XY 拒绝采样 + 沉降 RANDOMIZE_SETTLE_STEPS）；
  `snapshot` 从引擎投影方块对外 x/y/yaw（字段一字不改）
- `src/simulator/renderer.py`：托盘板尺寸改读实体 Plate（渲染层常量退役）；方块从引擎读
  3D 位姿（新增 `_box_faces_3d` 任意旋转面片），去掉 GRIPPED 弹簧特判与 z=0 硬编码——
  「落槽方块画在 z=0」粗糙点由引擎位姿自然消解
- `src/simulator/web/app.py`：move_block 改走 `world.set_block_pose`；move_tray/move_workbench/
  reset 后 `sync_entities_to_engine()`
- `src/simulator/runner.py`：启动时 start 常驻物理 tick（`_TICK_HZ=200`），finally 里 stop
- `src/simulator/__init__.py`：导出 Plate 与 PLATE_* 常量
- `tests_simulator/test_world_model.py`：新增 4 个测试（落台面/板面 z、放歪翻倒、快照 schema
  对比、散摆 3D 不重叠）；`test_grip_containment_uses_block_yaw` 改用 `set_block_pose` 写引擎
- `tests_simulator/test_renderer.py`：新增落槽方块渲染板面高度测试；`test_empty_scene` 改用
  `set_block_pose`（引擎写路径）
- `tests_simulator/test_e2e_assembly.py`：`TRAY_BOARD_THICKNESS`（已退役）改引 `PLATE_THICKNESS`
- `src/simulator/AGENTS.md`：实体/Plate/snapshot/renderer/physics 并发小节同步

### 实体-引擎视图设计取舍

- **引擎 = 位姿唯一权威**：SimWorld 持有 PhysicsWorld；实体缓存的 x/y/yaw/z（工作台局部系 +
  底高）由引擎 3D 位姿投影得出。写入路径（裁判拖拽/release/randomize/吸附跟随）统一镜像到
  引擎 `set_pose`；读取路径（snapshot/renderer/grip 判定）从引擎投影回读（`refresh_block`）。
  `Block.z` = 底高（方块底面所在水平面）：台面 0、板面 0.006，翻倒时取最低角点 z。
- **grip/release 旧语义保持**（04/05 票接管）：吸附判定仍用解析弹簧，`_sync_holding`/release
  算出的方块位姿同步镜像到引擎——引擎与实体缓存一致，snapshot/renderer 从引擎读到同一位置。
  旧解析弹簧与引擎位姿的矛盾（如 live ticker 下被吸方块无 weld 会微下落）写入遗留问题。
- **工作台变换联动**：工作台 x/y/yaw 变化会改「工作台局部系 ↔ 基系」变换，方块/板的基系位姿
  须重镜像——web 的 move_workbench/move_tray/reset 均调 `sync_entities_to_engine()`。
- **ticker 不随 default_world 自动启动**：仅 runner（run_sim）启动，保证同种子布局可复现的
  `==` 快照断言不受后台线程时序干扰；测试用 `world.step(n)` 同步驱动。

### 快照对外字段 diff 核对

- `snapshot()` 顶层键 `base_origin/workbench/toolhead/blocks/tray/task_cards`、各节键、
  方块/槽/任务卡条目键与值类型**一字未改**（web 面板协议红线）。新增内部信息（z、翻倒姿态）
  只走实体/引擎读，不进对外字段。`test_snapshot_external_schema_unchanged` 结构对比测试守护，
  任何对外字段增删改都会红。

### 常量双源收口方式

- `physics/world.py` 的 `BLOCK_HALF_EDGE=0.015`（从 BLOCK_EDGE 复制）删除；方块半边长由
  SimWorld 建模时从 `block.edge`（BLOCK_EDGE 单一来源）传入引擎。
- 托盘板尺寸从 `renderer.py` 的 `TRAY_BOARD_HALF_X/HALF_Y/THICKNESS` 下沉为 `entities.Plate`
  常量，renderer 读实体、常量退役；`test_e2e_assembly` 改引 `PLATE_THICKNESS`。

### 并发策略

- PhysicsWorld 一把 threading.Lock 包住 tick 步进（step）与 set_pose/set_velocity/weld/unweld
  及 get_pose/contacts/sim_time 读操作（避免撕裂读），不过度设计；后台 PhysicsTicker 与 asyncio
  调用方线程并发安全。Ticker 改 accumulator：按实际墙钟累积仿真时长，每周期推进
  floor(累积/dt) 步并保留余数，平均仿真速率恒等于请求 Hz。

### 测试结果

- `uv run pytest tests_simulator/ -v`：**106 passed**（6.31s；16 条 fastapi/starlette
  testclient 弃用警告，与本次改动无关）。含票 02 的 13 个物理测试与新增 5 个票 03 测试：
  - `test_block_z_rests_on_table_and_plate`：落台面 block.z≈0、落板面 z≈0.006
  - `test_tilted_block_falls_over_and_snapshot_reflects`：放歪 → 翻倒躺平（up[2]≈0）+ 快照反映
  - `test_snapshot_external_schema_unchanged`：对外 JSON 结构 diff 为空
  - `test_randomize_layout_blocks_rest_non_overlapping`：散摆 3D 不重叠、z≈0
  - `test_block_in_slot_renders_on_plate_surface`：落槽方块渲染在板面（顶面 z=0.036）
- `uv run ruff check src/ tests/ tests_simulator/`：**All checks passed!**
- `uv run ruff format --check src/ tests/ tests_simulator/`：329 files already formatted

### 遗留问题 / 下一步

- **旧语义 grip + live ticker 的矛盾**：grip 保持解析跟随（`_sync_holding` 镜像到引擎），但被吸
  方块在引擎内无 weld，live ticker 运行时两次镜像之间方块会微下落（测试均为无 ticker 同步驱动，
  不受影响）。04/05 票吸取 = weld 约束接管后消解。
- 托盘板为动态刚体（0.374kg）：方块砸板可推动板（物理真实），后续票如需板固定再权衡。
- 裁判拖拽方块落点底高只按「板面范围 / 台面」二分（`_rest_z_for_xy`），未落槽但落在板上的
  情况与真实物理存在细微差异，属旧语义范围，05+ 票引擎化放置后自然收敛。
- 下一步为票 04：工具头与弹簧引擎化（move_flange 驱动）。

---

## 票 04：工具头与弹簧引擎化（move_flange 驱动）

### 改动文件

- `src/simulator/physics/world.py`：新增 `add_mocap`/`set_mocap`/`add_spring_slider`/`get_spring_compression`；
  `get_pose` 泛化到 mocap 运动学体与弹簧滑块子体；默认接触刚度 `DEFAULT_SOLREF=(0.005, 1)`
- `src/simulator/spring.py`：退役解析接触数学（`SuctionSpring.contact`/`SpringContact`），收缩为常量 +
  安装几何值类型（轴/安装点/无压缩尖/is_sealed）+ 引擎参数映射 docstring；新增引擎刚度/阻尼/碰撞柱半高常量
- `src/simulator/world.py`：`_build_toolhead` 建模工具头（法兰 mocap + 吸盘弹簧滑块 + 圆柱碰撞体）；
  `move_flange` 驱动 mocap + 斜坡沉降（`_drive_toolhead`）；`grip` 密封判定数据源换引擎（吸嘴尖/压缩量）；
  `_sync_holding` 参考点改引擎吸嘴尖；`snapshot.tip_base` 改引擎读（1e-6 舍入保证同种子逐位一致）
- `src/simulator/__init__.py`：摘除 `SpringContact` 导出（`SpringOverCompressionError` 保留供 robot_server 防御捕获）
- `tests_simulator/test_world_model.py`：spring/grip 测试逐条移植到引擎语义（`_descend_to` 悬停+垂直下压助手、
  `_engine_tip`/`_engine_compression` 读引擎）；倾角经 `default_world(mount=...)` 生效
- `tests_simulator/test_robot_server.py`：搬运断言容差 1e-9 → 1e-4（引擎吸嘴尖亚毫米噪声）
- `src/simulator/AGENTS.md`、`docs/adr/0019-simulator-3d-physics-mujoco.md`（增补票 04 节）

### 功能点

- 工具头 = 引擎 mocap 运动学体（法兰，无几何、由 move_flange 外部位姿驱动）+ 弹簧滑块子体（吸盘，
  沿吸盘轴滑动，携带 9mm 唇边圆柱碰撞体，关节带线性弹簧刚度 100 N/m/阻尼 1.5/行程限位 [−0.08, 0]）
- 弹簧引擎化：下压力 = 刚度×压缩量（单调递增）、长度沿弹簧方向压缩、安装倾角/下探保留为引擎模型构建参数
- 吸盘碰撞体：垂直圆柱（唇边直径 9mm），参与与方块/板子/台面碰撞
- `spring.py` 解析接触数学退役，仓库不留第二份弹簧数学（参数映射写进 docstring）
- `grip` 密封判定沿用「投影圆包含」几何规则，判定数据源换引擎（吸嘴尖位姿 + 压缩量）
- `move_flange` 对外签名语义不变，工作半径校验保留；位移超 5mm 细分子步 + 每子步 25 引擎步沉降弹簧

### 测试结果

- `uv run pytest tests_simulator/ -v`：**106 passed**（7.40s；16 条弃用警告无关）。新增/移植断言：
  - `test_spring_no_contact_when_flange_high`：悬高压缩量 0、尖在无压缩位（引擎读）
  - `test_spring_min_seal_boundary`：压缩量过 0.01 密封 / 跌破不密封（软接触 ~0.1mm 余量）
  - `test_spring_max_compression_boundary`：压块至 0.08 行程限位、继续下压有界（不再抛 SpringOverCompressionError）
  - `test_spring_tilt_shifts_tip_xy_and_compression`：倾角尖 XY 偏移与压缩语义对照解析模型（~0.2mm）
  - `test_grip_with_tilted_suction_uses_tip_position`：倾角用尖（mount 构造生效，不再事后改 toolhead.spring）
  - `test_grip_containment_boundary`（10.4/10.6mm）、`test_grip_containment_uses_block_yaw`、`test_grip_success_and_block_follows_flange`
- `uv run ruff check src/ tests/ tests_simulator/`：**All checks passed!**

### 遗留问题 / 下一步

- **运动插值钳制是 06 票**：吸盘下压方块接触是正常路径，钳制/超限事件日志留 06。
- **weld 吸取是 05 票**：grip 后 `_sync_holding` 手工跟随仍在（被吸方块在引擎内无 weld，live ticker 下两次镜像间会微下落）。
- **斜向深穿透方块会弹开轻量方块**：单步大位移斜穿方块时 mujoco 深穿透接触求解会弹飞方块；抓放下压一律垂直进行
  （robot_server 的 movel(hover) → DESCEND 口径），`_descend_to` 测试助手同口径。
- **弹簧参数（刚度 100 N/m/阻尼 1.5）为工程选值**：近临界阻尼防振铃，密封压缩 0.01 → 1N、抓取 0.02 → 2N，
  量级合理但非实物标定，真机实测可调（`simulator.yaml` 未暴露刚度/阻尼，如需走文件后续加键）。
- 下一步为票 05：吸取/放置引擎化（密封判定 + weld 约束）。
