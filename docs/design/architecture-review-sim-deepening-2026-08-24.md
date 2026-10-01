# sim 深化评审：大模块下子模块设计的可执行规划（2026-08-24）

> 状态：2026-08-24 评审纪要，结论已落地（S1 `web/routes/` 路由子包、W1 `world/` 子模块拆分、W2 `robot_server.py` 命令分发表、W3 前端控制器拆层均已在代码兑现；评审基线为已冻结的 `sim` 分支）；现状以 `src/simulator/AGENTS.md` 与代码为准。

> 本文件即本仓库 GitHub 母 issue 的正文（评审输出以 MD 文档落档，不产出 HTML 网页）。
> 母 issue 只做索引与结论一行，方案与施工细节全部落在下方拆分的原生 sub-issue（GitHub 原生 issue，#737 已完成的 wayfinder 系列同款做法）。

- **日期**：2026-08-24
- **基线**：`sim` 分支 @ `37f42842`（2026-08-24 合并 building 后）
- **范围**：`src/simulator/`（仿真各大模块下的子模块结构），不改任何对外行为/协议/存档格式/面板 API
- **评审方法**：对每个候选改进点周围代码**全量通读**（非片段），结论精确到函数/方法级，保证拆出的 sub-issue 可由其他 AI 直接执行

---

## 一、评审结论先行

| # | 候选 | 强度 | 一句话 | 独立可执行 |
| --- | --- | --- | --- | --- |
| S1 | `web/app.py` 拆分 `web/routes/` 路由子包 | **Strong** | 1033 行单工厂（37 路由 + 14 请求模型 + 8 辅助闭包）→ 组合根 + PanelContext + 6 个域路由模块 | ✅ 纯搬迁，测试零改动 |
| W1 | `world/world.py` 模块化拆分 | Worth exploring | 1266 行聚合根按语义段落提取纯坐标变换子模块 + 常量簇归位 | ✅ 行为不变，导入面零改动 |
| W2 | `net/robot_server.py` 命令分发表 | Worth exploring | 10 命令 if 链 → 命令注册表（协议语义不变） | ✅ |
| W3 | `web/static/app.js` 前端控制器拆层 | Worth exploring | 1145 行（PumpAudio/点选拖拽/机械臂/调参区），抽取独立控制器件 | ✅ 但需人工浏览器验证（清单见 issue #487） |
| — | 不做清单 D1~D4（见第五节） | 反向确认 | 防止未来评审再提 | — |

**Top 推荐**：先做 **S1**（`web/app.py` → `web/routes/`）。理由：文件体量最大（1033 行单函数）、其余 6 个域路由各自已有清晰注释分区（搬迁即分区，不引入新设计决策）、纯 relocation 无行为风险、测试入口 `create_panel_app` 签名不变即全绿；且与仓库既有「大模块拆子包」先例完全同构（building 线 #839/#840/#842/#858 已多次成功，sim 线 #527 子包化、#752 渲染子包化同样是此模式）。

---

## 二、现状全景（全量通读核实）

### 2.1 sim 子包与文件体量（sim 分支实测）

| 子包 | 文件 | 行数 | 角色（据 AGENTS.md 与代码核实） |
| --- | --- | --- | --- |
| `world/` | `world.py` | **1266** | SimWorld 聚合根：引擎镜像/坐标换算/运动抓放/吸附判定/姿态干预/布局/快照 |
| `world/` | `entities.py` | 243 | 实体 dataclass + 几何常量 + Layout* DTO |
| `world/` | `layout.py` | 106 | default_world 默认布局工厂 |
| `world/` | `spring.py` | 99 | SuctionSpring 值类型 + 弹簧常量 |
| `world/` | `errors.py` | 27 | 业务异常 |
| `web/` | `app.py` | **1033** | create_panel_app 单工厂：37 路由 + 14 pydantic 模型 + 8 辅助 |
| `web/` | `static/app.js` | **1145** | 前端主控制器（事件→纯逻辑→摆场景）+ PumpAudio 泵音 |
| `web/` | `static/panel_logic.js` | 394 | 前端纯逻辑（node 单测） |
| `web/` | `static/scene/*.js` | ~1100 | 场景骨架/实体/灯光/材质/畸变/纹理 + pathtrace/ 引擎 |
| `web/` | `yaw_animator.py` | 125 | 旋转步进动画执行器 |
| `physics/` | `world.py` | 723 | PhysicsWorld（mujoco 封装，单锁状态机） |
| `physics/` | `ticker.py` | 103 | 后台步进薄驱动 |
| `config/` | `mount.py` | 413 | simulator.yaml 加载/保存（6 loader + 2 saver + 3 dataclass） |
| `config/` | `settings.py` | 28 | 端口/image_dir 默认值 |
| `motion/` | `motion_executor.py` | 223 | 运动执行器（deep module） |
| `net/` | `robot_server.py` | 336 | 仿真机械臂 TCP 薄 adapter |
| `net/` | `vision_server.py` | 202 | 仿真视觉 TCP 薄 adapter |
| `store/` | `layout_store.py` | 371 | 布局存档（唯一文件 I/O 层） |
| — | `runner.py` | 288 | 三件套编排（组合根） |
| — | `cli.py` | 91 | embodied-sim 入口 |

