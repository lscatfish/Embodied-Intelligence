# HANDOFF —— 仿真渲染拟真化项目收口交接（给下一个 AI 会话）

> 写于 2026-08-23，主会话交接。**仿真渲染拟真化项目（wayfinder #737 → 实施母票 #752 四分期）已全部交付合入 sim，本线收工。**
> 本文件不入库（会话间续命用，看完可删）。building 分支插拔治理线见 `HANDOFF.md`（2026-08-22 会话，其中 owner 阻塞项多数仍有效）。

## 一句话现状

渲染线 PR-1~4 + 托盘 A4 跟进 + DO_00 联动全部合入 sim（最新 e8de67ed）；无在途分支、无未合 PR。**下一会话的活大概率回到 building 线的 owner 阻塞项，或接 #745/§7 开放项。**

## 本项目已交付清单（全部 MERGED，无需重做）

| PR | 内容 | 关联票（均 completed，合 main 时关闭） |
| --- | --- | --- |
| #762 | PR-2 光影模式（三档预设+软阴影） | #747 |
| #764 | PR-3 材质系统（档案+双通道切换+方块侧面白化+调参定稿） | #742、#752（母票，PR-4 后 completed） |
| #765 | 跟进：托盘材质改 A4 纸（owner 现场指正） | #742 |
| #766 | PR-4 收尾：裁决落档（抗锯齿/分辨率/bloom 均裁不做）+ #743 验收执行通过 | #752 |
| #767 | DO_00 协议命令联动渲染切档（协议为源、渲染为果、启动一次性对齐、反向不打通） | #763 |

关键语义裁决与方案全部落档在对应 issue 评论与设计文档 `docs/design/12-simulator-realistic-rendering.md`（§3.4 已打通口径、§4 材质体系、§5 线性直出、§7 遗留项状态），devlog 在 `docs/devlog/2026-08/`。

## 渲染线剩余项

- **#745 真机基准照片补拍**（人工、非阻塞）：光源开/关 × 台面材质矩阵，锁曝光留原图；到位后按 #743 口径复核调参（`_scratch/tune_materials.py` 脚手架在 sim worktree，不入库）；
- 设计文档 §7 两个待裁决开放项：畸变非零 shader 后处理（需要时才做）、机械臂/吸盘/围栏入渲染（待裁决）——要决策时 `/grilling` 或新开裁决票挂 #737 子票。

## building 线（2026-08-22 交接，owner 阻塞项仍待拍板）

详见 `HANDOFF.md`，摘要：#697 期 2/3 做不做、#594 修通 vs 退役、#339/#337 产品方向、现场真机验收（只能人做）。**别自作主张动这些。**

## 工作规矩（本会话验证过）

- 流水线 = delegated-implement：主会话定计划落 issue 评论 → worktree 隔离派 code-implementer-high → 单子代理双轴评审（落档 worktree `.scratch/reviews/`）→ 打回给写代码的子代理 → 主会话抽查 diff 复验 → push/开 PR → completed 标签（票不关闭，合 main 时关）；
- **光照/材质等观感参数 = 主会话（有视觉）亲调**（脚手架 `_scratch/tune_materials.py`，对照 `data/benchmark_photos/degamma/`），子代理只做管线；
- worktree 建 `.agents/worktree/<名>`（绝对路径）；新 worktree 复制 `web/static/vendor/`（three.js，gitignore）否则出图 404；合入后删 worktree+本地/远程分支；**Windows 句柄占用删不掉 = 先把自己 shell 的 cwd 迁出该目录再删（本会话踩过两次）**；
- uv 铁律：禁裸 `uv sync`，必须 `--extra speech --extra dev --extra vision --extra webgl`；`render_jpeg` 调用点必须 `asyncio.to_thread`；
- GitHub 的 mergeable 状态推送后异步刷新，等几秒再查；合并 PR 需用户明确授权。

## 环境速查

- 主 worktree：`.agents/worktree/sim`（sim 分支本家，已同步最新）；`optical-centering`、`docs-757-spec-centering` 是别的会话的，别动；
- 测试基线：sim@e8de67ed 全量 1966 passed / 16 skipped（既有登记守卫）+ node panel_js 72/72 + ruff 全绿；
- 本机：Windows + RTX 5060 Laptop + Edge（headless 走独显）。

## 建议技能

- 继续施工/收口：`delegated-implement`（全流程同上）；
- 评审：`code-review`（双轴）；新决策：`/grilling` 或 `/wayfinder`（地图 #737）；
- 方案落票：`to-spec` / `to-tickets`；下次交接：`handoff`。
