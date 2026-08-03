# 业务运动档案设计与分阶段实现

## 修改文件

- `CONTEXT.md`
- `docs/adr/0004-unified-runtime-config-root.md`
- `docs/adr/0005-motion-business-boundary.md`
- `docs/devlog/2026-08/2026-08-03-business-motion-profiles-design.md`
- `docs/superpowers/specs/2026-08-03-business-motion-profiles-spec.md`

## 功能点

- 确认领域术语“运动档案”：机械臂单个运动动作所选择的预定义运动特性，统一表达该动作的速度级别和加速响应。
- 明确避免使用“速度挡位”，因为该说法容易被误解为只改变最大速度。
- 确认业务动作的配置粒度为动作类型，而非动态执行实例；同类动作在不同颜色、不同装配序号中的多次执行共享同一运动档案。
- 确认运动档案配置覆盖正式任务一、正式任务二、Homography 标定扫点、放置校正、调试命令、手动点位操作与复位。
- 已核对代码中的真实运动调用点。
- 确认领域术语层级：“运动动作”分为“自动流程动作”和“人工操作动作”，“业务动作”属于自动流程动作。
- 确认人工操作动作按操作类型配置，不按坐标轴或正负方向拆分；调试页与放置校正属于不同操作语境，二者的平移、旋转动作分别配置。
- 确认保留 `VERY_SLOW`、`SLOW`、`MEDIUM`、`FAST`、`VERY_FAST` 五个标识，以兼容现有 TCP 协议、测试与 `.env`；其含义升级为同时包含速度和加速度的完整运动档案。
- 确认新页面只允许为运动动作选择五档之一；五套档案内部的关节速度、关节加速度、末端速度、末端加速度集中保留在 Lua 用户可调参数区，不在普通业务页面编辑。
- 已核验官方 `赛事文件/脚本接口手册.pdf`：`set_joint_maxvelc` 设置关节最大速度，单位为 rad/s；`set_joint_maxacc` 设置关节最大加速度，单位为 rad/s²；`set_end_maxvelc` 设置末端最大速度，单位为 m/s；`set_end_maxacc` 设置末端最大加速度，单位为 m/s²。手册未给出适合当前夹具、吸盘与路径的安全范围，不能将手册示例直接视为安全上限。
- 确认 `VERY_FAST` 的末端最大速度目标可设为 `0.4 m/s`；按现有 2:1 基准关系，对应的关节最大速度为 `0.8 rad/s`。短行程能否明显提速仍取决于加速度。
- 确认每个运动动作设“运动档案建议上限”：操作者可以强制选择更高档案，但必须看到风险警告并显式确认。建议上限不是不可绕过的安全边界，真正的硬限制仍由机器人控制器和 Lua 档案参数提供。
- 确认超选的交互与持久化语义：操作者为某动作选择超过建议上限的档案时，在保存配置时显示风险警告并要求显式确认；确认后长期持久化，页面持续标记该动作超出建议上限；自动任务执行时不再重复提示；改回建议范围内无需确认。
- 确认配置生效语义：自动流程启动时冻结本轮运动档案分配快照，整轮保持一致；运行中保存的新配置从下一轮自动流程生效；人工操作保存后从下一次触发生效；需要立即降速时应中止并重启流程，不以热更新替代停止。
- 确认新增独立顶层“运动配置”页面：顶部只读实时展示五套 Lua 运动档案参数，按流程展示运动动作、建议上限、当前档案和风险状态。页面不保存或展示“待验证/已验证”状态，真机验证仅记录在操作文档和开发日志中；旧通用设置中的五个全局 `speed_gear_*` 字段退役，高度、吸盘等待、软限幅等非档案参数继续保留。
- 确认新增只读 AUBO TCP 命令 `GET_MOTION_PROFILES`，仅用于页面实时展示 Lua 当前五套四参数运动档案；Lua 是参数的单一事实来源，PC 与前端不复制参数常量。查询失败时只显示不可读取，不使用缓存冒充实时值，也不阻断档案选择、保存或运动，不承担连接校验、参数比对或运动门禁；冒烟服务同步实现该协议。
- 确认本次不恢复 PC 侧 `STOP`：已核对 2026-07-30 开发日志与当前代码，`RobotClient`、`RobotService` 均无 `stop`，`RobotService.reset()` 实际执行 `RELEASE → LIGHT_OFF → go_home`；`STOP` 仅残留于 Lua 底层，PC 与冒烟服务均无调用。
- 确认页面保存事务：编辑先进入本地草稿，一次保存时校验完整 45 项；存在超出建议上限的动作时，弹窗集中列出并只要求一次显式确认；确认后先写入临时文件，读回校验通过后再原子替换 `assignments.json`，不允许部分保存。页面提供放弃更改；自动流程运行中允许保存，但新配置从下一轮生效。
- 确认放置校正会话快照边界：从 `start` 到 `confirm` 或 `cancel` 的全部 9 项运动动作（含人工平移、旋转微调）冻结会话开始时的同一运动配置快照；会话中保存的新分配从下一次放置校正会话生效。普通调试页的人工点动仍在保存后从下一次触发生效。
- 确认“颜色识别调试”在运动配置页拥有独立流程分组，不继承任务二的运动档案分配；虽然代码复用 `AssemblyStepExecutor`，但调试流程与正式任务按流程隔离配置。
- 确认运动动作身份由所属流程与阶段职责决定，不由目标坐标唯一决定；同一物理点位在不同流程或阶段语义下视为不同运动动作，分别配置运动档案。
- 确认异常和恢复运动作为独立可配置动作，归入“恢复与复位”，包括任务中止回原点、点位缺失回原点、放置校正取消或持物不确定时安全抬升、确认释放后抬升、调试手动复位；默认采用保守档案，超出建议上限时可经风险警告和显式确认后选择更高档案。
- 确认旧配置采用一次性迁移：新动作配置不存在时，将旧 `speed_gear_hover`、`speed_gear_descend`、`speed_gear_ascend`、`speed_gear_travel`、`speed_gear_calibration` 按现有真实调用语义映射到 45 个运动动作；保存新配置后退役旧五项，以保留现场已调行为。迁移结果超过建议上限时只显示风险标记，不自动降档。
- 确认 45 项运动动作分配使用独立、带 `schema_version` 的结构化 JSON 持久化；静态动作目录在代码中定义，运行时 JSON 保存档案分配与超档确认，不生成 45 个 `.env` 字段。配置缺项时明确报错，新增运动动作未注册时由测试失败约束。
- 确认后续新增独立 `motion` 模块，集中管理运动动作到运动档案的解析与执行，并按流程向业务模块提供运动接口；推荐目录为 `motion/configuration.py`、`motion/executor.py`、`motion/flows/task1.py`、`motion/flows/task2.py`、`motion/flows/color_debug.py`、`motion/flows/homography.py`、`motion/flows/placement.py`、`motion/flows/manual.py`、`motion/flows/recovery.py`。业务模块不直接处理 `SpeedGear`，底层继续复用 `RobotService`。当前仓库尚未实施该目录结构。
- 确认各 `flows` 对业务层提供显式语义方法，业务层不传字符串动作 ID；稳定动作 ID 仅用于 `motion` 模块内部注册，并作为 `assignments.json` 的配置键。
- 确认 45 项运动动作是配置与风险审计粒度，不要求与公开方法一一对应。抓取、放置等业务接口保持复合语义，内部一次解析接近、下降、抬升等多项运动档案，组成 `PickPlaceSpeeds` 后复用 `RobotService.pick_at()`、`RobotService.place_at()`，不重写既有安全序列。
- 确认配置快照持有方式：`motion` 在自动任务启动时创建绑定完整不可变配置快照的流程对象，整个任务复用该对象；放置校正从 `start` 创建并保存同类 `PlacementMotion`，持续使用到 `confirm` 或 `cancel`；普通人工 REST 操作的每个请求创建新的 `ManualMotion`，因此下一次点击读取最新配置。任务对象与业务层不持有或理解配置 `revision`，也不逐次读取 JSON。
- 确认配置 API 的乐观并发语义：读取返回完整 45 项分配及当前 `revision`；保存提交完整草稿和 `expected_revision`，仅在版本一致时原子保存并生成新 `revision`。版本不一致返回 HTTP 409，前端保留本地草稿并提示重新加载；不自动合并，不静默覆盖。
- 确认 REST 端点拆分：`GET /api/motion/configuration` 与 `PUT /api/motion/configuration` 负责本地完整配置、动作目录、建议上限、风险和 `revision` 的读取与保存；`GET /api/motion/profiles` 独立实时查询 Lua 五档四参数运动档案。profiles 查询失败不影响 configuration 的读取或保存。
- 确认超档确认持久化语义：确认绑定 `action_id`、`selected_profile`、`recommended_max` 三元组；三者不变时，后续保存其他动作不重复警告。选择档案变化或代码静态目录中的建议上限变化后，原确认自动失效。服务端依据静态动作目录重新计算风险并校验确认，不信任前端提交的风险判断。
- 确认 `motion` 是严格运动边界：所有生产机械臂运动只能由 `motion` 模块调用 `RobotService`；`tasks`、`calibration`、`debug/gui routes` 不得直接调用 `move_to`、`goto_waypoint`、`pick_at`、`place_at`、`move_rel`、`rotate_rel`、`go_home` 等运动方法。`get_pose`、`probe`、`waypoint_readiness` 等非运动读取可以直接使用，`RobotService` 自身的单元测试例外。新增架构测试扫描直接调用点，确保新增运动必须登记动作 ID、默认档案和建议上限。
- 确认运动执行日志保持最小设计：每次业务运动前复用现有日志体系，记录流程、公开业务操作、动作 ID、实际档案、配置 `revision`、是否超出建议上限；复合抓取或放置使用一条日志携带接近、下降、抬升三段映射。不重复保存 Lua 四参数，不新增事件系统、历史版本、复杂审计或额外状态机。
- 用户明确要求整体方案保持简洁，避免加入非必要功能。
- 严格 `motion` 业务边界已确认并记录于 `docs/adr/0005-motion-business-boundary.md`。
- 最终规格已整理至 `docs/superpowers/specs/2026-08-03-business-motion-profiles-spec.md`，汇总领域术语、用户故事、实现决策、测试边界、明确排除项与实施注意事项。
- 确认采用 `runtime_config/` 作为统一现场配置根目录，收口点位、运动动作分配、颜色档案、Homography 层、放置校正设置与样本及其绑定证据；排除 `.env`、日志、任务证据、普通拍摄图片和模型。新目录已存在时只读新目录；仅在新目录完全不存在时，才从旧 `calibration_data/` 与 `data/waypoints.json` 一次性复制、校验并生成；新目录部分存在、`schema_version` 非法或数据冲突时启动明确报错，不拼接、不回退、不双写。旧目录保留供人工核对，详见 `docs/adr/0004-unified-runtime-config-root.md`。
- 确认全新安装且无旧五项可迁移时的默认档案：正式任务的普通空载和持物移动默认 `MEDIUM`；抓取、放置等接触动作、Homography、放置校正和人工调试默认 `SLOW`；微调与状态不确定恢复默认 `VERY_SLOW`。真机验证前没有运动动作默认使用 `FAST` 或 `VERY_FAST`。
- 确认 45 项运动动作采用四级风险模型并显式登记风险等级：空载通行的建议上限为 `VERY_FAST`，持物或精确移动为 `FAST`，接触或状态未知为 `MEDIUM`，人工微调或持物不确定恢复为 `SLOW`。风险等级只生成运动档案建议上限，操作者仍可在风险警告后显式确认超选。

