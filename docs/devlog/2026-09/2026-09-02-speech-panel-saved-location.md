# 2026-09-02 SpeechServicePanel 草稿/saved 口径修复（issue #1081）

## 问题核实结论

issue #1081 为**真问题**。票面（已复查）描述的 `SpeechServicePanel.vue`
三处草稿口径使用属实，独立核实一致：

- **重启确认条件**（`saveEngine`，原第 182 行）用草稿
  `this.inferenceLocation === 'pc'` 判断。场景 A：saved=pc 实际生效、
  操作工先把草稿点到盒子端再保存引擎时，草稿是 box → 不弹重启确认，落到
  "盒子端推理需重部署"提示分支；但本地语音服务仍按 saved=pc 在跑且用旧引擎
  （`.env` 已改、进程未重启），唤醒行为与预期不符且界面无报错。
- **保存提示分支**（原第 196 行）用草稿 `this.inferenceLocation === 'box'`
  判断，与重启确认同一口径错误。
- **启动按钮禁用条件**（模板原第 38 行）用草稿 `locationDraft === 'box'`。
  场景 B：saved=box 已部署、草稿切回 pc 未应用 → 按钮放行，可拉起本地语音
  服务，但后端 `SpeechClient` 实际指向盒子端，本地服务空转，与
  `EaiBoxPanel` 以 saved 做路由一致性判断矛盾。

后端佐证（`src/embodied_agent/gui/api/speech.py`）：

- `GET /api/speech/status` 在 `speech_inference_location == "box"` 时返回盒子
  `/health` 代查结果（`running = health.ready`），即 saved=box 时
  `status.running` 反映的是盒子健康度而非本地服务——用草稿做本地服务相关
  性判断在语义上就是错的。
- `POST /api/speech/env` 只写 PC 根 `.env` 与 `speech_dist/.env`，不重启
  运行中的本地服务；"PC 端推理需重启本地语音服务生效"由前端完成，重启确认
  必须以 saved 口径判定本地服务是否属于已应用路由。

契约依据：`src/embodied_agent/gui/AGENTS.md`「语音推理位置与盒子端部署 REST
契约」明确 `EaiBoxPanel.vue` 以 saved 推理位置（非草稿）判断当前单活服务是否
匹配已应用路由（`EaiBoxPanel.routingMatches` 即用 `savedInferenceLocation`）。
`SpeechServicePanel` 本次改为同口径，前后一致。

## 改动

- `src/embodied_agent/gui/frontend/src/components/SpeechServicePanel.vue`：
  三处由草稿口径改为 saved 口径，其余草稿编辑体验（下拉即时联动、
  `locationDirty` 待应用提示、应用失败回滚）不变：
  1. 启动按钮 `:disabled` 的 box 判断 `locationDraft === 'box'` →
     `savedInferenceLocation === 'box'`；
  2. `saveEngine` 重启确认条件 `this.inferenceLocation === 'pc'` →
     `this.savedInferenceLocation === 'pc'`；
  3. `saveEngine` 盒子端提示分支 `this.inferenceLocation === 'box'` →
     `this.savedInferenceLocation === 'box'`。
- `src/embodied_agent/gui/frontend/tests/components/SpeechServicePanel.test.js`：
  补两个回归 case（saved=pc/draft=box 保存引擎仍弹确认并重启本地服务；
  saved=box/draft=pc 启动按钮仍禁用），mock 补 `speechStart`/
  `speechStop`/`updateSpeechEnv`。
- `src/embodied_agent/gui/frontend/dist/` 随 `npm run build` 重建并同提交。

## 测试结果

前端门禁（CI 临时关闭本地兜底，对照 `.github/workflows/ci.yml` frontend job）：

- `npm ci`：成功（167 packages）；
- `npm test`（Vitest）：15 文件 / 82 测试全通过（含新增 2 个）；
- `npm run build`（Vite）：成功，dist 重建。

## 遗留问题

无。后端无改动。