### 2.2 已确认的「好」边界（本评审不动的）

- `motion/motion_executor.py`：deep module，语义单一（五档时长/slerp/碰撞钳制/串行锁/STOP），界面窄（move_to/stop/busy），**不动**。
- `store/layout_store.py`：唯一文件 I/O 层，世界层保持无 I/O，sniff_image_ext 全仓库唯一，**不动**。
- `physics/world.py`：单锁状态机 + clear_scene 保持对象身份，内部段落清晰（场景构建/步进/位姿/约束/接触），**不做**结构拆分（理由见 D2）。
- `render/camera.py`（投影数学单一来源）、`render/webgl/`（渲染唯一实现）、`runner.py`（组合根）：**不动**。
- `config/mount.py`：6 个 loader 语义各异（差异在校验语义不在样板），**不做**样板收敛（理由见 D3）。
- Agent 侧（`src/embodied_agent/`）不在本评审范围（其路线图已有 #819 收口）。

---

## 三、候选 S1：`web/app.py` → `web/routes/` 路由子包（Strong）

### 3.1 Problem

`create_panel_app` 是**单个函数承载全部面板 HTTP 层**的浅模块形态：文件 1033 行 = 37 个路由 handler + 14 个 pydantic 请求模型 + 8 个辅助函数（`_view`、`_surface_materials`、`_current_mount`、`_mount_dict`、`_distortion_dict`、`_find_card`、`_sniff_image_media_type`、`_simulator_error_handler`）全部闭包在工厂内。新增/维护一个端点必须打开这 1033 行滚到对应注释分区；端点与端点的共享依赖（`scene_lock`/`yaw_animator`/`_view()`/双渲染器）靠闭包隐式传递，AI 导航成本高。文件已有清晰注释分区（裁判模式/布局存档/场景锁定键/环境光档/表面材质/镜头畸变/吸盘+姿态干预/机械臂控制/工具头调参），说明**域边界已在文档层存在，只差落到文件系统**——与 2026-08-18 评审（simulator-modularization-review.md）判定的 P1 同构：文档分组没有兑现到文件结构。

### 3.2 Solution

拆出 `web/routes/` 子包，每个域一个模块，每模块一个注册函数；共享依赖收敛到一个 `PanelContext` dataclass；`app.py` 收窄为组合根。

目标结构：

```
web/
├── app.py                  # 组合根（~200 行）
│                           #   create_panel_app = 构造 PanelContext + 注册 6 路由 + 全局异常 handler + 静态挂载
│                           #   保留: PANEL_DEFAULT_HOST/PORT、STATIC_DIR、MATERIALS_DIR、_SceneLock、PanelContext
├── yaw_animator.py          # 不动
└── routes/
    ├── __init__.py          # 纯 docstring 子包声明（#530 无门面惯例）
    ├── scene.py             # 视图/画面/裁判拖拽/随机重置/场景锁
    ├── layouts.py           # 布局存档
    ├── render.py            # 环境光档/表面材质/镜头畸变
    ├── panel.py             # 吸盘按钮/扶正/yaw 步进
    ├── arm.py               # 机械臂点动/直达
    └── mount.py             # 工具头安装参数
```

### 3.3 函数级迁移表（旧符号 → 新归属）

