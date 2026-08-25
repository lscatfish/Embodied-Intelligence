# Changelog

本文件记录 `main` 分支上每个正式版本的显著变更。版本号与 Git 标签一一对应，版本真相源为 Git 标签。

## [Unreleased]

### Added
*（待下次发布整理）*

### Changed
*（待下次发布整理）*

### Fixed
*（待下次发布整理）*

## [0.9.0] - 2026-08-26

### Added
- 插拔式模块化架构里程碑落地（常开指导 #680）：依赖方向收敛——键公式/数学/常量下沉 `robot_protocol`（issue #678/#679，PR #716）；camera 能力独立成 `camera/` 模块，vision↔calibration 双向交叉收敛（issue #717，PR #722）；vision/calibration 各拆多子包（issue #720，PR #726/#730）。
- 标定会话拆分与动作序列引擎迁移（issue #672，PR #702/#703/#705）：homography/plane/verticality/placement 四会话迁序列引擎；SweepPointScanner 独立 scanner.py、PlaneSampleCollector 独立 collector.py（issue #841/#842，PR #858/#859）；补偿 session.py 拆分 models.py + report.py（issue #840，PR #860）；补偿会话 `_place_one` 拆 PlaceBlockFlow 协作者（issue #783，PR #833）。
- 统一运动控制 hub（issue #667，PR #706/#707/#708）：homography/plane 会话迁入 hub、三会话迁入 + gate 退役 + 断线自动释放，debug 页接入。
- 仿真拟真渲染（issue #835，PR #836/#848）：路径追踪出图引擎 + 程序纹理体系；双光源模型（环境×腕部正交）+ 畸变 GLSL 后处理与面板调参（issue #795，PR #810）；WebGL 渲染、材质/光影/DO_00 联动（PR #761/#762/#764/#765/#767，sim→building PR #782/#821）；面板预览专用渲染器 + 帧端点入线程池（issue #642，PR #643）。双光源渲染成对同步真机相机模型（issue #640，PR #641）。
- 多高度全局相机模型（issue #590，PR #591）：一次标定 + 逐检测 Z 解算任意块高；相机任意高度拍照取世界坐标调研（issue #567，PR #571）。
- 标定能力批次：畸变三级开关 + 可辨识性闸（issue #670，PR #674）、光心归中 + 大覆盖可变长宽比扫点（issue #670，PR #677）、测量归中精拍接入双拍模式（issue #673，PR #710）、平面标定高度全触摸化（issue #660/#661，PR #666）、垂直度页压点撤销与已落盘数据可删（issue #647，PR #650）。
- 补偿与抓放批次：补偿估计算法可插拔缝——组合式估计器、统一入账回执、schema v8（issue #566，PR #577）；几何疑似整体拒学 + 自适应幅值门三道闸（issue #547，PR #570）；抓取 rz 锁定与尖点标定整体下线（issue #648，ADR 0022，PR #655）；抓取恢复规范角就近对正 + 杯尖偏心双触测量（issue #658，ADR 0023，PR #665）。
- 配置与探活骨架插拔化：runtime_config 配置项注册表化（issue #813，PR #825）、health 探活描述符注册表化（issue #814）/SpeechEndpoints 下沉 net/（issue #815，PR #826）、连接生命周期值对象化（issue #776，PR #828）、TCP 行客户端接口化（issue #774，PR #779）。
- 航点名单一来源下沉 `robot/waypoint.py` 常量（issue #578，PR #608）并全仓符号化（PR #609–#619/#625）。
- 随仓库 git hooks（.githooks/）与新建 worktree 自动 codegraph 索引（PR #847）；第三方许可清单 Apache-2.0（PR #852/#723）。
- 测试并行效率改造（PR #906，issue #901–#904）：webgl_gpu 串行组前排、GPU 出图测试装配共享 + marker 注册、sleep 纪律收编 wait_until、pytest-testmon 本地选测；pt_renderer 提 module 级共享渲染器全量墙钟 -31%（issue #889，PR #890）。
- 测试插拔化解锁批次（issue #685 系列）：agent 域（#803/#809）、vision 后端接口化（#804/#807）、speech 域（#790/#797/#799/#801）、部署器构造注入（#805/#808）、gui 状态面板接口化（#788/#793）、放置会话收尾（#791/#792）、sim 运动锁接口化（#811/#812）；共享替身收敛为模块级 testkit（issue #682，PR #696）。

