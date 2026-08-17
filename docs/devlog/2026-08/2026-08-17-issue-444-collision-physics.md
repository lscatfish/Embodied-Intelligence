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

---

## 票 05：吸取/放置引擎化（密封判定 + weld 约束）

### 改动文件

- `src/simulator/physics/world.py`：weld 语义修正——mjEQ_WELD 参考位姿 = 编译时 spec 等式
  eq_data 编码（anchor + relpose，实测确认；缺省按 spec 初始位姿推算，对动态吸附是垃圾值）。
  改为**每次 weld 用当前运行时位姿显式计算参考**（anchor 取 name1 刚体中心、relpose 取两刚体
  相对四元数）写入 spec 等式并带状态重编译；`_structural_change` 新增 mocap_pos/quat 保留
  （否则任何结构性变更会把法兰弹回 spec 初始位姿）；新增 `_read_pose`/`_eq_id` 内部工具。
  明确不采用「改 spec 刚体位姿重定向」方案：改滑块 spec 位姿会连带改 slide 关节 qpos0，
  导致滑块实际位置漂移（实测排除）。
- `src/simulator/world.py`：`grip` 密封满足后 `physics.weld(吸盘滑块体 ↔ 方块刚体)`；
  `release` 删 weld + 给足沉降步数（`RELEASE_SETTLE_STEPS=500`=1s）自由落体落定后从引擎
  投影回读判定落点；删除 `_sync_holding`/`_grip_offset`/`_grip_flange_rz`/`_grip_block_yaw_base`
  全部手工跟随簿记与 `RELEASE_POS_JITTER`/`RELEASE_YAW_JITTER`/`_rng`；`move_flange`/`snapshot`
  不再调 `_sync_holding`；`randomize_layout` 持有时先 unweld。
- `src/simulator/__init__.py`：摘除 `RELEASE_POS_JITTER`/`RELEASE_YAW_JITTER` 导出。
- `tests_simulator/test_world_model.py`：release 断言去 jitter 改引擎精度（落槽心 1e-4）；
  新增 3 个碰撞/落体测试（板上放置支撑 z≈0.006、自由落体不穿透、横向撞板物理阻挡）。
- `tests_simulator/test_robot_server.py`：搬运断言去掉 `world._sync_holding()` 调用。
- `src/simulator/AGENTS.md`：吸附（weld 约束）/放下（自由落体无微扰）小节重写；实体视图小节
  写入路径去掉 `_sync_holding`。

### weld 接线方式与 solref 实测结论

- **接线**：`grip()` 密封判定（投影圆包含 + 引擎压缩量 ≥0.01）不变，满足后调
  `self.physics.weld(SUCTION_BODY, self.block_body(best))` 建约束；被吸方块的随动 / rz 旋转跟随 /
  参与碰撞全部由引擎约束与动力学承担，仓库不留第二份「被吸方块跟随」逻辑（`_sync_holding` 全删，
  验收标准达成）。`release()` 先 `unweld` 再沉降落定。
- **参考位姿重定向**：mjEQ_WELD 参考 = 编译时 eq_data（anchor + relpose）。每次 weld 用当前
  运行时位姿算 `anchor2 = R_sliderᵀ·(块中心 − 滑块中心)`、`relpose = q_block⁻¹·q_slider`，
  写入 spec 等式后带状态重编译（重编译只增不改，qpos/qvel/eq_active/mocap 全保留）。重抓取
  （同对再焊）更新既有 MjsEquality.data 再重编译。
- **solref 实测**：`WELD_SOLREF=(0.0001, 1)` 拖拽跟随实测块-滑块相对位姿保持 ~1e-6，
  满足既有 `test_grip_success_and_block_follows_flange` 的 1e-4 容差（该测试含 5mm 偏心 + rz 0.3
  旋转，即最严工况）。无需调参。
- **票 03 遗留矛盾消解**：weld 后引擎全权负责随动，live ticker 下被吸方块不再有两次镜像间微下落。

### 微扰取舍

- **去掉种子化落点微扰（±0.0005m/±0.5°）**。理由：①引擎是位姿唯一权威，释放落点由物理沉降
  决定，人工注位姿会与引擎打架；②引擎沉降已引入真实差异（释放高度、接触、摩擦导致的自然落点），
  且对干净垂直下落落点由 welf 姿态保持 + 重力精确决定（确定性）；③既有断言是上界，引擎精度
  远高于旧 jitter 界，断言不变不降敏感度。测试 `test_release_into_matching_slot` 断言收紧到
  落槽心 1e-4（比旧 jitter 界更严）。

