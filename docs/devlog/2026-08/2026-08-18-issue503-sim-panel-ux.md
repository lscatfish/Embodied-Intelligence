# 2026-08-18 issue #503 仿真器面板与物理调试体验改进

分支：`feat/503-sim-panel-ux`（基于 sim，PR 回 sim）。Issue：#503。

## 修改文件

- `src/simulator/renderer.py`：方块彩色面绑定局部 +Z 物理面，其余五面中灰（`BLOCK_SIDE_BGR`），保留平面着光明暗
- `src/simulator/world.py`：`TABLE_HALF_EXTENT` 下沉为单一来源；隐形围栏（`_build_fence`/`_sync_fence_to_engine`，挂在 `sync_entities_to_engine` 漏斗）；`right_block`/`right_all_blocks`/`rotate_yaw` 高阶操作；`clamp_point_to_fence` 纯函数
- `src/simulator/physics/world.py`：`add_wall`（mocap 运动学墙体）+ `add_box` 碰撞组参数（`WALL_COLLISION`/`WALL_SOLREF`）
- `src/simulator/web/app.py`：`POST /api/panel/grip|release|right_block|right_all_blocks|rotate_yaw`，拖拽端点接入服务端钳制
- `src/simulator/web/static/`（index.html/app.js/panel_logic.js）：相机+状态栏 sticky 钉顶；方块按面拆材质着色；【吸取】【释放】按钮；WebAudio 抽气工作音（holding 为唯一真源）；点选+扶正+yaw 步进（±5/±45）；拖拽钳制前端镜像
- 测试：`tests_simulator/test_world_ops.py`（15）、`test_panel_ux.py`（21）、`test_renderer.py`（+3）、`panel_js/panel_ux.test.mjs`（13）
- 文档：`CONTEXT.md`（7 条新术语）、`src/simulator/AGENTS.md`、`src/simulator/web/README.md`

## 新增/变更功能点

1. 腕部相机画面与状态栏 sticky 钉在右侧栏顶部，滑条区滚动不遮挡
2. 方块只有出厂顶面（局部 +Z 物理面）有颜色，翻面后朝上面为灰、视觉检测不到（"翻了就是错了"）；软渲染与 3D 观察窗两处同步
3. 面板【吸取】【释放】按钮，与 TCP `GRIP`/`RELEASE` 同一 `SimWorld.grip()/release()` 实现
4. 吸取成功循环播放 WebAudio 合成抽气声，释放即停，吸取失败不播
5. 隐形围栏：工作台边缘（1.2m 渲染范围）恒启用 mocap 墙，随工作台位姿同步，方块/托盘不可掉出；拖拽落点服务端权威钳制 + 前端镜像
6. 姿态人工干预：方块扶正（单块/全部，持有中禁止）与方块/任务卡/托盘整板 yaw 步进，均受"锁定场景"约束

## 测试结果

- `uv run pytest tests_simulator/ -q`：基线 169 → 最终 208 全绿（新增 39）
- `node --test tests_simulator/panel_js/`：基线 24 → 最终 37 全绿（新增 13）
- `ruff check/format src/simulator tests_simulator`：通过
- 浏览器人工冒烟（子代理 B）：点选/扶正/yaw/锁场景禁用/拖拽钳制/按面着色彩像素验证通过；吸盘工作音听感未验证（headless 无音频输出）

## 评审与打回

双轴 code review（Standards + Spec）：Standards 硬违规 0（devlog 由本条补齐），打回 2 条 smell（围栏墙名常量死代码、yaw 变换重复代码）；Spec 打回 2 条（全部扶正独立可用、右键拖拽误触发点选）。打回修复见后续提交。

## 遗留问题 / 下一步

- 吸盘工作音的最终听感需现场人工试听微调
- 持有方块推向围栏时 weld 约束下可能"臂走块留"（spec 未覆盖的物理边界，观察后再定）
- ADR 0020（彩色面绑定物理面 + 隐形围栏决策记录）经用户确认暂缓
- 托盘拖拽钳制按未旋转 half_x/half_y 内缩，45° 旋转时角点可探出围栏约 3cm（按 spec 字面执行）
