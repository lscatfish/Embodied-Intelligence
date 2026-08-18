# src/simulator 模块化整理评审报告

- **日期**：2026-08-18
- **基线**：`sim` 分支 @ `131b420`（Merge branch 'building' into sim）
- **范围**：仅 `src/simulator/` 的文件组成与目录结构（不含跨模块行为变更）
- **诉求**：包根平铺文件太多，打开文件夹一眼看不到结构，希望按语义拆成子文件夹
- **结论先行**：顶层 16 个 .py 平铺可以按领域下沉为 6 个子包（`config/ world/ render/ motion/ net/ store/`，加上已有的 `physics/ web/`），顶层只留 `__init__.py / cli.py / runner.py`；但下沉前**必须先断开 world↔renderer 的循环依赖**（一处通用数学函数与三个任务卡常量错住在渲染层），建议拆成两个先后 issue 落地。

---

## 一、现状全景

### 1.1 文件清单（sim 分支实测行数）

| 文件 | 行数 | 角色（据 AGENTS.md） | 依赖（包内） |
| --- | --- | --- | --- |
| `world.py` | **1154** | SimWorld 聚合根：引擎投影/抓放/围栏/重物化/快照 | entities, errors, mount, spring, physics, camera(仅数学), ⟲layout, ⟲renderer |
| `renderer.py` | 510 | 服务端针孔软渲染器 | camera, entities, errors, ⟲world |
| `layout_store.py` | 371 | 布局存档（唯一文件 I/O 层） | entities, errors, world |
| `robot_server.py` | 314 | 机械臂 TCP 服务端（薄 adapter） | errors, motion_executor, world |
| `entities.py` | 231 | dataclass 实体（数据模型） | mount(默认值), spring |
| `motion_executor.py` | 223 | 运动执行器（deep module） | world |
| `mount.py` | 200 | simulator.yaml 配置加载 | errors, spring |
| `vision_server.py` | 193 | 视觉 TCP 服务端 | renderer, world |
| `runner.py` | 173 | 三件套一键编排 | 几乎全部 |
| `__init__.py` | 134 | 全量门面：再导出 12 个模块 50+ 符号 | 全部 |
| `camera.py` | 101 | 腕部虚拟相机（针孔投影）+ 通用数学 | entities |
| `spring.py` | 99 | 吸盘弹簧参数值类型 | （无） |
| `layout.py` | 95 | 默认布局工厂 default_world() | entities, mount, spring, ⟲world |
| `cli.py` | 90 | `embodied-sim` 入口 | mount, runner, settings, web |
| `settings.py` | 28 | 端口/image_dir 默认值 + .env | （无） |
| `errors.py` | 27 | 业务异常 | （无） |
| `physics/`（子包） | 848 | mujoco 引擎封装（ADR 0019） | 仅 robot_protocol |
| `web/`（子包） | 710+静态 | FastAPI 面板 + three.js 前端 | entities, errors, layout_store, motion_executor, mount, renderer, world |

（⟲ = 存在模块级循环，靠函数内延迟 import 掩盖，见 2.2）

### 1.2 包内依赖图（模块级 import，虚线为延迟 import 的环）

```mermaid
graph TD
    errors[errors] 
    spring[spring]
    settings[settings]
    mount[mount] --> errors & spring
    entities[entities] --> mount & spring
    camera[camera] --> entities
    world[world] --> entities & errors & mount & spring & camera & physics[physics/]
    world -.-> layout & renderer
    layout[layout] --> entities & mount & spring & world
    renderer[renderer] --> camera & entities & errors & world
    motion[motion_executor] --> world
    robot_server[robot_server] --> errors & motion & world
    vision_server[vision_server] --> renderer & world
    store[layout_store] --> entities & errors & world
    web[web/] --> entities & errors & store & motion & mount & renderer & world
    runner[runner] --> layout & store & motion & mount & renderer & robot_server & vision_server & settings & web
    cli[cli] --> mount & runner & settings & web
```

### 1.3 导入面（谁在消费 simulator）

- **包外生产消费方：零**。`src/embodied_agent/`、`tools/`、`tests/` 均不 import simulator（实测 grep）。
- 消费方只有：`tests_simulator/`（17 个测试文件）+ pyproject 入口 `embodied-sim = "simulator.cli:main"`。
- 测试是**双轨导入**：既有 `from simulator import (...)`（门面，5 个文件），也有 `from simulator.world import ...` 等深路径约 30 处（world 5、renderer 5、mount 6、layout 4、motion_executor 4、layout_store 3、robot_server 2、vision_server 2、spring 2、cli 2、web 2、physics 1）。

---

## 二、结构问题清单

### P1（核心诉求）：顶层 16 文件平铺，AGENTS.md 的分组叙述没有兑现到文件系统

