# tests/embodied_agent/deploy/ — 盒子部署域测试：.env 现场行为与一键部署器

覆盖 EAI_BOX 部署面：bridge_dist/speech_dist 部署包行为、环境文件读写、部署器编排。全部单测不连真实盒子（fake SSH / TestClient 进程内）。

## 文件词典

- `__init__.py` — 测试包标记。
- `test_bridge_dist_log_sink.py` — bridge_dist 内联 `_WsLogPushSink` 盒端测试（与 speech 侧 test_box_log_push 对称）：next_entry 空队列挂起（去忙轮询）、sender 任务持引用可停、stop 后资源释放且幂等；importlib 按文件路径加载，防与 speech_dist 共享裸模块名污染 sys.modules。
- `test_eai_box_env.py` — BRIDGE_ENV 现场行为锁：`EnvFileStore` 读/校验/保留式编辑/默认模板补建 + `/eai_box/env` GET/POST API 正反例 + `host_ips` 有线网卡优先、过滤回环/链路本地地址。
- `test_eai_deploy.py` — `EaiBoxDeployer` 一键部署单测（记录型 fake SSH）：systemd unit 模板与 peer 冲突互斥、systemctl 命令拼装、传输 CRLF 归一化 + 跳过 `__pycache__`、本地 dist 在位、端口探测、PC 代理入口/端口常量、sudo linger 密码经 stdin 通道且命令串不含密码（#1072/#1294）。
- `test_remote_deploy.py` — CLI 一键部署（`deploy/linux/remote_deploy.py`，importlib 按路径加载）单测（打桩子进程出口）：强制 PC 代理注入 setup、互斥停对端、linger 验证、代理生命周期、暂存传输 CRLF→LF + 条目过滤、模型同步 ssh/scp 后端 + 单层 MyProj 目录、PC 侧 /health 探测（#1294）。
- `test_speech_box_deploy.py` — `SpeechBoxDeployer`（speech_dist 盒子端推理包）单测（fake SSH）：unit 模板 peer 冲突互斥、装 A 停 B。

---
写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
