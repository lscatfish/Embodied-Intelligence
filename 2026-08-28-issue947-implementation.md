# #947 实施交接

## 下一会话目标

先完成 [#960](https://github.com/lscatfish/Embodied-Intelligence/issues/960)（任务卡像素契约、不可变快照与 WebGL 去旁路）。不要提前实现被其阻塞的 #955/#961。

## 当前状态

- 规划分支：`codex/issue-947-plan`，worktree：`D:/code/Embodied-Intelligence/.agents/worktree/issue-947-plan`。
- 规划提交：`a0b1c49d docs(sim): 落档 #947 函数级施工决策`。
- 文档 PR：[PR #963](https://github.com/lscatfish/Embodied-Intelligence/pull/963)，base=`sim`，当前已推送、非 draft、可合并；开始 #960 前优先让该 PR 合入 `sim`，再从更新后的 `sim` 建独立实现 worktree。
- 本会话没有修改生产代码，也没有运行 pytest。
- [#947](https://github.com/lscatfish/Embodied-Intelligence/issues/947) 是薄追踪票；原生依赖为 [#960](https://github.com/lscatfish/Embodied-Intelligence/issues/960) → [#955](https://github.com/lscatfish/Embodied-Intelligence/issues/955) → [#961](https://github.com/lscatfish/Embodied-Intelligence/issues/961)。三票均为 `ready-for-agent`。
- [#956](https://github.com/lscatfish/Embodied-Intelligence/issues/956) 与 [#959](https://github.com/lscatfish/Embodied-Intelligence/issues/959) 是非阻塞画质后续，标记 `needs-info`，须另做 grilling。

## 权威入口

- #960 正文：PR-A 的函数级数据结构、锁边界、WebGL 原子纹理更新、失败语义和测试命令；实施时以此为唯一施工 spec，不在本交接重复。
- [ADR 0025](../adr/0025-simulator-capture-render-backends.md)：渲染后端、快照任务卡内容、性能闸和 profile 热切的已拍板决策。
- [领域术语](../../CONTEXT.md)：`全分辨率档`、`任务卡渲染内容`、`渲染快照`。
- [simulator 模块地图](../../src/simulator/AGENTS.md) 与 [测试纪律](../../tests/AGENTS.md)：进入对应目录改代码前必须重读。
- [开发日志](../devlog/2026-08/2026-08-28-issue947-grilling与函数级拆票.md)：本轮落档摘要。

## 接手注意事项

- 用户明确要求代码由后续代理施工；本会话只负责 grilling、Issue 与文档。
- #960 必须先红后绿，测试只断公开接口；fake 只伪造浏览器 I/O，不复制图片/投影数学。
- 任务卡规范化不得占用 `RenderState`→`SimWorld` 锁区间；坏图上传必须在写 world 前失败并保留旧图。
- WebGL 的“应用纹理更新 + 校验 fingerprint + 当前帧出图”必须是同一个 `HeadlessBrowser` 队列任务，防止并发帧交叉污染。
- `/api/cards/{slot}/image` 保留原始字节无损回显/布局存档语义，但 CAPTURE 不再依赖该 HTTP 旁路。
- #960 合入 `sim` 后给票加 `completed`，不要关闭；再解除 #955 的施工阻塞。
- 任何 MSVC/CUDA/native 操作必须带 `vsdev`；#960 本身不应扩入 native 代码。

## 建议技能

- `delegated-implement`：按仓库要求把 #960 交给实现代理，并走双轴评审与 PR 收口。
- `tdd`：先用快照不变性、坏图 422、WebGL 纹理方向与去 HTTP 旁路测试建立红灯。
- `codebase-design`：若 `CardTextureService`、`RenderState.snapshot()` 两阶段组装或浏览器队列边界出现接口争议，用 deep-module 词汇检查职责是否泄漏。
- `code-review`：实现完成后按仓库规范与 #960 spec 两轴评审。

## 完成判据

#960 正文中的普通 CI、WebGL GPU 与 Node 测试全部完成，模块文档和开发日志同步，PR 合入 `sim` 并回写证据。此后才进入 #955。
