# 2026-08-22 N点标定全流程自动化（issue #734，ADR 0024）

## 背景

现场复盘发现 N点标定体验断裂：前端 start 后自动连发 anchor confirm（点开始即抬臂，
用户失去页面点动对准路径）；首标归中走机械安装偏移盲猜且无拍照复检；扫点步长手填
与「铺满视野」裁决之间缺反算环。grilling 会话拍板翻案 #670 期 2「归中一步到位、
不迭代」裁决，决策全文见 `docs/adr/0024-homography-auto-locate-centering.md`。

## 修改文件

- `src/embodied_agent/calibration/homography/locate.py`（**新增**）：归中定位模块——
  `Locator` 协作者（粗定位 3 帧 → 归中 → 复检迭代 → 收尾步长反算 + 可达性硬闸）+
  纯函数 `solve_pixel_jacobian` / `jacobian_centered_pose` / `auto_grid_steps_mm`。
- `src/embodied_agent/calibration/homography/sweep.py`：`HOMOGRAPHY_SEQUENCE` 移除
  `AnchorTouchStep`、新增 `LocateCenterStep`（序列 = tip → locate → sweep → review）；
  `_start` 前置记录 anchor（GETPOSE + z 校验，不移动机器人）；tip prepare 自动下降
  回 anchor 接触高度；jog 仅 tip 相位放行；会话新增 locate 子状态显式字段。
- `src/embodied_agent/gui/api/homography.py`：`grid_step_mm` 可空（None = 自动步长）。
- 前端 `HomographyView.vue` / `api.js` / locales（zh/en）：start 不再连发 anchor
  confirm；locate 相位自动接力（`continueAutoFlow`/`runLocateLoop`）；「自动步长」
  勾选默认开；tip/anchor 文案更新。
- 测试：`test_homography_sweep.py`（34 项适配 + locate 新测试 5 项）、
  `test_homography_cancel.py`、`test_calibration_api.py`（夹具改位姿响应式渲染）。
- 文档：calibration/gui/motion 三处 AGENTS.md、CONTEXT.md（光心归中/粗定位/归中复检
  三术语）、ADR 0024。

## 新增/变更功能点

1. **anchor 前置 start**：点开始即记录标定块基准（z 校验不过 400 拒绝），不再有
   start 后的 anchor 确认步，臂不再「点开始即抬起」。
2. **locate 归中定位步**（首标无模型全自动）：回观察位 → 3 点粗定位解像素雅可比
   （取代机械偏移盲猜）→ 归中 → 拍照复检（容差图宽 2%，最多修正 2 轮，不收敛显式
   报错）；有模型直接一步归中 + 复检。
3. **扫点步长自动反算铺满视野**：用户只选行列数，X/Y 步长由像素-per-mm + 实际
   分辨率反算（最外落点 ≈ 0.435×图宽/高），长方形画幅自然得长方形网格；手填降级
   为高级覆盖；可达性硬闸迁入 locate 收尾。
4. **tip 双触就地自动化**：prepare 抬 50mm 转 ±45° 后自动下降到 start 记录的
   anchor 接触高度，不再要求人工 z 点动（守卫全保留）。

## 测试结果

- `tests/embodied_agent/calibration/test_homography_sweep.py`：34/34 通过（含 locate
  新测试 5 项）。
- 全量 `uv run pytest tests/ -q`：**1923 passed / 21 skipped（既有环境 skip：
  LM Studio/语音模型缺失）/ 0 failed**；`ruff check tests/ src/` 零告警。
- 存量适配要点：REST 夹具改位姿响应式渲染（locate 粗定位要求检测像素随臂位姿
  变化）；`fail_calls` 调用序号随 locate 4 帧位移；质量闸换算测试两组 build 隔离
  子目录（locate 会消费盘中已发布模型）。

## 遗留问题

- #735：杯尖双触领域上属工具标定，长期从相机标定序列拆出为独立模块。
- `centered_capture_pose` 无模型机械偏移 fallback 分支生产侧已无调用方（保留为
  原语契约，有测试锁定）；若后续确认无用可删。
