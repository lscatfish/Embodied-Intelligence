# 不引入 PR #166 的分布式协议层，沿用 main 桥接链路

Status: accepted

PR #166 新增的 `distributed/` WS 协议层（盒子音频流 → PC 推理）与 `ai_box_dist` 客户端，
和 main 现有 `bridge_dist` + `pc_service` 链路（盒子音频 → PC 推理）功能完全同角色。
本工作（分支 `feat/box-speech-inference`）决定以 main 为基线，不合并该协议层，只借鉴 PR #166 的
部署 UI/ops/测试/文档写法，避免两条等价路径并存。

考虑过的选项：先合入 PR #166 再在其上开发（需再收口重复链路）；直接以其分支为基（基于旧 main，冲突成本高）。
PR #166 由本分支的新 PR 取代，新 PR 中注明取代关系并互相链接，合入后关闭 #166。