### Changed
- 补偿会话迁序列引擎 + 测试解锁 48 处（issue #781，PR #787）；homography start 运动建立失败对称清理会话（issue #758，PR #822）；board_anchor 未建档框角槽加载崩溃修复（issue #849，PR #850）。
- 仿真器结构重组（PR #880–#884）：web/app.py 拆 web/routes/ 路由子包（issue #868）、world 坐标变换抽 coords.py 纯函数模块（issue #869）、robot_server 命令分发表收敛（issue #870）、app.js 泵音独立件 pump_audio.js（issue #871）、app.js 控制器分区 + PanelState（issue #872）。
- gui 结构收敛（issue #838/#839，PR #856/#857）：log_* 五件收编 logs/ 子包、speech_* 五件收编 ops/speech/ 子包；休眠 Socket 事件退役、probe/ssh 组合根注入化（issue #789，PR #834）。
- 移除自动灯光控制仅前端手动开关（issue #794，PR #798）；删除兼容代码批次：放置补偿 v1–v7 兼容（issue #569，PR #588）、旧扁平颜色档案兼容分支（issue #585，PR #597）、runtime_config/motion 旧配置兼容（issue #581–#583，PR #600）、强制挡位默认兼容（issue #587，PR #598）、aubo_smoke_server 退役（PR #698）。
- CI 增量 diff 基准与纯文档 push 不再全量重跑（issue #865，PR #866）；uv 缓存预热仅 uv.lock 变更触发（PR #806）；webgl 协议测试脱离 playwright（issue #824，PR #823）。
- 文档与纪律批次：插拔式模块化技术方案与 AGENTS.md 条目（issue #680，PR #671）、模块设计规范与测试规范落档（issue #688，PR #688）、架构改进盘点与路线图（issue #837/#819，PR #820）、误差修正体系文档校对（PR #676）、issue 生命周期规则入档（PR #719/#721）、开发日志与 AGENTS.md 同步修订。

### Fixed
- 标定与测量修复批次：九点标定自动步长全方向解算 + 块感知动态覆盖（issue #771，PR #772）、抬高档步长档首实测 + 角点实拍验证（issue #773，PR #778）、扫点可达性预检（issue #632，PR #633）、质量闸阈值随图宽换算（issue #644，PR #645）、单目估高改掩码像素面积口径（issue #639，PR #646）、网络扫点游标闩锁（issue #652，PR #654）、相机标定参考位姿对齐归中扫点基准（issue #784，PR #786）。
- 补偿修复批次：失效经验入账/建档按作废清零再绑（issue #659，PR #663）、yaw 首样本门豁免（issue #662，PR #664）、板跟随成功后的旧基准放置 yaw 一致性守卫（issue #656，PR #657）、抓放高度补 #590 语义（issue #636，PR #638）。
- 仿真修复批次：相机分辨率对齐真机 VM（issue #640，PR #641）、面板预览渲染（issue #642，PR #643）、.gitignore build/ 误伤 vendor npm 源码（issue #851，PR #863）、plane↔homography 循环 import（issue #853，PR #864）、e2e 并发时序（issue #733，PR #885）。
- 部署修复：bridge_dist 内联 _WsLogPushSink 升级对齐新版（issue #800，PR #832）、日志推送 sink next_entry 硬化（issue #831，PR #876）、存量格式债务清零（issue #830，PR #874）。

## [0.8.2] - 2026-08-23