### 密封判定几何规则与 ADR 0018 口径对照

| ADR 0018 口径（sim 分支既有） | 本票实现 | 一致 |
| --- | --- | --- |
| 吸嘴尖投影圆（唇边直径 9mm，半径 4.5mm）完全落入方块顶面 | `grip` 用 `_xy_within_square`（方块局部系，含 yaw），半宽 = edge/2 − SUCTION_TIP_RADIUS | ✓ |
| 判定参考点 = 吸嘴尖（倾角时 ≠ 法兰 XY 投影） | 参考点 = `physics.get_pose(SUCTION_BODY)` 引擎读吸嘴尖 | ✓ |
| 压缩量 ≥ 最小密封量 0.01 才可吸 | `physics.get_spring_compression(SUCTION_BODY) ≥ SUCTION_MIN_SEAL_COMPRESSION` | ✓ |
| 边界：10.4mm 可吸 / 10.6mm 拒吸 | `test_grip_containment_boundary` 逐条移植绿 | ✓ |
| 方块 yaw 参与包含判定 | `test_grip_containment_uses_block_yaw`（45° 偏 14/15mm）移植绿 | ✓ |
| 未吸到返回 None（正常业务结果，不报错） | `grip` 返回 None；压缩不足/投影未含均 None | ✓ |
| 重复吸取报错 / 空手释放报错 | GripperBusyError / EmptyGripperError 不变（`test_grip_twice_raises`/`test_release_without_holding_raises`） | ✓ |
| 落槽判定：`Tray.slot_at` 槽矩形、IN_SLOT/ON_TABLE 流转、允许放错颜色 | `release` 落定后 `slot_at` 判定不变（含放错色 `test_release_into_wrong_color_slot_allowed`） | ✓ |
| 跟随 rz 旋转语义（weld 后法兰转 rz，方块 yaw 跟上） | 引擎 weld 验证：`test_grip_success_and_block_follows_flange` 搬运后 yaw=0.3 断言 | ✓（改由引擎验证） |

### 测试结果

- `uv run pytest tests_simulator/test_world_model.py -v`：**32 passed**（3.18s）。含既有
  `test_grip_*`/`test_release_*` 全移植绿与新增：
  - `test_carry_contacts_plate_then_release_rests_on_plate`：板上非槽位放置，块底触板被挡，释放后 z≈0.006 不陷入
  - `test_release_free_fall_lands_without_penetration`：块底悬 ~2cm 松手，落台面 z≈0 不穿透
  - `test_carrying_block_into_plate_is_physically_blocked`：横向搬运撞板，块被板阻挡/推动板，不穿越到板另一侧
- `uv run pytest tests_simulator/test_robot_server.py -v`：**11 passed**（4.38s），抓放全流程适配绿
  （GRIP/RELEASE 幂等、错误路径不变）。
- `uv run pytest tests_simulator/ -v`：**109 passed**（7.55s；16 条 fastapi/starlette 弃用警告无关）。
- `uv run ruff check src/simulator/ tests_simulator/`：**All checks passed!**
- 单测试均 <5s。

### 遗留问题 / 下一步

- 被吸方块撞板会把板推动（0.374kg 动态刚体，碰撞力经 weld 传导；引擎物理真实，属「推动对方」），
  运动插值钳制（碰撞后截停法兰）是 06 票。
- 横向撞板时块与板侧存在动态穿透瞬间（接触求解与 kinematic 驱动竞争的瞬态），不影响放置主流程。
- 下一步为票 06：运动碰撞钳制 + 超限事件日志。

---

## 票 06：运动碰撞钳制 + 超限事件日志

### 修改文件

- `src/simulator/mount.py`：顶层节白名单重构——抽出共享 `load_sim_config`（文件读 + YAML 解析 +
  顶层节校验，全仓库唯一一份）；新增 `CollisionLimits` 值对象（max_penetration/max_contact_force）
  与 `load_collision_limits`（`collision` 节加载，负阈值拒绝）；顶层白名单加 `collision`。
- `simulator.yaml`：增补 `collision` 节（max_penetration=0.005 / max_contact_force=50.0，工程选值注释）。
- `src/simulator/world.py`：新增 `MotionCollision` 值对象（bodies/max_penetration/max_force/over_limit）
  与 `SimWorld.check_motion_collision()`（主动体参与的非预期接触 = 碰撞，含豁免判定与超限判定）；
  构造参数新增 `collision_limits`；常量 `MOTION_COLLISION_AXIAL_COS=0.7`。