`AGENTS.md` 文件地图已经在用清晰的语义分组描述这些文件——"世界数据模型（entities/spring/world/layout）"、"渲染（camera/renderer）"、"TCP 服务（robot_server/vision_server）"、"编排（runner/cli）"——但文件系统是平的。新人（和 agent）打开 `src/simulator/` 看到 16 个同名权重文件，必须读文档才能知道哪四个是"世界数据模型"。目录结构本可以自解释这份分组。

### P2（重组前置障碍）：三处依赖错位，其中两处已形成模块级循环

1. **world ⟲ renderer（真环）**：`renderer.py:44` 顶层 `from simulator.world import TABLE_HALF_EXTENT, TABLE_SURFACE_Z, SimWorld`；`world.py:1070-1071` 被迫在方法内延迟 `from simulator.renderer import CARD_HALF_X, CARD_HALF_Y, CARD_Z, TABLE_HALF_EXTENT`，注释自认"模块加载循环依赖，故方法内延迟导入"。根因是**任务卡几何常量（CARD_HALF_X/Y、CARD_Z）错住在渲染层**，而世界层的扶正/yaw 逻辑需要它们。
2. **world ⟲ layout（真环）**：`layout.py:22` 顶层 import SimWorld（工厂构造），`world.py:505-506` 在 `reset_to_default` 内延迟 import default_world，注释同样自认循环。这是"聚合根 ↔ 默认工厂"的语义环，两文件本就同属世界层。
3. **world → camera（单向但错位）**：`world.py:45` 顶层 `from simulator.camera import quaternion_to_rotation_matrix`——世界层为了一个通用四元数→旋转矩阵函数依赖了渲染层的相机模块。该函数是纯姿态数学，与相机无关；`robot_protocol.pose`（中立底座，定位就是四元数/RPY 姿态数学）反而没有它。

**为什么这是重组前置**：若先下沉子包，world/ 与 render/ 之间会留下**跨包循环**，比今天的同层循环更难读；先断环则 render/ → world/ 变成干净的单向依赖，子包边界即依赖边界。

### P3：`__init__.py` 134 行全量门面

再导出 12 个模块的 50+ 符号（类、工厂、常量、异常），任何符号移动都要同步这里；门面也让"从哪 import"失去信号（门面与深路径双轨并存，见 1.3）。

### P4（顺带发现，独立于重组）：entities → mount 依赖倒挂

`entities.py:16,179`：`camera_dx: float = CAMERA_DX_DEFAULT`——纯数据模型层 import 配置加载器只为取一个默认值。数据模型不该知道配置文件的存在。本报告不展开（非文件整理范畴），但重组把 mount 挪进 `config/` 后，这条 `world/ → config/` 的倒挂会跨包更显眼，建议随手修：默认值常量挪到 entities 自身（或 spring），mount 从 entities 取默认再校验。

### P5：测试双轨导入面

重组后约 30 处深路径 import 需要同步（详见 3.4 兼容策略，有一个命名技巧可以把 world 相关 5 处做成零改动）。

---

## 三、重组方案

### 3.1 前置：断环（先于目录下沉，单独成票）

| 动作 | 从 | 到 | 理由 |
| --- | --- | --- | --- |
| `quaternion_to_rotation_matrix()` | `camera.py:33` | `robot_protocol/pose.py` | 纯四元数数学归中立底座（ADR 0017 定位）；消费方 3 个（camera 自身、renderer、world），两个非相机消费方证明它是真 seam |
| `CARD_HALF_X/CARD_HALF_Y/CARD_Z` | `renderer.py` | `entities.py`（TaskCard 旁） | 任务卡几何常量与 `PLATE_HALF_X` 等实体常量同侪；消费方 world（扶正）、renderer、web/app.py |
| renderer 保留 re-export | — | `renderer.py` 转发 re-export | 沿用 `TABLE_HALF_EXTENT`（定义在 world、renderer 重导出）既有先例，web/app 与测试的 renderer 深导入零改动 |
| world 侧清理 | `world.py:45` 改从 robot_protocol 取数学；删 `:1070-1071` 延迟 import 改顶层从 entities 取 | — | 断开 world→render 方向，环消失 |

断环后：`world ⟲ layout` 保留不动（语义环、同层、有注释先例，重组后同包更无感）；`render → world` 单向干净。

### 3.2 分组方案 A（推荐）：按领域下沉 6 个子包

```
src/simulator/
├── __init__.py     # 根门面：保持 simulator.SimWorld 等旧导出全部可用（改自子包 re-export）
├── cli.py          # embodied-sim 入口（pyproject 路径不变）
├── runner.py       # 三件套编排
├── config/         # mount.py, settings.py        —— 配置入口（simulator.yaml / .env 端口）
├── world/          # entities.py, spring.py, errors.py, world.py, layout.py
│                   #    —— 世界数据模型 + 聚合根（无 asyncio；唯一环 world⟲layout 圈在里面）
├── physics/        # （已有）mujoco 引擎封装
├── render/         # camera.py, renderer.py        —— 针孔相机 + 软渲染器（→ world 单向）
├── motion/         # motion_executor.py            —— 运动执行器（TCP 与面板共用的深模块）
├── net/            # robot_server.py, vision_server.py —— 两个 asyncio TCP 服务端
├── store/          # layout_store.py               —— 布局存档（唯一文件 I/O 层）
└── web/            # （已有）面板
```

