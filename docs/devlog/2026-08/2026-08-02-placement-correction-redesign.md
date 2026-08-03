# 2026-08-02 放置微调校正机制重做

## 本次修改文件

- 校正核心：`src/embodied_agent/calibration/placement.py`、`placement_session.py`、`storage.py`；退役 `calibration/offset.py`。
- 标定与坐标链路：`calibration/homography_catalog.py`、`vision/opencv/color_profile.py`、`vision/opencv/backend.py`、`vision/vm_adapter.py`、`transform/coordinate.py`。
- 机械臂与任务接线：`robot/service.py`、`robot/operation_gate.py`、`agent/orchestrator.py`、`debug/arm_routes.py`、`gui/api/homography.py`、`cli.py`、`config.py`。
- GUI 后端：`gui/api/placement_correction.py`、`gui/api/router.py`、`gui/server.py`。
- GUI 前端：`frontend/src/views/PlacementCorrectionView.vue`、`CalibrationView.vue`、`api.js`、`frontend/src/router/index.js`、`App.vue`、中英文文案。
- 测试：放置校正数学/会话/路由、机械臂服务、路由契约、存储迁移、配置热更新与 VM 适配相关测试。
- 文档与运行目录：根 `AGENTS.md`、GUI/视觉模块 `AGENTS.md`、架构/配置/Agent/坐标/变换/机械臂设计文档、启动与 N 点标定指南、`tests/AGENTS.md`、`.gitignore`、`docs/adr/0006-placement-correction-consensus.md`。

## 新增与变更功能

- 删除旧固定偏移校核机制，建立独立的六自由度放置校正模型。
- 新增“自动抓放至贴近托盘 → 键盘六轴点动 → 确认样本”的会话服务与独立页面。
- 样本可任意创建、逐条启停；有效启用样本参与刚体补偿平均。异常样本默认停用，支持二次确认后强制启用。
- 微调样本绑定来源区、托盘底面、托盘物块上表面三类 Homography 默认层指纹；层缺失或指纹变化时不允许回退或沿用旧样本。
- 正式放置使用六自由度校正，不再执行额外下压偏移，尽量避免压缩吸盘弹簧和物块滑动。
- 运行时标定数据统一迁移至 `calibration_data/`。颜色档案允许校验后迁移；旧 Homography 与固定偏移数据不沿用。
- 新增全局 `RobotOperationGate` 机械臂操作租约，互斥 Agent 正式任务、Homography 扫点、放置校正长会话与逐请求调试操作；恢复确认态继续占用，防止不同流程交错下发运动命令。
- 正式放置通过 `PlacementCorrectionService.current_correction()` 仅读取内存快照，热路径不访问磁盘或标定目录；样本启停/删除与基础标定变化时显式重建快照。
- Homography schema v2 严格校验完整标定法兰位姿、内容摘要和指纹；缺层、旧格式、用途不匹配或观察姿态越界时明确失败，不允许 Homography 回退。
- 重投影误差超过 3 px 的告警层默认安全：发布后不自动成为默认层，同名重标为告警层会清除原默认指针；只有二次确认后才可强制设为默认。
- N 点扫点颜色检测遵守锁定边界：存在颜色档案但空检时直接跳过该点并引导重采；仅档案缺失时使用默认颜色阈值，不再走 `UNION`/`fallback`。Homography 仍为零回退。
- 最终评审将放置校正会话标记的原子写入（含 `fsync`）与删除全部移至 `asyncio.to_thread`，避免文件 I/O 阻塞事件循环。
- `continue` / `end` 返回状态时涉及的 Homography 目录检查与样本读取同样移至 `asyncio.to_thread`；`HomographySweepService` 模块说明同步删除已退役的 `UNION` / `fallback` 描述。
- 实时预计全局平均遵守样本生效语义：当前人工修正一旦达到异常阈值，预计值保持现有有效样本平均；异常样本确认后默认停用，只有二次确认强制启用后才参与全局平均。

## 测试结果

- 受影响回归测试：70 passed。
- 放置数学/会话事务测试：12 passed。
- 存储迁移专项测试：3 passed。
- 前端 `npm run build`：通过。
- Ruff 全仓检查：通过。
- 首次全量测试：896 passed、8 skipped、2 failed。两条失败均因 E2E 仍使用旧 Homography fixture，该 fixture 被新的 schema 校验正确拒绝。
- E2E fixture 已改为通过生产 `HomographyCatalog` 发布 schema v2；原两条失败单独重跑：2 passed。
- 最终全量测试：`uv run pytest tests/ -q`，906 passed、8 skipped；无失败。
- 最终前端 `npm run build`：通过。

## 遗留问题与下一步

- 现场必须重新完成来源区物块上表面、目标托盘底面、目标托盘物块上表面三类 N 点标定，并分别设置默认层。
- 三类标定完成后，按实际物块采集一个或多个放置校正样本，验证样本平均、异常强制启用和层指纹失效行为。
- 需要真机确认轻触余量、六轴键盘方向、吸盘弹簧压缩量以及取消额外下压后的最终落位精度。
