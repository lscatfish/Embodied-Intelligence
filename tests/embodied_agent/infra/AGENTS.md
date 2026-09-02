# tests/embodied_agent/infra/ — 基础设施单测：日志/锁/env 编辑/关停/等待助手

跨模块基础设施行为锁（L0/L1），不依赖网络与真实资源。

## 文件词典

- `__init__.py` — 测试包标记。
- `test_env_edit.py` — `env_edit.update_env` 统一语义：保留注释/未知键、大小写不敏感替换且保留原行写法、追加带空行分隔与尾换行、重复键全替换、export 行视为未知键、原子写。
- `test_lm_studio_lock.py` — 跨进程会话锁（锁本体在根 tests/conftest.py，此处按路径加载验证机制）：LM Studio 跨 xdist worker 互斥（互斥、持锁进程崩溃 stale 自愈、离线 skip 不触锁零成本）+ render_gpu 机器级锁双粒度守卫（纯 GPU 模块整模块持锁 / 混合模块函数级标记条目按测试持锁，#1180）。
- `test_logging.py` — 分级日志：`logged` 装饰器（记录/异常/级别透传）+ AgentLogger level 归一化与格式化。
- `test_runtime_shutdown.py` — Web 运行时退出顺序回归：退出信号后先关资源，再让 uvicorn 等待活动请求结束。
- `test_wait_until.py` — `wait_until`/`wait_until_sync` 共享助手：条件达成即返回、永不满足抛超时、interval 控制轮询间隔。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