### Added
- 任务二观测站位配置产品化（issue #550，PR #557）：观测站位清单从代码常量迁移为 `runtime_config/observation_stations.json` 配置，主观察位挂子观察点、标定属主/检测类别派生；VisualSearcher 改从配置读取搜索站位；内设点位删除防护（退役 4 个斜采样位、内设点位只可清除示教、子点位引用删除保护）；新增观测站位三端点与 `/waypoints/clear`；前端校核页新增「任务二观测站位」分组。
- 仿真器托盘移动/旋转时板上接触方块刚体随动（issue #549，PR #558）：托盘拖动平移与旋转时，接触方块按刚体变换随动（原子到位、无过程动画）。
- 仿真器面板旋转步进过程动画（issue #553 / spec #561，PR #563）：`rotate_yaw` 后端分步真实推进（恒角速度 90°/s + 0.15s 下限、打断续转），tray/block/card 统一路径，响应加 `interrupted` 字段。
- CI 新增 uv 依赖缓存预热 workflow（PR #559/#560）。

### Changed
- 环境配置备份与相机参数更新（PR #548）：更新机器人/视觉主机地址、调整相机偏移参数，新增 `.env.save` 备份。
- delegated-implement 技能措辞修正（PR #551/#554）。
- AGENTS.md 开发日志内容描述修正（PR #556）。

### Fixed
- CI 配置文件中的重复状态消息修复（PR #559/#560）。

## [0.8.1] - 2026-08-19

### Added
- 仿真相机安装参数补第六自由度 rz——绕法兰安装轴的物理安装转角（issue #533，PR #544）：外参解算启用 RPY 第三角，simulator.yaml/配置/面板滑块/快照与 rx/ry 全链同构；吸盘为回转体不加 rz（ADR 0018 修订裁决）。
- 仿真相机支持镜头畸变参数（issue #504，PR #534）。
- 布局持久化：多份任意命名布局存档，启动自动恢复 last 布局（issue #507，PR #510）。
- 仿真器面板体验批次（issue #503，PR #505）：相机钉顶、方块按面着色、吸盘按钮与工作音、隐形围栏、点选扶正/yaw 步进、拖拽钳制镜像。
- robot_protocol.pose 新增四元数→旋转矩阵原语（issue #526，PR #529，随 sim→building 同步 PR #532 入 building）。

### Changed
- 吸盘改泵开关模型：GRIP=开泵/RELEASE=关泵，持续判定自动吸附（issue #508，PR #509）。
- simulator 结构重构批次（issue #526/#527/#530，PR #529/#531/#542）：断开 world↔renderer 循环依赖与 world→camera 数学错位、CARD_* 常量下沉 entities；顶层 16 文件按领域下沉 config/world/render/motion/net/store 六子包；删除全部门面 re-export。
- 测试目录三块重组：tests_simulator 并入 tests/，按 src 三大顶层包分块（issue #528，PR #536）；CI 重构为 Agent Python/前端、仿真 Python/前端四 job。
- CI 移除 sim 分支的持续集成触发器（PR #545）。
- 清理 hardware_refs 过时颜色检测结果与脚本（PR #501）。
- 工程技能与文档：delegated-implement 技能简化（PR #511/#539）、git worktree 统一到 .agents/worktree（PR #540/#541）、release-version Closes 策略明确（PR #502）、README/AGENTS.md 更新（PR #512/#513）。

### Fixed
- 逐像素深度缓冲遮挡判定，修复法兰偏转下渲染丢面问题（issue #494，PR #498）。
- 近裁剪面逐角裁剪替代整面剔除，修复大角度下工作台渲染丢失（issue #499，PR #500）。

## [0.8.0] - 2026-08-18