### 运动动作目录

| 分组 | 数量 | 运动动作 |
| --- | ---: | --- |
| 任务一 | 2 | 前往任务卡观察位；完成后回原点 |
| 任务二 | 13 | 前往任务卡观察位；物块区位置先验采样；托盘区位置先验采样；前往托盘观察位；前往物块观察位；抓取接近；抓取下降；持物抬升；持物前往放置悬停位；放置下降；释放后抬升；前往托盘观察位复测；完成后回原点 |
| 颜色识别调试 | 9 | 前往托盘观察位；前往物块观察位；抓取接近；抓取下降；持物抬升；持物前往放置悬停位；放置下降；释放后抬升；前往托盘观察位复测（任务二单步循环对应9项） |
| Homography标定 | 2 | Anchor后返回观察位；网格扫点移动 |
| 放置校正 | 9 | 前往物块观察位；抓取接近；抓取下降；持物抬升；持物前往托盘观察位；持物前往放置悬停位；持物贴近托盘；平移微调；旋转微调 |
| 调试与手动 | 5 | 命名点位移动；任意关节绝对移动；任意直线绝对移动；相对平移；相对旋转 |
| 恢复与复位 | 5 | Agent停止/复位/异常后回原点；点位缺失兜底回原点；手动回原点；放置校正确认释放后抬升；放置校正取消或持物不确定时安全抬升 |

