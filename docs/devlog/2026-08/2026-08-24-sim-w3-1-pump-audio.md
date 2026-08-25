# 2026-08-24 仿真 app.js 泵音独立件 pump_audio.js（issue #871，sim 侧）

## 背景

issue #871（母 issue #867 sim W3 第一步）：把 `web/static/app.js`（1145 行）中内联的
水泵音模拟独立成 ES module `web/static/pump_audio.js`，app.js 收窄。纯搬迁 + import
路径改动；**泵音判定仍走 `panel_logic.js` 的 `shouldRunSuctionPump` 单一实现（禁止
复制判定）**。第二步（控制器分区）见 #872。

## 修改文件

- 新建 `src/simulator/web/static/pump_audio.js`：`export class PumpAudio`（ensure/start/
  stop 三段 Web Audio 逻辑原样迁移）+ `export function applyPumpSound(view)`；判定从
  `./panel_logic.js` import `shouldRunSuctionPump`（纯逻辑模块，依赖方向正确）
- `src/simulator/web/static/app.js`：删内联 `PumpAudio` 对象与 `applyPumpSound` 函数、
  从 panel_logic import 清单移除 `shouldRunSuctionPump`、新增
  `import { PumpAudio, applyPumpSound } from "./pump_audio.js"`；**`applyPumpSound` 调用点
  （applyView 轮询刷新处）与 pointerdown 首次手势解锁监听原样保留**
- `src/simulator/AGENTS.md`：web/ 条目（第 32 行超长单行）静态前端段落增量追加
  pump_audio.js 一句（字符级插入，未重排/未格式化该行——#872 也要改同一行）
- 新建 `docs/devlog/2026-08/2026-08-24-sim-w3-1-pump-audio.md`（本文件）

## 变更要点

1. **对象字面量 → class**：原 `const PumpAudio = {...}` 迁移为
   `export class PumpAudio`（`static ctx`/`nodes` 类字段 + `static` ensure/start/stop
   方法），方法体逐字不变（master gain 0.05 + 白噪声 buffer 源带通 700Hz/Q0.8 +
   55Hz pulse + 12Hz LFO 深度增益调制，三节点链参数不改）。沿用搬迁前单例用法：
   **ensure/start/stop 必须 static**（this 即类、this.ctx/this.nodes 即静态字段，
   经类直接调用 `PumpAudio.ensure()/start()/stop()` 与对象字面量语义逐字一致）——
   类实例方法挂在原型上、不在类对象上，面板轮询的静态调用拿不到（见下「修复记录」）。
2. **applyPumpSound 同件承载**：判定只调 `shouldRunSuctionPump(view?.toolhead?.pump_on)`
   决定播/停，无复制判定。
3. **app.js 只留接线**：import + pointerdown 解锁监听 + applyView 内播停调用点，
   其余逻辑零改动。

## 修复记录（浏览器验证 blocker）

主会话浏览器复验发现首版实现 blocker：迁移成 `export class PumpAudio` 时方法误写为
**实例方法**（非 static）——类实例方法挂在原型上、不在类对象上，而调用点是静态调用
（applyPumpSound 与 app.js pointerdown 监听都经类直接调 `PumpAudio.start()/stop()/
ensure()`），面板轮询每帧抛 `TypeError: PumpAudio.stop is not a function`。node 单测
只覆盖 panel_logic.js 抓不到（本票合入门槛 = 真浏览器验证抓到的）。

修复：方法全部改 **static** + 状态字段改 **static**（`static ctx = null; static nodes =
null;`，this 即类、this.ctx/this.nodes 即静态字段），三节点链/参数/注释语义逐字不变，
文件头注释同步改为「必须 static」说明。node 运行时 import 校验
`typeof PumpAudio.ensure/start/stop === "function"` 全部通过。

## 行为不变红线核查

- 播放条件（pump_on 真源）、首次手势解锁（pointerdown once）、三节点链参数全部未动
- `shouldRunSuctionPump` 单一实现未动（panel_logic.js 零改动，node 单测不涉及）
- 未向 panel_logic.js 新增导出；未动其现有测试
- `index.html` 无需改（app.js 为入口 `type="module"`，import 链自解析，已核实）
- 跨模块共享常量：泵音音量/频率参数仅 pump_audio.js 内部使用，无跨模块共享需求，
  未复制进 panel_logic

## 自查项

- `node --check` 对 app.js / pump_audio.js 均通过（ES module 语法）
- `grep -n "shouldRunSuctionPump" src/simulator/web/static/app.js` == 0
  （app.js 不再直接 import/使用判定，全部收敛到 pump_audio.js）
- app.js 仍保留：`import { PumpAudio, applyPumpSound }`（:52）、pointerdown 解锁监听
  （:77）、applyPumpSound 调用点（applyView 内，:213）
- `git diff src/simulator/AGENTS.md` 仅 web/ 行一处字符级插入，无换行/重排

## 测试结果

- `node --test "tests/simulator/panel_js/*.test.mjs"`：全绿（panel_logic 未动，回归基准）
- `uv run pytest tests/simulator/ -v`：全绿（WebGL 语义测试无浏览器 skip 属正常）
- `uv run ruff check src/ tests/`：通过（0 错误）
- `uv run ruff format src/ tests/`：通过（无文件需格式化）

## 遗留问题 / 下一步

- **真浏览器人工验证（合入门槛，由主会话负责）**：打开面板 → grip 开泵听到泵音、
  release 关泵停音；首次交互前无报错（AudioContext 策略）；console 无 import 404
  （`pump_audio.js` 路径可达）。验证要点见交付报告。
- 观感参数如需调整由主会话（有视觉）亲调（HANDOFF 工作规矩），本票参数零改动。
- `web/README.md` 静态模块清单（static/ 目录形态表）未更新 pump_audio.js——该文件
  不在本票文件面白名单内，由主会话在收口时决定是否补（建议随 #872 或单独 doc 票）。
- 母 issue #867 由主代理回写一行结论并合入 sim。
