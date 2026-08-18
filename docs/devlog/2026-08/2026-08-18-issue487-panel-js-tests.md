# 2026-08-18 issue #487：面板交互纯逻辑抽层 + node 单测基建（#443 拖拽 z 回归）

## 背景

仿真 Web 面板前端 app.js 的行为此前只有「读源码字符串断言」防护（脆、测不到行为）。
#482 已把前端改成纯渲染 + 事件回传。本票落地行为测试基建（候选 G）：把不依赖
three.js 的拖拽纯逻辑抽成独立 JS 模块，用 node 内置 test runner 单测覆盖
（含 #443 拖拽 z 保持回归）；真浏览器验证不进仓库自动化，由用户手动执行
（清单见 issue #487）。

## 修改文件

- `src/simulator/web/static/panel_logic.js`（新增）：拖拽纯逻辑模块，无 three/DOM
  依赖，node 可直接 import。含：`computeGrabOffset`（抓取偏移，#441）、
  `dragPreviewCenter`（对象中心 = 鼠标 + 偏移）、`createDragSession`/`dragMove`
  （拖拽会话状态机，#443 回归核心：pointermove 不得把 z 置 0）、`submitLocal`
  （基系点 + 工作台位姿 → 局部系 x/y，对象 yaw 原样保留）、`shouldApplyPoll`
  （冻结/epoch 作废判定，#437）。
- `src/simulator/web/static/package.json`（新增）：`{"type": "module", "private": true}`，
  使 node 按 ES module 解析 panel_logic.js（浏览器端 .js 由 StaticFiles 按
  application/javascript 提供，.mjs 会落 text/plain 故不用）。
- `src/simulator/web/static/app.js`：壳层改造——顶部 import panel_logic 各纯函数；
  删除本地 `submitLocal` 定义；pointerdown 改经 `createDragSession` 建会话（记录
  抓取偏移 + 按下 z）；pointermove 改经 `dragMove` 出预览（z 保持）；pointerup 改经
  `dragPreviewCenter` + `submitLocal`；pollView 改经 `shouldApplyPoll`。事件监听 →
  调纯逻辑 → 摆 three 对象，行为不变（托盘/任务卡/工作台 z 语义原样保留）。
- `tests_simulator/panel_js/panel_logic.test.mjs`（新增）：node 内置 test runner 单测
  12 例——#443 回归（pointerdown→move×N→up 序列断言被拖对象 z 全程 = 初始 z、永不
  置 0）、抓取偏移语义（中心不吸附鼠标、多次 move 不累计漂移）、submitLocal 换算
  （含工作台 yaw ≠ 0，与 SimWorld.base_to_table 一致，浮点容差断言）、冻结/epoch
  作废语义（force/冻结/失配/正常四态）。
- `tests_simulator/test_panel_app.py`：`test_panel_view_endpoint_and_frontend_consumes_view`
  适配——断言 panel_logic.js 存在且被 app.js `from "./panel_logic.js"` 消费（行为防护
  移交 node 单测，不断言纯逻辑内部文本，避免复刻脆性）；其余视图消费/无平行世界
  模型断言保留。
- 文档：`src/simulator/AGENTS.md`（web/ 条目补抽层说明 + 「测试」段补 node 运行方式）、
  `src/simulator/web/README.md`（static/ 目录清单 + 「前端纯逻辑测试」小节：运行命令、
  测试目录、真浏览器验证归用户）。

## 新增/变更功能点

1. 拖拽纯逻辑单一模块（panel_logic.js），无 three/DOM 依赖，node 直接 import 单测。
2. node 单测 12 例覆盖 #443 回归（z 全程保持）/ #441 抓取偏移 / submitLocal（yaw≠0）/
   #437 冻结 epoch，行为防护从「字符串断言」升级为可执行行为测试。
3. app.js 壳层变薄：事件监听 → 调纯逻辑 → 摆 three 对象；对外行为零变化。

## 测试结果

- `node --test "tests_simulator/panel_js/*.test.mjs"`：12 passed。
- `uv run pytest tests_simulator/test_panel_app.py -v`：18 passed（含适配后的视图消费断言）。
- 全量 `uv run pytest tests_simulator/ -v`：138 passed，16 warnings（fastapi/httpx
  弃用告警，与本次改动无关）。
- `uv run ruff check tests_simulator/test_panel_app.py src/simulator/web/app.py`：通过；
  `ruff format --check` 通过。node 侧 `node --check app.js / panel_logic.js` 语法通过。

## 遗留问题 / 下一步

- 真浏览器验证由用户手动执行（issue #487 清单）：拖拽方块全程贴台不沉（#443）、
  拖拽托盘/任务卡/工作台、锁定开关、随机/重置、任务卡上传；待 #457/#469 落地后补
  机械臂按钮六自由度点动、锁定态仅机械臂可调、滑块实时调参。
- #457（机械臂按钮）/#469（滑块）落地时各自自带行为用例（写入其验收标准）。