- 非运动操作不分配运动档案。
- 共享机械臂面板归入“调试与手动”。
- 新增运动调用必须同步注册运动动作身份、默认档案和建议上限，并由测试约束。

### 全新安装默认档案与建议上限

| 分组 | 运动动作归并 | 默认档案 | 建议上限 |
| --- | --- | --- | --- |
| 任务一 | 前往任务卡观察位；完成后回原点 | `MEDIUM` | `VERY_FAST` |
| 任务二 | 前往任务卡观察位；前往托盘观察位；前往物块观察位；前往托盘观察位复测；完成后回原点 | `MEDIUM` | `VERY_FAST` |
| 任务二 | 物块区位置先验采样；托盘区位置先验采样 | `MEDIUM` | `FAST` |
| 任务二 | 抓取接近 | `MEDIUM` | `FAST` |
| 任务二 | 抓取下降 | `SLOW` | `MEDIUM` |
| 任务二 | 持物抬升；持物前往放置悬停位 | `MEDIUM` | `FAST` |
| 任务二 | 放置下降；释放后抬升 | `SLOW` | `MEDIUM` |
| 颜色识别调试 | 前往托盘观察位；前往物块观察位；前往托盘观察位复测；抓取接近；持物抬升；持物前往放置悬停位 | `SLOW` | `FAST` |
| 颜色识别调试 | 抓取下降；放置下降；释放后抬升 | `SLOW` | `MEDIUM` |
| Homography标定 | Anchor后返回观察位；网格扫点移动 | `SLOW` | `MEDIUM` |
| 放置校正 | 前往物块观察位；抓取接近；抓取下降；持物抬升；持物前往托盘观察位；持物前往放置悬停位；持物贴近托盘 | `SLOW` | `MEDIUM` |
| 放置校正 | 平移微调；旋转微调 | `VERY_SLOW` | `SLOW` |
| 调试与手动 | 命名点位移动 | `SLOW` | `VERY_FAST` |
| 调试与手动 | 任意关节绝对移动；任意直线绝对移动 | `SLOW` | `MEDIUM` |
| 调试与手动 | 相对平移；相对旋转 | `SLOW` | `SLOW` |
| 恢复与复位 | Agent停止/复位/异常后回原点；点位缺失兜底回原点 | `SLOW` | `MEDIUM` |
| 恢复与复位 | 手动回原点 | `SLOW` | `VERY_FAST` |
| 恢复与复位 | 放置校正确认释放后抬升 | `VERY_SLOW` | `MEDIUM` |
| 恢复与复位 | 放置校正取消或持物不确定时安全抬升 | `VERY_SLOW` | `SLOW` |