### Added
- 全量仿真（simulator 长线，PR #434）：仿真世界模型与坐标骨架（issue #403）、仿真机械臂/视觉 TCP 服务（issue #405/#406）、服务端针孔透视渲染器（issue #404）、仿真 Web 面板（issue #407）、CLI 一键启动与端到端装配联调测试骨架（issue #408/#409）；simulator 提升为与 Agent 并列的顶层包（PR #433）。
- mujoco 全 3D 刚体动力学重构、添加碰撞体积（issue #444，PR #470）：PhysicsWorld/PhysicsTicker 引擎封装、实体 3D 化与 Plate 一等实体、工具头与弹簧引擎化、吸取/放置引擎化（weld 约束 + 自由落体）、运动碰撞钳制与超限阈值配置、ADR 0019。
- 仿真面板能力批次（PR #495/#489）：面板内部视图 GET /api/panel/view 引擎真值直喂前端、删除 app.js 平行世界模型（issue #482，PR #484）；运动执行器 motion_executor.py 抽取、TCP 服务端切薄 adapter（issue #481，PR #483）；SimWorld 重物化能力与 reset 复用（issue #485，PR #486）；面板交互纯逻辑抽层 panel_logic.js + node 单测基建（issue #487，PR #488，修复 #443 拖拽 z 回归）；机械臂控制按钮与场景锁定键（issue #457，PR #490）；工具头安装参数（相机/吸盘）实时调节机制（issue #469，PR #491）。
- 中立协议底座 robot_protocol（issue #448/#449，PR #454）：Agent 与 Simulator 共享的线路协议原语（RobotPose、四元数/RPY 姿态数学、SpeedGear 五挡速度表），sim 独立启动入口 embodied-sim。
- 架构深化批次（PR #435/#438，13 个 issue + 2 衍生小票）：位姿数学单点化（issue #369/#385/#386）、板变换施加器与全板观测编排单点化（issue #368/#388）、持久化拆装单点化（issue #374/#399）、语音域收编（issue #370/#410）、任务状态结构化事件 TaskActivity 取代 GUI 中文文案正则解析（issue #371/#393）、board-follow 接缝擦净（issue #378/#390）、workspace 建图键统一英文（issue #391）、HomographyCatalog 进程内单点 + 订阅机制（issue #375/#401）、异步连接生命周期共用基件与指数退避 Backoff（issue #376/#420）、compensation 会话状态收编与 view 纯函数化（issue #379/#423）、浅模块处置 transform 内联消灭（issue #380/#424）、env_edit 共享函数（issue #373/#383）、eligible_stations 收编（issue #372/#394）、任务注册表 + health 探活注入化（issue #377/#398）。
- 测试套件提速全 6 阶段（issue #354，PR #367）：共享 SSLContext HTTP 客户端工厂、ColorDetector.detect_all 回归提速与结果文件缓存、KWS 引擎 4 桶共享、replay fake 收编、残留 sleep 事件同步化、LM Studio 在线用例文件锁串行；全量 61.5s → 离线 ~35-40s。
- 工具头安装几何参数化与投影圆吸附判定（issue #456，PR #468）。
- CI 覆盖仿真测试（issue #492，PR #493）：触发分支加 sim、python job 纳入 tests_simulator、新建 panel node 单测 job。
- serial-issues 串行 issue 流水线技能（PR #382/#430）与架构深化批次传承 handoff 文档（PR #431）。

### Changed
- CI 治理（issue #346/#347/#349）：根治偶发 HTTP 测试失败、PR-only 触发、前后端路径过滤、收窄 Python 触发条件、显式 4 worker、关闭 uv 下载缓存 prune-cache。
- 移除旧入口 embodied-agent sim 薄转发（issue #453，PR #464），仿真器改用独立入口 embodied-sim。
- robot/pose.py 任务域内容归置到 placement_math.py（issue #452，PR #459）。
- 文档与纪律：AGENTS.md 提交纪律更新（PR #442/#447/#460/#478）、新增 completed 标签与 Closes 策略（PR #458/#463）、修正 simulator 复用表述（PR #450）、CLAUDE.md 引用 AGENTS.md（PR #461）、添加 types-psutil 依赖（PR #455）、.gitignore 补充 .dsh（PR #446/#462）。

### Fixed
- 仿真拖拽期间冻结快照应用消除闪动（issue #437，PR #440）。
- 托盘尺寸修正与面板拖拽、任务卡方向修复（issue #441，PR #445）。
- tests_simulator 适配 building 接口变更（PR #451）。

### Removed
- 删除 tools/place_verify 损坏工具及清单条目（issue #419，PR #428）。
- 删除 eai_diag 和 replay_parser 工具及其文档（PR #436）。

## [0.7.0] - 2026-08-12

