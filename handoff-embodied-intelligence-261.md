# Handoff — Embodied-Intelligence 视觉/执行误差线（2026-08-05）

## 当前状态（刚完成）

issue #261（夹持偏置 90° 翻转根因）已**实锤并闭环**，PR #262 已合并入 `building`（9b7af86），分支已清理。
本地在 `building` 分支，与 origin 同步，工作区干净。

- 根因机制、全部证据、实锤记录、数据位置、复现方法：见 **`docs/夹持偏置90度翻转-放置偶发偏差根因猜想.md`**（最高优先级唯一维护文档，第 7.2 节是实锤记录）。
- 实锤会话：`data/place_verify/20260805_123303/`（修复版 10 轮：抓取角零跳变、奇偶振荡消失、残余恒定偏置 2.4~2.75mm）。
- issue 状态：#261 CLOSED（实锤评论附证据）；#260 OPEN（工具侧两项已修并打勾，见 issue 内 2026-08-05 评论的勾选项）。

## 接下来的事（按优先级）

1. **用户执行六自由度放置校正（ΔT_mean 采样）**——吃掉 2.4~2.75mm 恒定残余偏置。校正后复跑 place-verify（`uv run python tools/place_verify/main.py --block-color GREEN --tray-color YELLOW --rounds 10`），预期逐轮偏差收敛到 <0.4mm 散布；生产偶发 1~2mm 应断根。用户可能把新会话目录丢回来要求分析。
2. **#260 生产侧后续勾选项**（比赛期间明确不动，等用户发起）：VisionService `first_available` 沉默回退改显式歧义；启动 preflight 同色干扰警告；生产同色放置确认审计。分析入口：`src/embodied_agent/vision/service.py:447-464`（nearest_mapped_hint 已有，缺先验时沉默 first_available）。
3. **预存 flaky**：`tests/ai/test_ai_retry.py::TestNoSdkRetry::test_retryable_500_is_not_retried`（#209 引入的重试时序断言，约 1/3 概率失败，与视觉线无关）。用户尚未决定是否开 issue——被问到再提。

## 关键规则（违规高发点，务必遵守）

- `uv run python ...`，**禁止裸 python**（主项目 uv 环境；worktree 用主项目 .venv 解释器）。
- 单测试 <5s；缺数据在环境补齐不 skip；改测试前先最小复现。
- 文档修改派 `doc-editor`（haiku）；批量提交派 `git-committer`（haiku）；例外：**`docs/夹持偏置90度翻转-放置偶发偏差根因猜想.md` 只能主会话维护**（用户明确"你只用维护这个文档"）。
- 整票子代理仅用户明确要求时才派；默认主会话做实现。
- tools/ 可 import src 公共能力；src 禁静态 import tools（importlib 插件加载例外）。
- PR 合并：验收通过后 `gh pr merge --admin --merge --delete-branch`（合到 `building` 非默认分支，`Closes #x` 不会自动关 issue，需手动关）。合并后收尾：同步 building → 删本地/远端分支 → fetch --prune。
- 生产安全红线：抓放走 movel hover→descend→grip/release→ascend（#125/#162）；零跨用途层回退（#159）。

## 本票的架构事实（换 agent 最易踩的坑）

- 角度唯一注入点：`src/embodied_agent/vision/opencv/backend.py:227` → `HomographyModel.transform_angle`（现为规范角：平行边向量平均 + mod 90 + 4θ 圆平均，[-45°,45°)）。`compute_pick_target` 直接把它当法兰 rz。
- VM 后端角度是 VisionMaster 自产、**未折叠**——两后端口径不一致是有意边界（生产用 OpenCV 后端）。
- place-verify 消歧：`tools/place_verify/analysis.py` 的 `select_nearest_object`（20mm 容差）；四处消费点在 `verify_session.py`（槽内/空区复检、源区抓取、托盘框现测）。
- r01 异常是已知规律：每组会话第 1 轮抓手摆初始块，统计分析应剔除。
- 生产已有位置先验建图：`src/embodied_agent/agent/tasks/assembly_position_prior.py` + `WorldState.mapped`。

## Suggested skills

- 分析新测量会话数据时：`/mattpocock-skills:grilling`（用户惯用的需求拷问，修 bug/定方案前先 grill）
- 实施修复时：`/mattpocock-skills:implement`（TDD + 结束时 `/mattpocock-skills:code-review` 双轴审查）
- 用户发 /grill-me 时按其规则逐题单问、每题给推荐答案
