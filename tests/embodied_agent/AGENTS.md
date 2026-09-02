# tests/embodied_agent/ — Agent 测试树根目录地图

按 Agent 功能模块分目录镜像 `src/embodied_agent/`（目录名不与 Python 标准库重名）。
各子目录均已自有文件级 AGENTS.md 词典；data/pack4_task2/ 另有数据集档案。

## 子目录

- `agent/` — 编排流程与接线锁、装配任务（建档/视觉搜索/板跟随/步序/测量归中）、运动枢纽/配置/业务流、机械臂 client/service、配置事务与持久化、航点/workspace；step_testkit.py + testkit_data.py 为 agent 测试共享替身与数据单一事实源
- `ai/` — AIClient：mock 解析/探活/SDK 重试离线测试 + LM Studio 在线冒烟
- `calibration/` — 标定域测试：补偿（数学/经验/会话/归中/报告/存档）、放置校正（数学/迁移/会话）、垂直度、homography sweep/plane 会话、tool 会话（杯尖偏心双触）、序列引擎、杯偏心；三个会话 testkit
- `camera/` — 全局相机模型合成几何 L0 与 CameraModelStore 持久化
- `cli/` — serve 命令浏览器拉起冒烟
- `data/` — 测试数据集：issue141 照片、kws_samples 唤醒样本、pack4_task2 检测回归照片
- `debug/` — 机械臂调试路由 HTTP 接缝
- `deploy/` — EAI_BOX 环境检测、bridge_dist/speech_dist 部署包完整性与部署器
- `e2e/` — 端到端 L2 联动：冒烟主链路 + 任务一/任务二 orchestrator 全栈真实服务对象联动（真实 TCP 客户端 ↔ 仿真双服务端）；全栈装配共享 linked_rig_testkit.py
- `gui/` — Web 路由与前后端契约：日志查看器/心跳/可见性、预检、服务状态、放置校正/垂直度/航点区域接口、运动配置路由；conftest.py 供 app/TestClient fixture，payloads.py 为请求体单一事实源
- `infra/` — 基础设施：分级日志、lm_studio 锁、env 编辑、运行时关停、wait_until
- `net/` — TCP 行协议客户端、HTTP 客户端工厂（共享 SSLContext）、语音服务端点值对象
- `speech/` — 语音全链路：ASR/TTS/VAD/唤醒/会话/协议/eai_bridge/服务管理；speech_testkit.py 为语音客户端替身单一事实源
- `vision/` — 视觉链路：OpenCV 检测/颜色档案、Homography 标定、后端协议、GUI 标定 API 集成与数据集回归；camera_model_testkit.py + color_testkit.py 为跨目录共享 testkit

---

写/改测试前先读 [`tests/AGENTS.md`](../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
