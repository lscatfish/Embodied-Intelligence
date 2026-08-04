# Changelog

本文件记录 `main` 分支上每个正式版本的显著变更。版本号与 Git 标签一一对应，版本真相源为 Git 标签。

## [Unreleased]

### Added
- 建立版本管理工作流（ADR-0010）：`main` 打 tag、`building` 预发布标签、hatch-vcs 动态版本等。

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
