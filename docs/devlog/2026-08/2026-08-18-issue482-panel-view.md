# 2026-08-18 issue #482：面板内部视图通道 GET /api/panel/view——引擎真值直喂前端

## 背景

仿真 Web 面板（three.js）此前只消费对外快照 `/api/snapshot`，其中方块没有 z/姿态字段，
前端被迫自建「平行世界模型」（自算 z、自建几何常量表、自写坐标换算），issue #443 的
拖拽 z 下沉就是它的症状。ADR 0019 早已预留「内部信息走 sim 自有面板内部通道」；
本票落地这条通道，前端改为纯渲染 + 事件回传。对外 snapshot 字段一字不动是最高红线
（test_world_model 的 schema 守护继续兜底）。

## 修改文件

- `src/simulator/world.py`：新增 `panel_view()`（面板视图，sim 内部通道）与
  `_toolhead_dict()`（snapshot/panel_view 共用 toolhead 段构造，去重复）；snapshot()
  改用 `_toolhead_dict()`，对外输出逐字段不变。`panel_view()` 载荷：blocks[] 局部系
  x/y/yaw + state + pose3d（基系 x/y/z + 四元数，从引擎读，与 renderer 同一路径）；
  tray 局部系位姿 + 槽位 + pose3d（板心 = 台面上 thickness/2，姿态 = 基系 yaw 四元数，
  与 renderer 托盘路径一致）；task_cards 局部系 + 基系坐标（含卡 z 高度 CARD_Z）；
  geometry（BLOCK_EDGE / Plate 半宽半深厚度 / 任务卡半尺寸 / SLOT_PATCH_HALF /
  TABLE_HALF_EXTENT，单一事实源 = 实体与模块常量）；toolhead 与对外快照原样一致。
- `src/simulator/web/app.py`：新增 `GET /api/panel/view`（`world.panel_view()` 原样透出）；
  全部裁判 POST（blocks/tray/cards/workbench move、lock、randomize、reset、card image
  上传）返回体统一切为视图载荷（唯一消费者是本前端，属内部通道）；模块 docstring 同步。
- `src/simulator/web/static/app.js`：纯渲染 + 事件回传重写——删除 z 启发式（含吸附块
  tip_base[2] 推导）、几何常量表、tableToBase/baseToTable/quaternionToRpyDeg；渲染用
  基系 3D 位姿（方块翻倒按四元数真实呈现，z 单一事实源 = 引擎）；几何尺寸读视图
  geometry 建场景；拖拽提交仍用局部系 x/y/yaw（POST 载荷不变，松手时经唯一保留的
  base→local 换算回传）；拖拽 pointermove 不再自管 z（#443 症状随平行世界模型删除
  消解，保持 #441「对象中心跟随鼠标 + 抓取偏移」语义）；状态栏 RPY 改用 three.js
  Euler('ZYX')（与旧手写公式逐位一致，已 node 实测验证）。
- `tests_simulator/test_world_model.py`：新增面板视图结构断言（字段齐全、与引擎真值
  一致——预期值经 SimWorld 公开行为/引擎读数获得，不复制生产数学）、tray/task_cards/
  geometry 断言、pose3d 携带引擎真实 z 断言（#443 根因证据）。
- `tests_simulator/test_panel_app.py`：`test_panel_view_endpoint_and_frontend_consumes_view`
  重写（视图端点行为 + app.js 消费方式：无 tableToBase/baseToTable/几何常量表/tip_base/
  quaternionToRpyDeg）；`test_card_image_upload_and_fetch` 适配（POST 返回体改视图载荷，
  任务卡条目不再含内嵌 image 引用）。
- 文档：`src/simulator/AGENTS.md`（web/ 条目 + 关键语义新增「面板视图」条目）、
  `src/simulator/web/README.md`（目录说明补内部视图通道 + 前端纯渲染语义）。

## 新增/变更功能点

1. `GET /api/panel/view`：引擎真值直喂前端（z/四元数/几何表），前端不再自建平行世界模型。
2. 裁判 POST 返回体统一切为视图载荷；对外 `GET /api/snapshot` 保留不动（协议红线）。
3. 方块翻倒姿态在面板真实呈现（四元数直接进 three.js）；落槽/台面 z 由引擎给定。
4. 拖拽不再自管 z——#443 拖拽下沉随平行世界模型删除根因消解。

## 测试结果

- `uv run pytest tests_simulator/test_world_model.py tests_simulator/test_panel_app.py`：
  52 passed（含新增视图结构/端点用例）。
- 全量 `uv run pytest tests_simulator/` 与 ruff 见批次收尾（PR 合并前全绿核对）。

## 遗留问题 / 下一步

- 行为级前端测试（拖拽 z、滑块等）归后续候选 G 子票，本票不做（范围外）。
- 前端无头冒烟（真浏览器点选）未在本环境执行，渲染正确性依赖代码走查 + 字符串断言，
  建议合并后开面板人工核一遍。
