# issue1163：前端一次性提示定时器不清旧——抽共用工具并同 PR 收口 #1080

## 背景

全仓静态扫描（分块 S11-frontend-a）出的定时器竞态：`EaiBoxEnvPanel.vue`（3s）与
`SpeechServicePanel.vue`（4s）的 `show(ok, text)` 每次都 `setTimeout` 挂一个清除定时器，不
`clearTimeout` 旧定时器。连续提示时**前一条**的定时器会在自己到期时刻把 `message` 置空，
后一条提示活不满自己的生命周期、被提前清除。赛事场景：加载失败后再保存失败，最新失败原因
一闪而过，操作工拿不到真实原因只能盲重试。

复查子代理判定属实（与 #1080 同根因、同修法）。动手前核实发展历史：SpeechServicePanel 的 4s
定时器源于 #231（commit 0eda5ad0，2026-08-04 推理位置切换引入）；EaiBoxEnvPanel 的 3s 定时器
源于 EAI_BOX .env 编辑面板引入时；两者均无再往设计，纯遗漏。

## 方案取舍

#1080 复查建议"内联最小修复"（data 加 `messageTimer` + show 入口 clearTimeout + beforeUnmount）。
#1163 复查建议"首选抽共用小工具、与 #1080 同 PR 收口"，理由是仓库「同一功能禁止重复实现」硬规则
——两处各自内联修会把同构缺陷变成同功能重复实现。

采纳后者：新增 `frontend/src/utils/messageTimer.js`，`createMessageTimer()` 暴露 `set(fn, delayMs)` /
`clear()`（set 先清旧定时器再挂新定时器，clear 供卸载清理）；两个组件 `show()` 改走该工具并补
`beforeUnmount`。不改 `show` 对外签名（各 3 个调用点不变）、不改消息语义、不动 `loadRevision`
既有竞态防护、不引入全局 toast 库。`ArmMovePanel.vue` 常驻提示是设计差异而非缺陷，不在本次范围。

## 改动（分支 fix/1163-message-timer，基于 building）

- 新增 `frontend/src/utils/messageTimer.js`：共用自动清除定时器。
- `EaiBoxEnvPanel.vue` / `SpeechServicePanel.vue`：import + `created` 建句柄 + `beforeUnmount`
  clear + `show()` 改用 `this.messageTimer.set(...)`（3s / 4s 语义不变）。
- 新增 `tests/unit/messageTimer.test.js`：到期执行 / 覆盖旧定时器 / clear 后不再触发。
- 新增 `tests/components/EaiBoxEnvPanel.test.js`（此前零测试）：连续两次 show 后推进虚拟时间至
  第一次定时器到期，断言第二条消息仍在（锁死「定时器不跨消息」契约）；卸载时清除未到期定时器不报错。
- `tests/components/SpeechServicePanel.test.js` 追加同契约测试：绕开既有 `vi.spyOn(vm,'show')`
  mock，直测组件方法。
- 重建 `frontend/dist/`（index.js / index.css）随 PR 提交。

## 测试结果

- `npm test` 全量 10 文件 48 条通过（新增 7 条：util 3 + EaiBoxEnvPanel 2 + SpeechServicePanel 1）；
  未跑后端 pytest（纯前端变更，无后端改动）。

## 遗留

- 全前端尚有三种 `show(ok,text)` 形态，第三种 `ArmMovePanel.vue:316`（常驻提示）为设计差异、
  无失败链，未达开票门槛；若未来第四次出现同类定时提示，按 #1163 复查约定"第三次出现必须上工具"，
  届时再统一约定。