### Added
- 语音播报与运动解耦（issue #340/#343，PR #344，ADR 0015）：拆碎复述为总起句+步首预告，Announcer 播报唯一入口。
- 反应式视觉搜索与建图简化（issue #341，PR #342，ADR 0014）：出视野搜索恢复回放、槽侧单站位一帧建档、块侧建图退役。
- 补偿会话开局全板观测建档（issue #331，PR #338）。
- 会话内自动板跟随与仅中心全板观测（issue #331 切片 4/5，PR #336）。
- 学习入账改用实测放置位姿并落盘全角度样本（issue #331 切片 3，PR #335）。
- 工具系推压补偿按实际法兰 yaw 泛化 XY 经验（issue #328，PR #329）。
- 前端业务测试体系（issue #326，PR #327）。

### Changed
- 补偿 yaw 并单层共享估计器，schema v6（issue #331 切片 2，PR #333）。
- ΔT_mean 折算迁移退出生产热路（issue #331 切片 1，PR #334）。
- 误差模型所有权重排共识落盘：ADR 0013 + 任务二权威文档 + CONTEXT 术语（issue #331，PR #332）。
- `.claude/scratch` 加入 .gitignore；CLAUDE.md 内容增强。

### Fixed
- 排除集随 M 修复（issue #331 切片 4/5，PR #336）。

## [0.6.4] - 2026-08-10

### Added
- 统一服务健康监控与有界退出（issue #322）：SerialPoller 失败退避、可取消串行轮询、监控生命周期归组合根。

### Changed
- ruff format 收敛仓库既有格式漂移（issue #322）。
- 全局隔离 OS 同名环境变量，消除手写清单重复（issue #322）。
- 文档整理：根 AGENTS.md 渐进式瘦身、specs 目录定位为文件溢出口、四份悬空冻结文档归档、新增误差修正链总览。

### Fixed
- 修复推理位置联动与持久化、跨路由草稿保留、EAI 语音服务单活强制（issue #237 系列）。
- 修复盒端固定语音素材路径，增加 decoder 哈希门禁（issue #237）。
- 更新语音服务地址和推理位置配置（issue #237）。
- 阻断 TCP 通信失败请求雪崩，deadline 全链路与显式连接状态机。
- SerialPoller 失败退避默认生效与测试中文化。

## [0.6.3] - 2026-08-09

### Added
- 新增 Pull Request 模板（PR #319）。

### Changed
- 任务二工作区 aggregate 收编 WorldState 与板跟随提交顺序（issue #311，PR #317）。
- 落槽测量收编进 VisionService，补偿会话退出 concrete backend（issue #310，PR #314）。
- `.env` 更新收编为事务型配置管家 ConfigCommitter（issue #309，PR #313）。
- 补偿经验状态收编为事务型管家 module CompensationExperience（issue #308，PR #312）。
- 修正 CONTEXT.md 标定根目录为 `runtime_config/`（对齐 ADR 0004，PR #307）。

### Fixed
- 修复 issue 298 点位快捷前往与置顶（PR #318）。

## [0.6.2] - 2026-08-09

### Added
- 托盘整板位姿在线跟随与校正参数同步（issue #273，PR #289）：开局对齐 + 局中跟随，板移动/旋转时自动估计刚体变换并同步建图先验、补偿经验与放置 yaw，全板观测消歧与诚实中止。
- 工具刚体标定与抓取杯尖补偿（issue #291，PR #292）：垂直度会话升级为工具刚体标定，尖点标定解出法兰系杯尖向量，anchor 写图用锚点四元数补偿，任意法兰姿态抓取精确对中。
- 首页实时任务图片预览（issue #294，PR #296）：任务视觉图片实时展示、检测框与标签样式、活动状态显示、组装指令与小动作文本本地化（含 #300/#302/#303/#304 GUI 修复批次）。
- N 点标定安全取消（issue #276，PR #287）：扫点会话支持安全取消并同步文档。
- 无吸盘 IO 模拟版 Lua 脚本与 robot_replay 回放演示工具（issue #293，PR #293）。

### Changed
- 校准与放置架构升级（PR #288，含 issue #282/#283/#284/#285）：`_atomic_write` 四份收编为共享 `atomic_io`、抓取角回归收尾期只算一次、补偿经验状态类型化与默认层晋升收敛、放置位姿校正栈收敛注入、会话状态机测试下沉到 agent 层。
- ruff 检查范围与目标版本调整，requires-python 升至 3.13，全量格式重排（issue #274，PR #280）。