- 顶层从 16 个 .py 降到 3 个文件 + 8 个目录；打开任何一层，分层即文档。
- 依赖方向全部单向化：`config → world(仅常量) ← render/motion/net/store ← runner/cli`，physics 独立，web 消费各层。
- `motion/`、`store/` 是单文件子包：代价是多一层目录，收益是"运动语义层""持久化层"在文件系统上有显式席位（AGENTS.md 本来就是这么分层的）；若嫌碎，备选方案 B 把这两个文件留在顶层（见 3.3）。

### 3.3 方案 B（保守变体，供拍板）

与 A 相同，仅 `motion_executor.py` 与 `layout_store.py` 不建子包、留在顶层。顶层变成 5 文件 + 6 目录。适合"单文件不配包"的口味；但顶层又混入了两个语义层，且未来 motion 或 store 增文件时要二次搬家。

**决策点 D1**：A（全下沉）还是 B（单文件留顶层）。本报告推荐 A。

### 3.4 兼容与命名策略

- **`world/` 包内 `world.py` 的口吃问题**：`simulator/world/world.py` 难看，但**不建议改模块名**——子包 `world/__init__.py` re-export 全部公共符号后，`from simulator.world import SimWorld, TABLE_SURFACE_Z` **路径不变、语义从模块变包**，tests_simulator 里 5 处 world 深导入零改动。其余子包同理：`from simulator.render.renderer import ...`、`from simulator.config.mount import ...`。
- **根门面**：`__init__.py` 的 50+ 旧导出**全部保留**（改为从子包聚合 re-export），5 个用门面的测试文件与任何既有习惯零影响。是否进一步收敛门面（只导出 `SimWorld/run_sim/工厂` 等高频符号）是独立决策点 **D2**，本票不做、只保证兼容。
- **测试同步**：renderer 5 处、mount 6 处、layout 4 处、layout_store 3 处、motion_executor 4 处、robot_server/vision_server/spring/cli 各 2 处、web 2 处深导入按新前缀机械替换（world 5 处免改，见上）。tests 是唯一外部消费面（1.3 已验证），无第三方兼容负担。
- **入口与构建**：`pyproject.toml` 的 `embodied-sim = "simulator.cli:main"` 与 hatch `packages = ["src/simulator", ...]` 均不变；CI（tests_simulator job）不变。

### 3.5 迁移步骤（一个 PR 内完成，全部机械操作）

1. `git mv` 按映射表移动（保历史），新建 6 个子包 `__init__.py`（re-export 公共符号）。
2. 包内 import 前缀替换（`from simulator.world import` → `from simulator.world.world import` 或经子包门面；机械 sed 可完成，逐文件核对）。
3. 根 `__init__.py` 改为从子包聚合 re-export（导出集合不变）。
4. tests_simulator 深导入前缀替换（~25 处，world 免改）。
5. 文档同步：`src/simulator/AGENTS.md` 文件地图按新目录重写、`README.md`/`web/README.md`/`tests_simulator/README.md` 中路径引用、根 `AGENTS.md` 的 simulator 行描述（若提及文件名）。
6. 验收：`uv run pytest tests_simulator/ -v`、`uv run ruff check src/ tests_simulator/`（如配置覆盖）、`node --test "tests_simulator/panel_js/*.test.mjs"`、`uv run embodied-sim --help`。

---

## 四、issue 拆分建议

| # | 标题 | 性质 | 依赖 |
| --- | --- | --- | --- |
| 1 | sim: 断开 world↔renderer 循环与 world→camera 数学错位（重组前置） | 深化小票：2 个符号搬家 + 1 处延迟 import 扶正，独立可验收 | 无 |
| 2 | sim: 顶层 16 文件按领域下沉子包（config/world/render/motion/net/store） | 重组票：纯 relocation，含 D1（A/B 方案）、D2（门面收敛）决策点 | 前置 #1 |

> 附：P4（entities→mount 倒挂）未单独立票，已写入 #2 备注——做 `config/` 子包时顺手把 `CAMERA_DX_DEFAULT` 的默认值归属修正即可；若想单独治理再补票。

---

## 五、风险与不做的事

- **不拆 `world.py`（1154 行）**：它是引擎位姿/抓放/围栏语义的聚合根，拆分属于行为级重构，超出"文件整理"范围；子包化后 `world/` 目录已把它与其他 15 个文件区分开，导航痛点已解。
- **不改任何对外语义**：snapshot 字段、TCP 协议、面板 API、CLI 参数零变化；本重组应做到 `git diff` 里只有 import 行与文件路径。
- **风险集中在 import 遗漏**：靠全量测试（pytest + node）兜底；`src/` 内无其他消费方已验证。