| 旧符号（app.py） | 新归属 | 说明 |
| --- | --- | --- |
| `create_panel_app` | `app.py` | 签名**一字不改**（world, renderer, executor=None, layout_store=None, capture_renderer=None） |
| `_SceneLock` | `app.py` | 组合根持有，构造后放 PanelContext |
| `_view()` 闭包 | `PanelContext.view()` | 内容原样迁移：world.panel_view() + scene_locked + lighting + wrist_light + materials |
| `_find_card` | `routes/scene.py` | 调用点 3 处（move_card/upload_card_image/get_card_image）全在 scene 域 |
| `_sniff_image_media_type` | `routes/scene.py` | 仅 get_card_image 使用（`_IMAGE_MEDIA_TYPES` 跟着去） |
| `_surface_materials` | `routes/render.py` | 仅 materials 端点使用 |
| `_distortion_dict` | `routes/render.py` | 仅 distortion 端点使用 |
| `_current_mount` / `_mount_dict` | `routes/mount.py` | 仅 mount 端点使用（面板调参权威映射唯一源） |
| `_CAMERA_FIELD_ATTRS` / `_SUCTION_FIELD_ATTRS` | `routes/mount.py` | 仅 adjust_mount 使用 |
| `JOG_TRANS_AXES` / `JOG_ROT_AXES` / `GEAR_NAMES` | `routes/arm.py` | 仅 arm 端点使用 |
| `_MoveRequest` / `_LockRequest` / `_RandomizeRequest` | `routes/scene.py` | 随端点域 |
| `_LayoutActionRequest` | `routes/layouts.py` | |
| `_LightingRequest` / `_MaterialActivateRequest` / `_DistortionRequest` | `routes/render.py` | |
| `_RightBlockRequest` / `_RotateYawRequest` | `routes/panel.py` | |
| `_JogRequest` / `_GotoRequest` | `routes/arm.py` | |
| `_CameraParams` / `_SuctionParams` / `_MountRequest` | `routes/mount.py` | |
| 37 个 handler | 按上表域归属搬迁 | 每个域模块一个 `register_xxx_routes(router: APIRouter, ctx: PanelContext) -> None` 注册函数 |

路由分割明细：

- `routes/scene.py`（14）：GET `/api/snapshot`、GET `/api/panel/view`、GET `/api/frame.jpeg`、POST blocks/{color}/move、tray/move、cards/{slot}/move、workbench/move、workbench/lock、cards/{slot}/image（GET+POST）、randomize、reset、scene/lock（GET+POST）
- `routes/layouts.py`（4）：GET `/api/layouts`、POST layouts/save、layouts/load、layouts/delete
- `routes/render.py`（8）：GET/POST `/api/render/lighting`、GET `/api/materials`、POST `/api/materials/activate`、GET/POST `/api/camera/distortion`、POST `/api/camera/distortion/save`、`/reload`
- `routes/panel.py`（5）：POST `/api/panel/grip`、`/release`、`/right_block`、`/right_all_blocks`、`/rotate_yaw`
- `routes/arm.py`（2）：POST `/api/arm/jog`、`/api/arm/goto`
- `routes/mount.py`（4）：GET/POST `/api/toolhead/mount`、POST `/api/toolhead/mount/save`、`/reload`

### 3.4 行为不变红线

- `create_panel_app` 签名与返回 FastAPI 应用完全等价：路由路径/方法/请求模型/状态码/载荷**零变化**（frontend 与测试的 HTTP 面不动）。
- `PanelContext.view()` 语义与 `_view()` 逐字段一致（scene_locked/lighting/wrist_light/materials 附加在 world.panel_view() 之上）。
- 材质档案目录校验、`/materials/` 静态路由、`/` 静态前端挂载留在 app.py 组合根（挂载顺序：`/materials/` 先于 `/`）。
- `SimulatorError` 全局 handler（409）留在 app.py。
- `MATERIALS_DIR` 缺失抛错语义不变（组合根内保持）。

### 3.5 测试与验收

- **既有测试零改动且全绿**：`tests/simulator/test_panel_app.py`（`from simulator.web.app import STATIC_DIR, create_panel_app`）、test_panel_arm/ux/layouts/lighting/materials/distortion/mount 全部走 `create_panel_app` 公开入口。
- 全量：`uv run pytest tests/simulator/ -v` + `node --test "tests/simulator/panel_js/*.test.mjs"` + `uv run ruff check src/ tests/` + `uv run ruff format src/ tests/`。
- 新结构自查：`grep -c "app." src/simulator/web/app.py` 路由装饰器应从 37 降到 0（app.py 不再有任何 `@app.` 装饰器）。
- 手动冒烟：`embodied-sim` 起面板，逐端点 curl 抽查（可选，CI 已覆盖主要端点）。

### 3.6 文档同步（强制，见根 AGENTS.md）