以上映射只用于无旧配置可迁移的全新安装；已有现场按旧五项的真实调用语义执行一次性迁移。

### 五档真机验证候选

| 档案 | 关节速度（rad/s） | 关节加速度（rad/s²） | 末端速度（m/s） | 末端加速度（m/s²） |
| --- | ---: | ---: | ---: | ---: |
| `VERY_SLOW` | 0.05 | 0.075 | 0.025 | 0.05 |
| `SLOW` | 0.10 | 0.15 | 0.05 | 0.10 |
| `MEDIUM` | 0.20 | 0.30 | 0.10 | 0.20 |
| `FAST` | 0.40 | 0.60 | 0.20 | 0.40 |
| `VERY_FAST` | 0.80 | 1.20 | 0.40 | 0.80 |

`MEDIUM` 保持当前行为。以上参数均为真机验证候选，必须在空载条件下从低档到高档逐级验证，不得视为已经验证安全的参数。

## 测试结果

- 未运行代码测试：本次仅修改文档并发布 GitHub Issue。

## 遗留问题或下一步计划

- 最终规格已完成并发布到 GitHub Issue #224（标题：按业务流程配置机械臂运动档案并统一运动边界），标签 `ready-for-agent`；待后续实现与真机验证。


## 第一阶段实现记录

