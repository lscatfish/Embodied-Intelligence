# 2026-08-02 装配位置先验

## 修改内容

- 新增 `src/embodied_agent/agent/tasks/assembly_position_prior.py`：`AssemblyPositionPriorBuilder` 通过唯一公开接口 `build(tasks)` 建立可选装配位置先验。
- `AssemblyTaskRunner` 在 `CAPTURE_POSITIONS=3` 时调用先验构建器，与任务复述并行；其余抓放流程不变。
- `VisionService.position_prior_colors()` 为先验采样提供颜色门：OpenCV 仅采纳有本地颜色档案的颜色，VM 视内部标定经验有效。
- 更新根 `AGENTS.md`、agent/vision 模块 `AGENTS.md` 与架构/视觉设计文档，明确该机制不是 Homography 或完整地图，只用于多同色候选排序。

## 业务语义

- 位置先验不参与颜色检测、Homography 解算、候选过滤或颜色完整性判断。
- 采样保持 B/T 两区 obs → left → right 的站位顺序，20 mm 重复站位去重，50 mm 发散样本拒绝。
- OpenCV 每个有效站位同帧多色检测；VM 保持逐色检测。先验缺失或样本不足不会阻断正式装配。

## 测试结果

- 公开 seam：11 passed。
- 聚焦测试：41 passed。
- agent + vision：526 passed，2 skipped。
- E2E：`uv run pytest tests/e2e/ -q`，6 passed。
- 真实 LM Studio 回放：`uv run pytest tests/replay/test_e2e_replay.py -v`，1 passed（43.81 秒，实际执行，未跳过）。
- 全量：`uv run pytest tests/ -q`，896 passed，8 skipped，72 warnings（87.19 秒）。
- Ruff：通过。

## 下一步

- 结合真机站位与颜色档案，验证装配位置先验对现场同色干扰的排序效果。