- `src/simulator/layout.py`：`default_world` 透传 `collision_limits`（测试可注入小阈值触发超限）。
- `src/simulator/robot_server.py`：`_run_motion` 每步 move_flange 后调 check_motion_collision——
  碰撞则回退到碰撞前最后无穿透位姿并按到位语义回 OK；超限写 logger.warning（双方实体/量值/
  仿真时间）；模块 docstring 增补钳制语义与 SPRING_OVERTRAVEL 定性。
- `src/simulator/errors.py`：`SpringOverCompressionError` docstring 定性「协议保留字段，引擎时代不再触发」。
- `src/simulator/__init__.py`：导出 `CollisionLimits`/`load_collision_limits`/`MotionCollision`。
- `tests_simulator/test_robot_server.py`：新增 4 个碰撞钳制端到端测试（下探豁免 + GRIP、侧向撞方块、
  撞板截停 + 落板面、超限日志断言）。
- `tests_simulator/test_mount_config.py`：新增 6 个 collision 节加载测试（缺失/部分/未知键/负值/
  bool/与工具头同文件兼容）。
- `src/simulator/AGENTS.md`：文件地图 mount/world/robot_server 条目 + 关键语义新增「运动碰撞钳制」与
  「SPRING_OVERTRAVEL 定性」两小节。

### 功能点 / 设计取舍

- **钳制触发判定（预期内接触 vs 碰撞）**：`check_motion_collision` 只考察**主动体**（吸盘
  `toolhead_suction` + 当前持有/被吸方块刚体）参与的接触——方块静置台面等被动接触与运动钳制无关。
  **预期内豁免** = 主动体参与 + 接触法向沿吸盘轴向（点积绝对值 > 0.7）+ 弹簧压缩量 < max_compression
  （行程未压满）——下探被方块顶面顶住、空抓压台面/板面、放置块底触板均由弹簧物理吸收，不触发截停
  （测试 `test_descend_onto_block_top_is_exempt_and_grip_ok` 钉死：压缩 0.02 不截停、法兰精确到位、
  GRIP 成功）。**碰撞** = 其余主动体接触：侧向撞击（法向不沿轴向）、弹簧压满仍穿透、被吸方块撞板/
  撞方块（测试 `test_lateral_push_clamps_and_moves_block`/`test_carry_into_plate_clamps_*`）。
- **截停点选取**：碰撞后回退到**碰撞前最后无穿透位姿** = 上一步已提交且通过判定的插值位姿（写进
  `_run_motion` docstring）。20Hz 插值单步位移 ≤ 5mm（= MOVE_MAX_POS_STEP，运动时长模型保证），
  故一步内即钳制、穿透 ≤ 一步推进量；回退不引入新穿透（prev 已通过判定）。被推开的方块不会随回退
  复位（物理真实，测试断言「方块被推动」依赖此）。
- **超限事件**：`CollisionLimits(max_penetration=0.005, max_contact_force=50.0)` 进 `simulator.yaml`
  `collision` 节（mount.py 加载链路）。超限 = 碰撞接触穿透 > 阈值 或 法向力 > 阈值；只写 robot_server
  logger.warning（双方实体名/穿透/法向力/仿真时间），协议侧仍按到位语义回 OK（ADR 0019 决策 5）。
- **正常吸取路径不误伤**：下探被方块顶面顶住（压缩 0.02 < 行程 0.08）豁免不截停；只有弹簧压满仍穿透
  或侧向撞击才钳制——边界由 `test_descend_onto_block_top_is_exempt_and_grip_ok` 与
  `test_lateral_push_clamps_and_moves_block` 双侧钉死。
- **机械臂连杆不建碰撞体**（ADR 0019 决策 10）：主动体/被动体都不含连杆，本票无臂体几何改动。
- **SPRING_OVERTRAVEL 定性（二选一，选 B）**：标为「协议保留字段，引擎时代不再触发」。理由：①本票把
  「弹簧压满」纳入碰撞钳制（轴向压满 = 碰撞截停回 OK），若同时回 SPRING_OVERTRAVEL 会使同一物理事件
  有两套应答语义，且与测试「下探被顶住 → 截停 → GRIP 成功」的**正常路径不误伤**要求冲突（正常下探
  深度不足压满不受影响，但放置/下探过深压满会误回错误码打断 agent 流程）；②零协议行为变化（死代码
  保持死，只加注释），符合本票最高红线；③异常类与映射保留供防御捕获（不删既有协议字段）。注释写进
  robot_server 模块 docstring + errors.py + AGENTS.md。