### 修改文件

- 运行时配置与组合根：`src/embodied_agent/runtime_config.py`、`src/embodied_agent/config.py`、`src/embodied_agent/cli.py`
- 运动配置：`src/embodied_agent/motion/__init__.py`、`src/embodied_agent/motion/configuration.py`
- 标定与视觉存储默认路径：`src/embodied_agent/calibration/storage.py`、`src/embodied_agent/calibration/homography_catalog.py`、`src/embodied_agent/calibration/placement.py`、`src/embodied_agent/vision/opencv/color_profile.py`
- 测试：`tests/agent/test_core_modules.py`、`tests/agent/test_motion_configuration.py`、`tests/agent/test_runtime_config.py`、`tests/vision/test_calibration_storage.py`
- 同步文档：`AGENTS.md`、`docs/design/01-config.md`、`docs/design/04-robot.md`、`src/embodied_agent/vision/AGENTS.md`、`docs/devlog/2026-08/2026-08-03-business-motion-profiles-design.md`

### 功能点

- 新增 `runtime_config/` 统一现场配置包，收口清单、点位、运动动作分配、颜色档案、Homography 层及放置校正数据。
- `prepare_runtime_config()` 在新根存在时只做完整性校验；仅在新根完全不存在时，从旧点位与旧标定目录复制数据并由旧五项运动配置生成首份动作分配。迁移使用临时目录、读回校验和原子目录替换，旧数据保留，不回退读取或双写。
- 新增 45 项静态运动动作目录，登记默认档案、建议上限、风险等级及旧五项迁移语义。
- 新增带 `schema_version=1` 和 `revision` 的完整动作分配持久化；支持不可变快照、超档三元组确认、乐观并发、临时文件读回校验与原子保存。
- `AppConfig.waypoint_file` 及颜色档案、Homography、放置校正的默认路径切换到 `runtime_config/`；旧五项运动配置不再进入通用设置页分组，但 executor/flows 接入前既有执行链仍将其作为过渡配置读取。

### 测试结果

- 本阶段针对性测试：58 passed。
- Ruff 检查通过。
- 无失败或跳过项记录。

### 遗留问题或下一步计划

- 尚未实现或接入 `motion/executor.py` 与 `motion/flows/*`，`assignments.json` 当前不影响实际机械臂运动。
- 尚未实现 AUBO 运动档案查询协议、运动配置 REST API 与前端页面。
- 五档 Lua 档案参数和完整业务流程仍需真机逐级验证。


## 第二阶段执行边界接入记录

### 修改文件类别

- 运动执行层：新增 `motion/executor.py`、flow 公共基类及 task1、task2、color_debug、homography、placement、manual、recovery 七类 flow。
- Agent 编排：`AgentContext`、orchestrator、任务一/二、装配位置先验、单步装配和颜色调试会话接入 MotionManager 与流程快照。
- 标定与调试：Homography 扫点、放置校正、机械臂调试路由改用对应 flow。
- 组合与底层：CLI 注入共享 MotionManager，GUI 路由增加 motion 注入，RobotService 为 flow 补充带显式档案的复位入口。
- 测试：新增 motion flow 与架构边界测试，并同步 Agent、GUI、debug、vision、replay 和 e2e 既有测试夹具。
- 同步文档：`src/embodied_agent/gui/AGENTS.md`、`src/embodied_agent/agent/AGENTS.md`、`docs/design/04-robot.md`、本开发日志。

### 功能点

- `MotionManager` 为七类业务 flow 创建绑定完整不可变配置快照的语义对象；任务、颜色调试及两类标定会话在各自生命周期内保持 revision 一致，人工与恢复操作从下一次触发读取最新配置。
- 正式任务、Homography、放置校正、调试移动和恢复动作已统一通过 motion flow 调用 RobotService；架构测试阻止其他生产模块新增直接运动调用。
- 抓取/放置仍复用 RobotService 的安全复合序列，flow 负责把三段动作档案解析为 `PickPlaceSpeeds`。
- 新增最小运动执行日志，记录流程、业务操作、动作档案、配置 revision 与超建议上限状态。

