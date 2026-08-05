# tools/ AGENTS.md

独立辅助工具包集合：冒烟服务、mock、诊断脚本，服务于离线联调与测试，不属于产品代码（产品代码在 `src/embodied_agent/`）。

> 分工：`tools/README.md` 面向人讲组织方式与用法；本文件面向 agent 讲导航与铁律。用法细节一律看各工具自身 README.md。

## 工具清单地图

| 包 | 一句话用途 |
|----|-----------|
| `aubo_smoke_server/` | AUBO 机械臂状态化 TCP 冒烟服务端（asyncio + aiohttp Web 控制台） |
| `vm_smoke_server/` | VisionMaster TCP 冒烟模拟服务端（V2.0 协议，含 CAPTURE 拍照） |
| `speech_mock/` | Speech WebSocket mock 服务端（:8765），模拟 EAI_BOX 语音事件 |
| `vm_tcp_test/` | VisionMaster TCP 协议全面测试（六色/边界/连续/恢复） |
| `speech_assets/` | 批量生成预合成 TTS 语音文件 |
| `eai_diag/` | EAI_BOX 卡死瞬间取证（SSH 采集进程/日志/网络/内存证据） |
| `benchmarks/` | 一次性基准脚本（如 tts_cpu_vs_gpu.py），非独立包 |
| `place_verify/` | 放置后复检测量（issue #258/#260/#261：复用 src 检测/单应/task2 运动/放置校正公共能力；含位置先验消歧、规范角 A/B 离线验证） |
| `vision_error/` | 视觉误差自一致性测量 + 离线重算 A/B（issue #255/#257，复用 src 检测/单应/运动边界公共能力） |

## 铁律（根 AGENTS.md 的重申与具体化）

- **`src/` 禁止静态 import `tools/`**：产品代码不得依赖辅助包。唯一例外：CLI 经 `importlib` 动态加载 `tools/*/main.py` 插件（冒烟服务启动机制），以及 tests/ 经 `sys.path.insert` import 工具包。
- **`tools/` 可以 import `src/`**：调试/测量/诊断工具可复用 `src/embodied_agent` 的既有公共能力（检测管线、单应、位姿等）。
- **"不得侵入 `src/`"含义保留但重定义**：`tools/` 不得在 `src/` 中创建或修改文件；不得要求 `src/` 为工具新增或修改接口——工具确需 `src/` 尚不具备的通用能力时，该能力须作为 `src/` 自身的改进独立评审落地，禁止只服务单一工具的私有钩子。
- **冒烟服务保持独立**：不 import `src/` 任何模块（协议替身必须可独立运行），此约束不变。
- 工具间不互相 import。
- 新增工具必须独立成包（包名即工具名）并附带 README.md（创建时间、功能清单、贡献人、用法），格式见 `tools/README.md`。

## 冒烟服务的角色

冒烟服务是**离线联调替身**：在没有真实机械臂/VisionMaster 的开发机上，模拟硬件协议行为，供 `src/` 客户端与 E2E 测试对接。

| 工具 | 模拟对象 | 端口 | 启动 |
|------|----------|------|------|
| `vm_smoke_server/` | VisionMaster | TCP :8000 + HTTP 控制页 :9090 | `debug vm` |
| `aubo_smoke_server/` | AUBO 机械臂 | TCP :8888 + HTTP 控制台 :9091 | `debug robot` |
| `speech_mock/` | EAI_BOX 语音 | WebSocket :8765 | 见其 README |

端口与协议必须对齐根 AGENTS.md 的链路表；改协议行为前先核对权威文档（VM 协议见 `docs/VisionMaster_TCP视觉接口协议.md`）。