- **loguru 表述更正**：票面「只写 sim 内部日志（loguru）」为过时表述——sim 模块自 issue #449 起统一
  stdlib logging（cli.py 注释「sim 无 JSONL/GUI 消费者，不需要 loguru sink」），本票跟随现状用
  `logging.getLogger`，不引 loguru。

### 测试结果

- `uv run pytest tests_simulator/test_robot_server.py tests_simulator/test_mount_config.py -v`：
  **29 passed**（5.00s）。含新增 4 个钳制测试 + 6 个 collision 加载测试：
  - `test_descend_onto_block_top_is_exempt_and_grip_ok`：下探压缩 0.02 豁免，法兰精确到位，GRIP 成功
  - `test_lateral_push_clamps_and_moves_block`：侧向撞方块截停（法兰未到位、方块被推 10mm），move 回 OK
  - `test_carry_into_plate_clamps_then_release_rests_on_plate`：撞板截停（法兰未到位、块被板左缘挡住），
    垂直放置后 RELEASE 落板面（底 ≈0.006）
  - `test_collision_over_limit_logged`：小阈值注入触发超限，日志含双方实体/量值，move 仍回 OK
- `uv run pytest tests_simulator/test_world_model.py -q`：**32 passed**（既有抓放/碰撞/快照全绿，
  钳制未误伤）。
- `uv run pytest tests_simulator/ -v`：全量见下（本票完成时汇总）。
- `uv run ruff check src/simulator/ tests_simulator/`：**All checks passed!**

### 协议零改动自查（grep 核对记录）

- robot_server 响应字符串集合（grep `return "..."`）与改动前一致：`OK`/`ERROR,EMPTY`/`ERROR,IK_FAIL`/
  `ERROR,SPRING_OVERTRAVEL`/`ERROR,BAD_ARGS`/`ERROR,BAD_SPEED_GEAR`/`ERROR,UNKNOWN_CMD`/
  `ERROR,STOPPED`/`POSE,`/`MOTION_PROFILES`——**无新增错误码**。
- 钳制截停路径只回 `OK`（按到位语义），超限只写日志——**无新协议字段/事件**。
- `snapshot()` 对外 JSON 字段未改（本票未触碰 renderer/vision_server/web）；`CollisionLimits`/
  `MotionCollision`/`simulator.yaml collision` 节全部为 sim 内部配置/类型，不涉及任何 TCP/WS/HTTP。
- `SPRING_OVERTRAVEL` 只在既有防御映射处（robot_server line 255）出现，无新增触发路径。

### 遗留问题 / 下一步

- **低高度横向撞板必然落台面侧**：块底 < 板面（0.006）时撞板，方块被板左缘挡住后倾倒落台面（z≈0，
  物理真实——碰撞点靠近块底、力矩使方块翻倒）；「RELEASE 后停在板面」在同一测试中由垂直放置路径
  （块底触板豁免 → 落板面 z≈0.006）验证。若未来需要「横向撞板后仍保持直立并落板面」，需提高搬运
  高度并接受块底 ≥ 板面（此时为擦板顶豁免而非撞板截停），非本票范围。
- weld 软约束（WELD_SOLREF）在方块触板/撞板时存在毫米级 compliance（方块相对吸盘被顶开 ~2mm），
  属引擎物理真实，测试断言已按此取容差。
- 碰撞钳制只在 robot_server 运动插值路径生效；面板拖拽（set_block_pose）与 randomize_layout 不走
  插值，不参与钳制（引擎接触物理仍阻挡，无显式截停）——若需面板拖拽也钳制，属后续票。
- 下一步为票 07：vision_server 3D 适配 + 全量测试回归收尾。

---

## 票 07：vision_server 3D 适配核对 + 全量测试回归收尾

**施工日期**：2026-08-17

### 修改文件

- `src/simulator/physics/world.py`、`src/simulator/renderer.py`、`src/simulator/world.py`：
  **仅 ruff format 一次性清理**（票 06 review 交办的 4 处不合规：weld eq_data 列表逐元素展开、
  `_box_faces_3d` ups 推导式单行、`_build_toolhead` geom_quat 与 grip `_xy_within_square` 调用单行），
  纯格式、无语义变化，独立成提交（a334597）。