### 测试结果

- 全量测试：722 passed，2 skipped。
- Ruff 检查通过。
- 无失败项。

### 遗留问题或下一步计划

- Lua 五档四参数与 `GET_MOTION_PROFILES` 查询协议尚未实现。
- 运动配置 REST API 与前端页面尚未实现。
- 五档参数与完整业务流程仍需真机逐级验证。


## 第三阶段 Lua 档案与只读协议记录

### 修改文件

- Lua 与 PC 客户端：`src/embodied_agent/robot/lua/robot_tcp_server.aubo`、`src/embodied_agent/robot/client.py`
- 冒烟服务：`tools/aubo_smoke_server/server.py`
- 测试：`tests/agent/test_robot_client.py`、`tests/agent/test_robot_tcp_server_script.py`、`tests/agent/test_aubo_smoke_server_v2.py`
- 同步文档：`docs/design/04-robot.md`、本开发日志

### 功能点

- Lua `MOTION_PROFILES` 固定定义五档关节速度、关节加速度、末端速度和末端加速度；每次运动同时应用四项参数，`VERY_FAST` 末端速度为 `0.4 m/s`。
- 新增无运动副作用的只读 `GET_MOTION_PROFILES` 命令，按固定顺序返回五档四参数；冒烟服务保持相同协议。
- 新增不可变 `MotionProfileParameters` 与 `RobotClient.get_motion_profiles()`；客户端严格校验响应前缀、26 个字段、五档顺序及全部参数为大于零的有限数，异常时抛 `RobotCommandError`。
- Lua 是物理参数唯一事实来源，PC 端只读取，不保存或编辑四项物理参数。

### 测试结果

- `uv run pytest tests/agent/test_robot_client.py tests/agent/test_robot_tcp_server_script.py tests/agent/test_aubo_smoke_server_v2.py -q`：61 passed in 3.00s。
- 无失败或跳过项。

### 遗留问题或下一步计划

- 下一阶段实现运动配置 REST API 与前端页面。
- 五档参数与完整业务流程仍需真机逐级验证。


## 第四阶段 REST 接入记录

### 修改文件

- REST adapter 与注册：`src/embodied_agent/gui/api/motion.py`、`src/embodied_agent/gui/api/router.py`
- 配置/查询门面：`src/embodied_agent/motion/executor.py`、`src/embodied_agent/robot/service.py`
- 测试：`tests/gui/test_motion_configuration_routes.py`、`tests/gui/test_route_contract.py`
- 同步文档：`src/embodied_agent/gui/AGENTS.md`、`docs/design/04-robot.md`、本开发日志

### 功能点

- 新增 `GET`/`PUT /api/motion/configuration`，提供完整 45 项动作目录、分配、风险状态和 revision 的读取与原子保存。
- revision 冲突和缺少超档确认分别返回带结构化 detail 的 HTTP 409；其他运动配置错误返回 400，不部分保存。
- 新增 `GET /api/motion/profiles`，通过 RobotService 实时透传 Lua 五档四参数。查询失败返回 `available=false` 且保持 HTTP 200，不阻断本地 configuration。
- MotionManager 提供配置读取/保存门面；RobotService 的档案查询不缓存、不参与运动门禁。

### 测试结果

- `uv run pytest tests/gui tests/agent/test_motion_configuration.py tests/agent/test_motion_flows.py -q`：149 passed，6 warnings（Starlette TestClient 弃用警告）。
- `uv run ruff check src/embodied_agent/gui src/embodied_agent/motion src/embodied_agent/robot tests/gui tests/agent/test_motion_configuration.py tests/agent/test_motion_flows.py`：通过。
- 无失败或跳过项。

### 遗留问题或下一步计划

- 下一阶段实现运动配置前端页面及 `frontend/src/api.js` 接线。
- 五档参数与完整业务流程仍需真机逐级验证。


## 第五阶段前端页面接入记录

### 修改文件

