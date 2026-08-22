# 交接文档：插拔治理主线 + 联动测试（2026-08-22 会话）

> 面向下一个接手的 agent。本文只写"当前在哪、下一步是什么、规矩在哪"；方案与决策全部已落 issue，引用不复制。

## 当前状态

今日 17 个 PR 已合入 `building`（用户本地需 pull；origin/building 为最新）。全部完成的线：

- **里程碑「插拔式模块化架构」五期收官**：#672（序列引擎，PR #702/#703/#705）、#667（运动控制 hub，#706/#707/#708）、#673（归中精拍，#710）——均 completed 未关闭（合入 main 时关）。
- **架构债务**：#678（D1 下沉 #716）、#679（已关闭，D2=#717 相机能力模块 #722）、#637（抓放目标收口 #724/#725）。
- **测试治理批次**：#712（#683/#684/#686/#700）、#714（#704/#709/#711）、#731（#729/#718）。
- **目录模块化**：#720（#726/#730）——calibration 六域子包 + vision/vm 归位 + tests 镜像。
- **规范入档**：#719/#721（issue 生命周期 + 建票挂里程碑规则，见根 AGENTS.md「Issue 生命周期」节）。
- **#697 期 1 已合入**（#732 + minor 跟进 #736）：联动测试视觉通道切仿真渲染 + 相机模型真值 fixture。

## 待 owner 决定（阻塞项，别自作主张）

1. **#697 期 2/3 范围**：行为级全链路用例（任务一/二主链路 L2）做不做。主代理立场：值得做（#636 类业务 bug 只有行为级能抓）；owner 曾提出"最多协议连调 + 删多余测试"的最小口径。若停 → 按期 4 收敛（删 tools/vm_smoke_server/replay.py + tools/AGENTS.md 同步）后关 #697；若做 → 排期 2（设计文档 Q4 分期表在 #697 评论）。
2. **#594**：手动六自由度校正兜底——修通 vs 退役，等拍板。
3. **#339/#337**：产品方向（错层滑动语音报警、主动视觉搜索），等需求。
4. **现场真机验收**：期 1/2 复测、期 5 双拍精度与节拍、期 4 示教器口径（标定页空闲态无 web jog）——只能人做。

## 在进行/可关注

- #733（脆性登记：test_e2e_assembly 并发时序敏感）、#709 已完成的严格 zip 核定等小事见 #689/#680 两张常开票的状态表。
- 外部 AI 的线：#697/#637/#564 预研与施工由其他 agent 做过部分；worktree `optical-centering`（feat/670-optical-centering-auto）与 `sim` 不是本会话的，别动。
- 孤儿残留（待 owner 确认后删）：`.agents/worktree/feat-optical-centering-wide-sweep-670/`、`patch_recompute.py`、`spec-568.md`。

## 工作规矩（本会话验证过的流水线）

- 施工流水线：delegated-implement——主代理定计划落 issue 评论 → worktree 隔离派 code-implementer-high 施工（机械小修派 lit）→ 单子代理双轴评审（Standards+Spec，落档 worktree `.scratch/reviews/`）→ 打回修复 → 主代理抽查 diff 复验 → push/开 PR/合并 → completed 标签 + 常开票回写。
- worktree 建在 `.agents/worktree/<名>`（**用绝对路径**，相对路径曾因 shell cwd 漂移建出嵌套）；合入后删 worktree + 本地/远程分支；Windows 句柄占用导致删目录失败时 sleep 后 `rm -rf` 补刀即可。
- 纪律速查：根 AGENTS.md（uv 必须带 extras、少兼容、同功能一处实现、决策不落档=未决、建票挂里程碑）、tests/AGENTS.md 核心纪律、docs/design/11-pluggable-module-spec.md §7/§8 验收。
- 常开票：#680（插拔落地追踪）、#689（测试治理）——状态更新直接编辑 body 表格，评论只一行通知。

## 建议技能

- 继续施工/收口：`delegated-implement`（本流水线全流程）
- 新需求烤共识：`grilling`；方案落票：`to-spec` / `to-tickets`
- 评审：`code-review`（双轴）；
- 下次交接：`handoff`