- `src/simulator/AGENTS.md`：vision_server.py 文件地图条目补「出图内容由 renderer 从引擎 3D 位姿渲染」；
  关键语义新增「视觉链路（票 07 核对定稿）」小节。
- `AGENTS.md`（仓库根）：simulator 一句话定位提及 mujoco 3D 刚体物理引擎封装 `physics/`。
- `docs/devlog/2026-08/2026-08-17-issue-444-collision-physics.md`（本文件，追加本小节与批次总结）

### vision 链路输入源核对结论（本票核心，逐项对照票面）

对 `vision_server → renderer → camera → world/physics` 全链路做了只读核对（不重设计），结论：**票 03 已把
渲染输入源切到引擎 3D 位姿，本票无功能性改码，核对项全部通过**：

- **CAPTURE 出图输入源**：`vision_server._capture` → `renderer.render_jpeg(world)` →
  `PinholeRenderer.render` → `_collect_faces`。方块经 `world.block_pose(block)`（= `physics.get_pose`，
  引擎 3D 位姿，含真实 z 与翻倒姿态）画全 3D 面片 `_box_faces_3d`；托盘板经实体 `Plate` 尺寸画在
  z=0..0.006（与引擎板刚体中心 z=0.003 一致）；槽色块画在 `plate.thickness + 0.0005`。
- **板面 6mm 高度差**：方块落槽由引擎物理停在块底 z=0.006（板面），渲染/检测随之正确；
  `test_renderer.py::test_block_in_slot_renders_on_plate_surface` 断言 `pose.z ≈ 0.021`（板厚+半边长）钉死。
- **检测输入源**：OpenCV 检测的输入是 CAPTURE 落盘的合成图，图由引擎位姿驱动 → 检测输入即引擎 3D 位姿；
  `test_e2e_assembly.py` 最终验收以 `confirm_placed`（放置后复测，块在槽内 6mm 高度）跑通。
- **针孔投影数学单一来源**：`camera.py` 的 `VirtualCamera.project/to_camera` 是投影单一实现；
  renderer/标定/测试均经它，本票未抄第二份投影公式（renderer 内联 uvs 是 issue #404 遗留且与
  project 契约不同——按面片近裁剪后投影，非本重构引入，未在收官票扩大改动面）。
- **相机五参数语义不变**：`mount.py`/`simulator.yaml` 的 camera_dx/dy/dz/rx/ry 未动；引擎化后工具头
  位姿含倾角，相机位姿随之正确（camera.py `view_from_toolhead` 用 `world.toolhead.flange` + 五参数）。
- **视觉对外检测输出协议不变 / 不新增翻倒检测**：`vision_server` 响应集（SUCCESS/FAILED/ERROR）与
  snapshot 字段均未改；方块翻倒后检测不到属合理行为（真实相机同样拍不到），无翻倒检测逻辑。
- **`_TRAY_FLOOR_Z`/`_PLACE_ANCHOR_Z`**（e2e 标定层高度约定）与引擎几何一致（板厚 0.006 + 槽色块
  0.0005 画层；块顶 0.036 + 弹簧静止长 0.06 的 anchor_z 元数据），标定层 ground truth 语义不变。

### 测试结果（全量回归）

- `uv run pytest tests_simulator/ -v`：**119 passed**（7.59s），16 条 fastapi/starlette testclient
  弃用警告（与本次无关）。重点验收全绿：
  - `test_e2e_assembly.py`：**6 方块按色入槽闭环**（真实 RobotService+VisionService 对仿真三件套
    跑 find_tray → find_block → pick_at → place_at → confirm_placed 全链；最终断言 6 块全部
    IN_SLOT 且 slot_at 颜色匹配）——本重构最终验收通过。
  - `test_vision_server.py`（CAPTURE/检测链路）、`test_renderer.py`（确定性/针孔数学/HSV/落槽板面）、
    `test_panel_app.py`、`test_sim_cli.py`、`test_robot_server.py`、`test_world_model.py`、
    `test_physics_world.py`、`test_mount_config.py` 全绿。
- `uv run ruff check src/ tests/ tests_simulator/`：**All checks passed!**
- `uv run ruff format --check src/ tests/ tests_simulator/`：**329 files already formatted**（含清理后）。
- 无任何 `pytest.skip` 式绕过（grep 核对 tests_simulator 无 skip）；无降低断言敏感度。

