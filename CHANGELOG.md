# Changelog

本文件记录 `main` 分支上每个正式版本的显著变更。版本号与 Git 标签一一对应，版本真相源为 Git 标签。

## [Unreleased]

### Added
*（待下次发布整理）*

### Changed
*（待下次发布整理）*

### Fixed
*（待下次发布整理）*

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