- `src/simulator/AGENTS.md` 的 web 行与 `web/` 分段：加 `routes/` 子包条目（域名与端点归属表），文件地图更新。
- `web/README.md`（若提及 app.py 内部结构）同步。
- `docs/devlog/<月份>/` 按既有格式追加开发日志。

---

## 四、候选 W1：`world/world.py` 模块化拆分（Worth exploring）

### 4.1 Problem

SimWorld 是聚合根（保持对象身份是硬约束，见「关键语义」），1266 行里混着三类可分离的东西：**纯坐标变换**（table_to_base/base_to_table/table_yaw_to_base/base_yaw_to_table/_table_upright_quaternion，零状态、只依赖 workbench 位姿）、**引擎镜像与投影**（_sync_*/refresh_block/step/_rest_z_for_xy/_box_min_corner_z 等，与引擎纠缠）、**语义操作**（抓放/姿态干预/布局/快照）。坐标变换是「局部系↔基系」知识的宿主，目前藏在本类方法里——web/app 的拖拽钳制（`clamp_point_to_fence`）、前端 panel_logic.js 的镜像逻辑（`trayRiderOffsets`、`submitLocal` 等）都在**跨模块复制同一套 yaw 平面刚体变换概念**。把坐标变换提升为独立纯函数模块，是「能力原子化 + 单一实现」方向的深化（对齐 `docs/design/11-pluggable-module-spec.md` 的能力原子化验收锚点，issue #680）。

### 4.2 Solution（行为不变的最小模块化）

拆分原则：**只搬「无 self 语义依赖的纯函数/常量」，SimWorld 方法体内部改调子模块函数**；不引入新类、不改变对象身份、不移动任何公开方法签名。

1. 新模块 `world/coords.py`：纯 yaw 平面刚体变换单一实现
   - `table_to_base(wx, wy, wyaw, x, y) -> tuple[float, float]`
   - `base_to_table(wx, wy, wyaw, bx, by) -> tuple[float, float]`
   - `table_yaw_to_base(wyaw, yaw) -> float`
   - `base_yaw_to_table(wyaw, yaw) -> float`
   - `table_upright_quaternion(wyaw) -> tuple[float,float,float,float]`（现 `_table_upright_quaternion`）
   - `xy_within_square(c, s, dx, dy, half) -> bool`（现模块级私有 `_xy_within_square`）
   - `clamp_point_to_fence(...)` 本体不动（已纯函数），`world.py` 保留 re-export（web/app 与 tests 深导入零改动）
2. SimWorld 四方法改委托：`table_to_base(self, x, y)` → `coords.table_to_base(self.workbench.x, self.workbench.y, self.workbench.yaw, x, y)`（其余三个同理，`_table_upright_quaternion` 同）。**方法名/签名/行为不变**（tests 直接调 `world.table_to_base(block.x, block.y)` 等 5+ 处照旧）。
3. 常量簇归位（可选第二步，若单 PR 内做则一并）：`FENCE_*`、`_sync_fence` 段落、`RELEASE_SETTLE_STEPS`、`YAW_STEP_STOPS`、`TRAY_RIDE_Z_TOL`、`SCATTER_*`、`MOVE_*`、`MOTION_COLLISION_AXIAL_COS`、`PLATE_BODY/FLANGE_BODY/SUCTION_BODY` 等随各自段落标注归到 `world/world.py` 内对应分区（**不搬出文件**，只做段落头标注收敛，控制范围）——本候选**不做**常量外搬，避免范围膨胀。
4. 段落头整理：`world.py` 顶部 7 个注释分区（引擎场景/重物化/坐标换算/运动抓放/姿态干预/布局/快照）补「分区一览」导航注释（文件 1266 行分 7 区，各写区号/区名/行范围）。

### 4.3 行为不变红线

- `simulator.world.world` 模块路径全部公开符号（SimWorld/常量/clamp_point_to_fence/_xy_within_square 等）**导入面零变动**——已有 7 个测试文件/6 个生产模块深导入 `from simulator.world.world import ...`（已核实名单：test_e2e_assembly、render_testkit、test_panel_ux、test_world_ops、camera_ground_truth_testkit、test_world_model、test_robot_server；motion_executor/robot_server/vision_server/layout_store/web.app/layout）。
- 对外行为逐位不变：坐标变换是纯数学，改造后同输入同输出（测试有 1e-9 级 approx 断言保证）。

### 4.4 测试与验收