### 遗留问题 / 下一步

- 见下「批次遗留问题汇总」；本票自身无新增遗留。下一步为批次收尾：主会话统一 PR 到 `sim` 分支并
  关联 #444（GitHub 恢复后开启，届时给 #444 加 `completed` 标签、不关闭 issue）。

---

## 批次总结（7 票施工结果汇总）

> 分支 `feat/issue-444-collision-physics`（基于 sim @ 554773c），7 张票全部串行施工完成，本地提交、
> 未 push、未开 PR。全量测试与 lint 在每票完成时保持绿，收官票做最终回归（119 passed）。

| 票 | 标题 | 结果 |
| --- | --- | --- |
| 01 | ADR 0019 落笔 + mujoco 依赖引入 | ADR 已落 `docs/adr/0019`；pyproject 主依赖 `mujoco>=3.11`（cp313 轮子），`uv.lock` 更新 |
| 02 | physics 引擎封装 + 最小场景 tick | `src/simulator/physics/`（PhysicsWorld + PhysicsTicker + ContactReport），mujoco API 不出包，13 测试 |
| 03 | 实体 3D 化 + Plate 升格 + snapshot/renderer 适配 | 实体 = 引擎刚体视图；Plate 尺寸单一数据源；snapshot 对外字段一字不改（schema 测试守护）；renderer 从引擎读 3D 位姿 |
| 04 | 工具头与弹簧引擎化 | move_flange 驱动 mocap + 弹簧滑块；spring.py 解析接触数学退役为常量+安装几何值类型 |
| 05 | 吸取/放置引擎化 | 密封判定数据源换引擎 + weld 约束随动（`_sync_holding` 退役）；release 删 weld 自由落体 |
| 06 | 运动碰撞钳制 + 超限事件 | `check_motion_collision` + 截停回 OK（协议零改动）；`CollisionLimits` 进 simulator.yaml；超限只落日志 |
| 07 | vision 3D 适配核对 + 全量回归 + 文档收尾 | 视觉链路输入源核对通过（无需改码）；ruff format 一次性清理；119 全绿；AGENTS.md/devlog 收尾 |

### 批次遗留问题清单（按票汇总）

- **板体可被推动（票 03/05）**：托盘板为 0.374kg 动态刚体，方块砸板/被吸方块撞板可推动板（物理真实）。
  如需板固定属后续票。
- **斜向深穿透弹开轻量方块（票 04）**：单步大位移斜穿方块时 mujoco 深穿透接触求解会弹飞方块；抓放下压
  一律垂直进行（movel(hover)→DESCEND 口径 + 测试助手同口径）规避。若需斜向深穿稳，需更小子步（2mm）或
  提高接触刚度，非本批范围。
- **弹簧刚度/阻尼为工程选值（票 04）**：stiffness=100 N/m、damping=1.5 N·s/m 为近临界阻尼防振铃的工程
  选值，密封 0.01→1N、抓取 0.02→2N 量级合理但非实物标定；`simulator.yaml` 未暴露这两个键，真机实测如需
  调参走文件后续加键。
- **weld 软约束毫米级 compliance（票 05/06）**：方块触板/撞板时被顶开 ~2mm，属引擎物理真实，测试按此取容差。
- **低高度横向撞板必然落台面侧（票 06）**：块底 < 板面时横向撞板，方块倾倒落台面（z≈0，物理真实）；
  若需「撞板后仍直立落板面」需提高搬运高度（擦板顶豁免），非本批范围。
- **钳制只在 robot_server 运动插值路径生效（票 06）**：面板拖拽（set_block_pose）与 randomize_layout 不走
  插值、不参与截停（引擎接触物理仍阻挡）；若需面板拖拽也钳制属后续票。
- **renderer 内联 uvs 与 camera.project 属同一针孔公式（票 07 观察，非本批引入）**：issue #404 遗留的面片级
  投影内联与 `camera.project` 契约不同（面片近裁剪后整体投影、需要 cam_points 供深度排序），本批未在收官票
  扩大改动面；若需收口为单一公式调用可作后续小票。
- **mujoco 固定步长无随机源（票 02）**：`PhysicsWorld(seed=...)` 的 seed 为保留参数、当前不影响动力学
  （确定性由固定 dt 保证），供未来随机化特性预留。

