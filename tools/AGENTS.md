# tools/ AGENTS.md

独立辅助工具包集合：冒烟服务、mock、测量与诊断脚本，服务于离线联调与测试，不属于产品代码（产品代码在 `src/embodied_agent/`）。

> 分工：`tools/README.md` 面向人讲组织方式与用法；本文件面向 agent 讲导航与铁律。用法细节一律看各工具自身 README.md。

## 工具清单地图

| 包 | 一句话用途 |
| ---- | ----------- |
| `vm_smoke_server/` | VisionMaster TCP 冒烟模拟服务端（仅采图链路：CAPTURE + PING ERROR 回执 + HTTP 自定义图像池；颜色检测命令已随 #1333 退役） |
| `speech_mock/` | Speech WebSocket mock 服务端（:8765），模拟 EAI_BOX 语音事件 |
| `vm_tcp_test/` | VisionMaster TCP 协议全面测试（六色/边界/连续/恢复） |
| `speech_assets/` | 批量生成预合成 TTS 语音文件 |
| `optix_probe/` | OptiX 生产 wheel 正式测量 harness（`benchmark.py`：六色 + mean≤200ms/P95≤220ms 红线，直驱生产 RenderSnapshot fixture；import `simulator_optix`，native 实现在 `native/simulator_optix/`；输出 `results_pr_d/`，样图不入库） |
| `acceptance/` | #1351 bj1-1 人工异常注入与 Debug 证据采集（`final_debug_flow.py` 人工确认入口；九场景只注入一次、不进 pytest/CI；运行保护：缺确认参数/非交互环境直接拒绝；本机现场验收用） |
| `benchmarks/` | 一次性基准脚本（如 `tts_cpu_vs_gpu.py`），非独立包、无 README |

## 铁律（根 AGENTS.md 的重申与具体化）

- **`src/` 禁止静态 import `tools/`**：产品代码不得依赖辅助包。唯一例外：CLI 经 `importlib` 动态加载 `tools/<tool_name>/main.py` 插件（`debug` 冒烟服务启动机制），以及 tests/ 经 `importlib` 直载 `tools/*/main.py`（如 VmClient ↔ vm_smoke_server 集成测试）。
- **`tools/` 可以 import `src/`**：调试/测量/诊断工具可复用 `src/embodied_agent` 的既有公共能力（检测管线、单应、位姿等）。
- **`tools/` 不得创建或修改 `src/` 文件**；不得要求 `src/` 为工具新增或修改接口——工具确需 `src/` 尚不具备的通用能力时，该能力须作为 `src/` 自身的改进独立评审落地，禁止只服务单一工具的私有钩子。
- **冒烟服务保持独立**：不 import `src/` 任何模块（协议替身必须可独立运行）。
- 工具间不互相 import。
- 新增工具必须独立成包（包名即工具名）并附带 README.md（创建时间、功能清单、贡献人、用法），格式见 `tools/README.md`。

## 冒烟服务的角色

冒烟服务是**离线联调替身**：在没有真实机械臂/VisionMaster 的开发机上，模拟硬件协议行为，供 `src/` 客户端与 E2E 测试对接。

| 工具 | 模拟对象 | 端口 | 启动 |
| ---- | ---------- | ------ | ------ |
| `vm_smoke_server/` | VisionMaster | TCP :8000 + HTTP 控制页 :9090 | `debug vm` |
| `speech_mock/` | EAI_BOX 语音 | WebSocket :8765 | 见其 README |

改协议行为前先核对权威文档（VM 协议见 `docs/VisionMaster_TCP视觉接口协议.md`）。