- 全绿既有测试（test_world_ops/test_world_model/test_yaw_animator/test_motion_executor 的变换断言）。
- 新增 `tests/simulator/test_world_coords.py`（可选，若 `world/coords.py` 抽出）：直接锁 `coords.*` 纯函数（正变换/逆变换回代、yaw 加法、直立四元数），按 tests/AGENTS.md「同一生产数学只锁一层」口径——**世界层变换锁纯函数层即可，不必再经 SimWorld 方法重复锁**。
- `uv run pytest tests/simulator/ -v` + ruff。

### 4.5 文档同步

- `world/` 条目在 `src/simulator/AGENTS.md`：加 `coords.py` 行（纯坐标变换单一实现）。
- devlog 追加。

---

## 五、候选 W2：`net/robot_server.py` 命令分发表（Worth exploring）

### 5.1 Problem

`_handle_command`（method，robot_server.py:178）是 10 分支 if 链：`_MOTION_ARG_COUNTS` 集合成员 → 统一走 `_parse_motion` + `move_to`；其余 GRIP/RELEASE/LIGHT_ON/LIGHT_OFF/GETPOSE/GET_MOTION_PROFILES/STOP 顺序 if。加新命令 = 加 if 分支 + 加参数计数表项；`_parse_motion` 内部又是 MOVEJ/MOVEL/MOVE_REL/ROTATE_REL/DESCEND/ASCEND 的 if 链。命令语义与解析分散在两处。

### 5.2 Solution

命令注册表：模块级 `_COMMAND_HANDLERS: dict[str, Callable]`（或 `dict[str, (_ARG_COUNT, _parse, _execute)]` 三元组），`_handle_command` 只做查表 + 统一异常映射（`_CommandError`/`WorkRadiusExceededError`→IK_FAIL/SpringOverCompressionError→SPRING_OVERTRAVEL 保持）。

- `_MOTION_SPECS: dict[str, MotionSpec]`：`MotionSpec(arg_count:int, parse: Callable[[SimRobotTcpServer, list[str]], tuple[RobotPose,str] | ...], execute: Callable[[..., MotionExecutor], Awaitable[str]])`;每个运动命令（MOVEJ/MOVEL/MOVE_REL/ROTATE_REL/DESCEND/ASCEND）一条目，parse 移到各自的窄函数（`_parse_absolute`/`_parse_relative`/`_parse_rotate`/`_parse_descend`/`_parse_ascend`）。
- 非运动命令（GRIP/RELEASE/LIGHT_ON/LIGHT_OFF/GETPOSE/GET_MOTION_PROFILES/STOP）同样入表。
- **协议串一字不改**（OK/ERROR 映射、BAD_ARGS/BAD_SPEED_GEAR/UNKNOWN_CMD 语义不变）；异常映射集中到注册表外层统一处理。

### 5.3 验收

- test_robot_server.py 全绿（协议级测试本就以字节为准）。
- 新命令接入变成「一条表项」而非 if 分支（验收：`_handle_command` 不再是 if 链，可 grep `if cmd ==` 确认 0 处）。
- 若 W2 独立施工需注意：`GETPOSE` 与 `GET_MOTION_PROFILES` 无参数、`LIGHT_ON/OFF` 无参数但语义在 adapter 层（写 world + 回调），注册表值需容忍签名差异（统一 `async fn(server, args) -> str` 闭包即可）。

---

## 六、候选 W3：`web/static/app.js` 前端控制器拆层（Worth exploring）

### 6.1 Problem

app.js 1145 行：3D 观察窗控制器（createScene/applyView/点选/拖拽/raycast）、面板 UI 控制器（灯光/材质/场景锁/吸盘/扶正/步进/机械臂/调参区）、PumpAudio 泵音（speaker 模拟）、轮询调度。已分层成功的是 panel_logic.js（394 行纯逻辑，node 单测）+ scene/ 模块（渲染），app.js 剩下的全是「事件监听 → 调纯逻辑 → 摆 DOM/scene 对象」的控制器胶水。胶水超过 1100 行后，任一新面板区块（如未来观测站/录像区）都加在尾部，段间共享 `latestView/currentLighting/currentWristLight/currentMaterials` 等全局状态。

### 6.2 Solution（分两小步，可由 AI 直接执行）