### Fixed
- 补偿会话同色排除回归恢复（issue #291，PR #292）：会话内私有排除集恢复「就近已放置排除」语义并补回归测试。
- 清空经验不再静默重置通道启停（issue #281，PR #288）。
- 扫点全部完成后「已扫完请 finish」提示不可达（issue #286，PR #288）。
- 拍照预览偶发黑屏/裁切，预览图片原子发布（PR #304）。
- 检测结果处理颜色回退机制与活动状态正确传递（PR #300/#302/#303）。
- 更新机器人和视觉系统主机地址，调整抓取稳定时间。
- 更新语音指令分类器判断规则，修正任务一与复位描述表述。
- 修正 CalibrationNotReadyError 文档格式与标定状态描述的列表格式。

## [0.6.1] - 2026-08-07

### Added
- 补偿会话严格守卫（同色多候选歧义即失败、托盘位置容差、框角一致性拒学）。
- 补偿经验 XY/yaw 通道级独立启停（schema v3），v1/v2 旧经验加载自动备份清零。
- 补偿会话完成态 dismiss 出口与跨会话续学。
- 会话结构化报告页内展示与验证 verdict A/B 对比。
- 生产侧托盘选中位置偏离建图先验告警（#272，在线跟随见 #273）。
- 补偿会话整轮 0 有效样本时写 warning 日志并在页面醒目提示（目标区托盘未就位/源区无块防呆，#277）。

### Fixed
- 修复放置自动补偿 yaw 补偿施加方向反转（世界系施加取代法兰局部最右乘），学习闭环不再发散（#272）。
- 修复补偿估计器把修正增量当绝对读数导致的稳态半偏置静差（积分式递推）。

## [0.6.0] - 2026-08-06

### Added
- 新增放置自动补偿校正（issue #265）：全局层 + 按托盘残差层的双层递推经验 + 六块双模式标定会话，CLI 与 GUI 全栈（PR #266）。
- 新增吸盘垂直度标定会话全栈：垂直度测量与标定 + CLI + GUI 页面（issue #268）。
- 抓取就近对正与垂直度校正在位姿合成中的应用（issue #268）。
- KWS 唤醒词测试样本入库（git-lfs 追踪）并补充模型获取说明（kws/README.md，PR #271）。
- tests/speech 共享测试 fixture（conftest：dummy_speech_config + engine_env，PR #271）。

### Changed
- 放置补偿 yaw 误差口径重定义为块-框相对角，schema v2 自动失效旧经验并增强回归诊断与日志观测性（issue #268）。
- 意图分类提示词拓展口语触发词（"帮我看看周围有什么东西"等），拓展小模型业务边界（PR #271）。
- pytest 并发进程数 6 → 8（PR #271）。

### Fixed
- 修复盒子端回声抑制漂移：播放完成后追加 VAD 抑制窗口（issue #237 bug 2）。
- 修复机械臂探活连续失败判离线，消除"能重连但不响应"时状态条假绿。
- 修正 waypoint 文件位置与释放稳定时间参数。
- 修复 ai_live 冒烟测试被模块级图片 skipif 连坐的问题：纯文本意图用例此前从未真实运行，改用入库测试集照片与回放管线真实触发文本后恢复守卫（PR #271）。

### Removed
- 移除 AUBO PE 逐轮抓取放置程序及其注释版（PR #267）。
- 移除 Handoff 视觉/执行误差线文档。
- 移除最小 TCP 客户端示例代码。
- 删除不再需要的环境配置文件 .env.save。
- 删除零调用者的兼容 shim（migrate_calibration_storage）与配套迁移测试（PR #271）。
- 删除已无消费方的死 API（detect_pixels / load_thresholds / average_detections）与死函数（compose_place_corrections）及背书测试（PR #271）。
- 删除永远跳过的 test_integration_real.py（数据目录缺失 + 恒等点对恒真断言，PR #271）。

## [0.5.0] - 2026-08-05

### Added
- 新增视觉误差分析工具 `vision_error`：自一致性多点采样测量与离线 A/B 重算 + CLI（issue #255/#257）。
- 新增放置后复检测量工具 `place-verify`：放置后复检与执行端误差量化（issue #258）。
- 建立版本管理工作流（ADR-0010）：`main` 打正式 tag、`building` 预发布标签、hatch-vcs 动态版本。
- 新增 ASR 调试音频转储取证开关 `AUBO_SPEECH_DEBUG_DUMP_DIR`（issue #237）。