- API 与路由：`src/embodied_agent/gui/frontend/src/api.js`、`src/embodied_agent/gui/frontend/src/router/index.js`
- 页面与导航：`src/embodied_agent/gui/frontend/src/views/MotionConfigurationView.vue`、`src/embodied_agent/gui/frontend/src/App.vue`
- 双语文案：`src/embodied_agent/gui/frontend/src/locales/zh.json`、`src/embodied_agent/gui/frontend/src/locales/en.json`
- 测试：`tests/gui/test_motion_configuration_routes.py`
- 同步文档：`src/embodied_agent/gui/AGENTS.md`、`docs/design/04-robot.md`、本开发日志

### 功能点

- 新增 `/motion` 运动配置页面与导航入口，`api.js` 三个方法严格对应 configuration GET/PUT 和 profiles GET。
- 页面以完整 assignments 维护本地草稿，按七类流程展示 45 项动作；支持保存、放弃修改及 Lua 五档四参数只读展示。
- 超档保存时集中显示全部风险，确认后一次提交三元组列表；revision 冲突保留本地草稿，不自动合并，用户确认重新加载后才覆盖。
- configuration 与 profiles 独立加载；Lua 参数不可读取不阻断本地配置编辑与保存。

### 测试结果

- npm run build：通过。
- `uv run pytest tests/gui/test_motion_configuration_routes.py tests/gui/test_route_contract.py -q`：9 passed，6 warnings。
- Playwright mock API 浏览器验证：`1440x900` 下七组 45 项无页面横向溢出；`390x844` 下无页面横向溢出，表格可在内部横向滚动。
- Playwright 已验证超档弹窗及 PUT 确认三元组、revision 409 保留本地草稿，以及 profiles unavailable 时 45 项仍可编辑。

### 遗留问题或下一步计划

- 五档参数与完整业务流程仍需真机逐级验证。


## 第六阶段审查修复记录

### 修改文件

- 异步配置读取：`src/embodied_agent/motion/executor.py` 及 agent、calibration、debug、gui 的流程工厂调用方；相关测试位于 `tests/agent/test_motion_flows.py` 等文件。
- 恢复快照一致性：`src/embodied_agent/agent/orchestrator.py`、`src/embodied_agent/agent/tasks/base.py`、任务对象、`src/embodied_agent/motion/executor.py`、`src/embodied_agent/motion/flows/base.py` 及 `tests/agent/test_agent_flow.py`。
- 现场配置严格校验：`src/embodied_agent/runtime_config.py`、`tests/agent/test_runtime_config.py`、`tests/vision/test_calibration_storage.py`。
- 同步文档：根 `AGENTS.md`、`docs/design/01-config.md`、本开发日志。

### 阶段提交

- `864d3ae fix: 避免运动配置读取阻塞事件循环`
- `58acdda fix: 保持任务恢复运动快照一致`
- `fc95888 fix: 严格校验现场配置标定数据`

### 功能点

- 核验运动 flow 已接入全部生产运动边界，生产模块的机械臂运动统一通过 `motion` 模块执行。
- `MotionManager` 的流程工厂均为异步方法，通过 `asyncio.to_thread` 读取配置并创建绑定不可变快照的流程对象，避免文件 I/O 阻塞事件循环。
- 自动任务在启动时绑定恢复运动对象；停止、失败和异常恢复均复用任务启动时的配置快照，不受运行中保存的新 revision 影响。
- `runtime_config` 完整性校验已覆盖颜色档案内容、Homography 层及默认层引用、放置校正样本，以及证据路径边界与 SHA-256 哈希。
- 修正根架构速查和配置设计文档中“执行流程尚未接入”的过期描述。

### 测试结果

- `uv run pytest tests/agent/test_motion_architecture.py tests/agent/test_motion_flows.py tests/agent/test_agent_flow.py tests/agent/test_runtime_config.py tests/vision/test_calibration_storage.py -q`：45 passed in 18.32s。
- `uv run pytest tests/ -v`：938 passed，8 skipped，72 warnings。
- `uv run ruff check src/ tests/`：通过。
- 前端 `npm run build`：通过。

### 遗留问题或下一步计划

- 五档参数与完整业务流程仍需真机逐级验证。