1. **PumpAudio 独立件**：`static/pump_audio.js`（ES module `export class PumpAudio` + `applyPumpSound(view)`，判定仍走 panel_logic.shouldRunSuctionPump 单一实现），app.js 改 import。纯搬迁+路径改动，浏览器手动验证项最少。
2. **控制器分区**（第二步，可单独拆票）：把 app.js 按既有注释分区拆成 `static/controllers/` 下模块（`observers.js`/`drag_select.js`/`arm_panel.js`/`mount_panel.js`/`lighting_materials.js`），每模块导出 `init(ctx)` 接收共享状态容器（`latestView`/`current*` 收敛为一个 `PanelState`），app.js 收窄为启动装配（构造场景 + 轮询 + 调各 init）。

**验收**：`node --test tests/simulator/panel_js/*.test.mjs` 全绿（panel_logic.js 不动）；**真浏览器人工验证清单**（沿用 issue #487 清单格式）：3D 观察窗拖拽/点选/扶正/步进、灯光/材质下拉、镜头畸变调参区、工具头滑块保存/重置、机械臂点动/直达、场景锁、吸盘按钮与泵音。CI 无法替代此清单 → 本候选的合入门槛是人工验证通过（既有 #487 惯例）。

---

## 七、不做清单（反向确认，防未来评审重提）

| # | 不做 | 核实依据（全量阅读确认） |
| --- | --- | --- |
| D1 | 不把 SimWorld 拆成多对象（吸盘控制器/引擎镜像对象/布局应用对象） | `_suction_lock` 临界区横跨 grip/release/_evaluate_suction/randomize_layout/reset_to_default 4 处方法；拆对象会把同一把锁的临界区分裂到多个对象，锁序（_suction_lock → PhysicsWorld 内部锁）语义被撕裂。聚合根的对象身份被「对象字段仍由调用方持有引用」契约锁定（reset/rematerialize 不替换实体）。2026-08-18 评审同样判定「拆分属于行为级重构，超出文件整理范围」——本评审只做纯函数级模块化（W1 已覆盖此方向的可执行下限）。 |
| D2 | 不拆 `physics/world.py` 的构建段/运行段 | PhysicsWorld 是单锁状态机：add_*/weld 都持锁改 spec 并触发 `_structural_change`（状态保留重编译），clear_scene 保持对象身份（rematerialize 复用）。拆出 builder 类会把「结构变更→重编译保留状态」这一核心不变量拆散。段落已清晰（6 个分区注释），723 行可读性在可接受区间。 |
| D3 | 不收敛 `config/mount.py` 六个 loader 的样板 | 6 个 loader 差异在校验语义（数值/非空字符串/白名单/正整数）而非样板；`_read_section` 已是数值节共享助手。收敛成通用泛型会引入「每个 loader 再套一层」的间接，可读性不升反降。 |
| D4 | 不合并 `store/layout_store.py` 与 `config/mount.py` 的校验助手 | 分层纪律（store 是唯一文件 I/O 层、mount 是唯一 simulator.yaml 加载层）是仓库既有定案；两个文件校验对象不同（存档 schema vs 顶层节），合并会造成跨层依赖。 |

---

## 八、子 issue 拆分与依赖

| 子 issue | 内容 | 依赖 | 里程碑 |
| --- | --- | --- | --- |
| S1 | web/app.py → web/routes/ 路由子包 | 无 | 仿真与渲染 |
| W1 | world/world.py 坐标变换抽出 coords.py + 段落导航 | 无（可与 S1 并行） | 仿真与渲染 |
| W2 | robot_server 命令分发表 | 无 | 仿真与渲染 |
| W3-1 | app.js PumpAudio 独立件 | 无 | 仿真与渲染 |
| W3-2 | app.js 控制器分区（controllers/） | W3-1（建议顺序） | 仿真与渲染 |

> 全部子 issue 为 **GitHub 原生 issue**，PR 合入 `sim` 分支后加 `completed` 标签（票不关闭，合入 main 时关闭），PR 链接全部关联票。每个子 issue 的 body 即施工依据（含函数级迁移表与验收标准），本母 issue 只做索引。

## 九、风险与不做

- 全部候选遵循「行为不变」红线：HTTP 面/协议串/存档格式/对外 snapshot 字段零变化；`git diff` 应只见文件移动与 import 行（S1/W1/W2），JS 分区（W3）同理但需人工浏览器验证。
- 本评审不重新审视 ADR（0017/0018/0019/0021 等）；不触碰 Agent 侧代码。
- 评审过程中未发现需开新 bug issue 的问题（代码与文档基本一致；若施工中发现文档失实，按「工作过程 bug 开 issue」规则单独开票）。