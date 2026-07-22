# 开发日志 2026-07-23 Agent 系统核心模块实现

## 修改文件

### 新增
- `src/embodied_agent/config.py` — 统一配置层（AppConfig, pydantic-settings）
- `src/embodied_agent/vision/__init__.py` — 视觉模块包
- `src/embodied_agent/vision/models.py` — VisionObject/BlockObject/TrayObject/DetectResult 数据类
- `src/embodied_agent/vision/vm_client.py` — VmClient TCP 客户端 + VmResponseParser 解析层
- `src/embodied_agent/robot/__init__.py` — 机械臂模块包
- `src/embodied_agent/robot/pose.py` — RobotPose 数据类 + rpy_to_quaternion
- `src/embodied_agent/robot/client.py` — RobotClient TCP 服务端（命令-响应模式）
- `src/embodied_agent/transform/__init__.py` — 坐标解算模块包
- `src/embodied_agent/transform/coordinate.py` — CoordinateTransform + average_detections
- `src/embodied_agent/calibration/__init__.py` — 标定模块包（预留）
- `src/embodied_agent/calibration/nine_point.py` — NinePointCalibration（预留）
- `src/embodied_agent/ai/__init__.py` — AI 模块包
- `src/embodied_agent/ai/models.py` — IntentResult/SceneResult/AssemblyResult/AssemblyTask
- `src/embodied_agent/ai/prompts.py` — 4 套 Prompt 模板
- `src/embodied_agent/ai/client.py` — AIClient OpenAI 协议封装
- `src/embodied_agent/agent/__init__.py` — Agent 模块包
- `src/embodied_agent/agent/state.py` — AgentState 枚举
- `src/embodied_agent/agent/intent.py` — judge_intent + fuzzy_match
- `src/embodied_agent/agent/orchestrator.py` — AgentOrchestrator 状态机
- `src/embodied_agent/gui/__init__.py` — GUI 模块包
- `src/embodied_agent/gui/logger.py` — AgentLogger JSONL 日志
- `src/embodied_agent/gui/waypoint.py` — WaypointManager 点位管理
- `src/embodied_agent/gui/server.py` — GuiServer (Socket.IO)
- `src/embodied_agent/gui/routes.py` — REST API 路由
- `src/embodied_agent/gui/frontend/` — Vue 3 + Vite 前端项目（9 个组件）

### 修改
- `AGENTS.md` — 新增 uv 强制规则、安全规则、开发日志要求、待完成项更新

## 功能点

1. **config.py**: 所有 IP/端口/偏移量集中管理，支持 GUI 实时修改 + .env 持久化
2. **vision**: VmClient 纯 TCP 层 + VmResponseParser 解析层隔离，支持多物体返回、同色消歧接口
3. **robot**: RobotClient 命令-响应模式（MOVEJ/MOVEL/DESCEND/ASCEND/GRIP/RELEASE/GETPOSE/HOME/STOP 等 14 条原子命令）
4. **transform**: 向量叠加坐标解算（拍照位姿 + VM偏移 + 相机→吸盘偏移 + 补偿），吸取时 Rz 匹配方块角度
5. **ai**: OpenAI 协议连 LM Studio，4 套专属 prompt（意图分类/场景描述/装配图片解析/装配文本解析），max_tokens=5000 适配思考模式
6. **agent**: 严格状态机（IDLE→WAITING→TASK1/TASK2/STOP→DONE/ALL_DONE），事件驱动，异常恢复回 IDLE
7. **gui 后端**: FastAPI + Socket.IO，REST API 覆盖配置/点位/文字指令/预检/图片，AgentLogger JSONL 按启动时间命名
8. **gui 前端**: Vue 3 + Vite，9 个组件（StatusBar/TaskProgress/LogPanel/TextCommand/ImagePreview/WaypointPanel/ConfigPanel/PrecheckPanel），构建通过

## 测试结果

- 现有 speech 测试：21 passed, 2 skipped（模型文件缺失自动跳过）
- 新模块手动验证：config/vision/robot/transform/ai/agent/gui 全部导入和逻辑验证通过
- 前端构建：58 modules, 527ms, dist/ 输出正常

## 第二轮补充（同日）

### 新增
- `src/embodied_agent/speech/client.py` — SpeechClient（Agent 端语音封装，WebSocket 事件监听 + HTTP TTS）
- `tests/test_core_modules.py` — 27 个集成测试（config/vision/robot/transform/ai/agent）

### 修改
- `src/embodied_agent/gui/routes.py` — 补充 EAI_BOX SSH 部署端点（test/deploy/start/status）

### 测试结果
- 集成测试：27 passed in 0.62s
- 现有 speech 测试：21 passed, 2 skipped（无回归）

## 遗留问题

- [ ] Lua 脚本重写（命令-响应模式）— 需上机调试
- [ ] 九点标定脚本 — 用户后续实现
- [ ] 虚拟 IP mock 服务集成到 pytest 自动化测试
- [ ] Playwright 前端 E2E 验证（需启动后端服务）
- [ ] 预合成语音 WAV 文件生成（not_clear/start_task1/start_task2/task_done/all_done/stopped/card_failed）
- [ ] EAI_BOX SSH 部署接口实现（gui/routes.py 中 eai_box 相关端点待补充）
- [ ] SpeechClient（agent 端语音封装）待实现，当前 orchestrator 中 speech 为 duck typing

## 下一步

1. 实现 SpeechClient（连接 /v1/events + /v1/tts）
2. 补充 EAI_BOX SSH 部署端点
3. 生成预合成语音文件
4. 编写 pytest 集成测试（mock VM/Robot/AI）
5. Playwright 前端验证
