# tests/embodied_agent/ai/ — AIClient 客户端测试

四个离线用例文件（mock / 本地 HTTP）+ 一个在线冒烟，覆盖解析结构、探活、SDK 重试策略、双端点对冲。

## 文件词典

- `__init__.py` — 包标记
- `test_ai_live.py` — 真实大模型冒烟（LM Studio 离线自动跳过）：意图识别 / 场景识别（图）/ 装配解析（图）真实调用链路；任务卡照片取 `data/pack4_task2/photos`，图片缺失仅跳过图片用例不连坐纯文本意图用例
- `test_ai_mock.py` — mock AsyncOpenAI 的解析结构测试：意图解析、装配指令解析、场景识别的返回值结构与校验，无需真实模型
- `test_ai_probe.py` — `AIClient.probe` 探活两态：连通 / 不可达；probe 经 asyncio.to_thread 走同步 httpx.Client，mock 同步 with 接口
- `test_ai_retry.py` — SDK 重试策略回归（issue #206）：构造与 apply_config 重建路径均显式 `max_retries=0`；本地 ThreadingHTTPServer 验证失败一次即抛、不做 SDK 级重试
- `test_ai_hedge.py` — `HedgedAIClient` 对冲语义：常态单跑（备端点零调用）/ 主慢备胜（model_name 跟随胜者）/ 主快败即切（不等 hedge 时限）/ 双败抛主异常 / 备败主反超 / probe 任一活 / apply_config 保备端点身份、同步标量；替身复用 `inference_client` 注入缝

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