### Changed
- 前端环境面板跟随语音推理位置同步更新（issue #237）。
- 正方形规范角估计器消灭 w/h 跳变；place-verify 位置先验消歧 + 抓取角记录 + yaw 新口径（issue #260/#261）。
- 记录夹持偏置 90° 翻转根因与视觉/执行误差线排查文档。

### Fixed
- 修复 AI 盒子语音服务并存导致的互斥冲突（issue #237）。
- 机械臂独占锁收敛到写端点，修复只读轮询 409（PR #247）。

### Removed
- 完全废弃 openWakeWord（issue #248）。
- 废弃 aubo TCP 的 HOME 死码并同步命令表/ADR（issue #238）。
- 删除任务二识别调试前端页面与后端链路（issue #240）。
- 删除 backup_plans 与 distributed protocol（PR #253）。

## [0.4.1] - 2026-08-05

### Fixed
- 修复 `loop_dump` 文件名并行竞态（issue #241）。
- 修复 `test_health_not_ready` 与真实模型环境不一致的问题（issue #241）。

## [0.4.0] - 2026-08-04

### Added
- 放置校正异常线降级为纯警告，样本入库不再受 10 mm / 5° 硬限制（issue #239）。

### Changed
- 唤醒引擎配置迁移到 KWS（盒子端语音与关键词唤醒后续修复）。

## [0.3.0-exp] - 2026-08-04

### Added
- 新增盒子端语音推理模式：唤醒/VAD/ASR/TTS 全部在 AI 盒子 CPU 运行，PC 仅作为客户端（issue #231）。
- CLI 部署脚本支持 `speech` 目标与模型增量同步。

### Changed
- 盒子端推理相关文档、部署指南、AGENTS 说明同步更新。

## [0.2.5] - 2026-08-04

### Added
- 新增业务运动档案（business motion profiles）与配置面板重排。
- 新增 N 点标定目录（homography catalog）与标定层管理。
- 新增放置校正 V2 流程与 Vision 后端接缝（opencv/vm 可切换）。
- 新增装配位置先验（assembly position prior）与 GUI 路由适配器重构。

### Changed
- 场景描述超过 40 字不再静默截断（issue #213）。
- 废弃旧 `实测数据/` 目录并清理文档引用。

### Fixed
- 复位与 EAI_BOX 下拉菜单等前端问题修复。

## [0.2.1] - 2026-07-31

### Changed
- 机械臂运动命令统一支持可选速度挡位字段，抓放动作按三档收口。
- Lua 脚本改名为 `robot_tcp_server` 并兼容挡位字段空白。
- 同步脚本改名、robot 模块文件结构与抓放签名文档。

## [0.2.0] - 2026-07-31

### Added
- 新增九点自动扫点标定（nine-point auto sweep）。
- 标定页增加机械臂移动面板。

### Changed
- 抓放高度改为由 `anchor_z` 驱动，增加 Z 预检与 `movel` 直线接近（issue #125 撞机修复）。
- 软限制统一为单一规则；移除旧的 nudge limit 逻辑。
- Homography 使用颜色档案进行标定。

### Fixed
- 修复机器人连接 bug。
- 修复 pytest-xdist 默认并行配置问题。

## [0.1.1] - 2026-07-31

### Changed
- 架构深化：任务取消机制收口为 `CancellationGuard`，统一取消双机制。
- 收口 Web 可见性接缝：`read_pose` 静默 + `VisibilityPolicy` 裁决。

## [0.1.0] - 2026-07-31

### Added
- 初始可运行版本：语音/视觉/机械臂基础业务管线、VM/aubo 冒烟服务雏形、TCP 行客户端、Web GUI 等。

### Fixed
- 修复 VM 冒烟服务资源缺失与 ruff 清理问题。
- 修复探活锁竞争导致的运动中断连问题。
- 修复日志可见性与 `eai_bridge` 崩溃异常捕获问题。
