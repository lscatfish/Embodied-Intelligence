# tests/embodied_agent/debug/ — 机械臂调试路由测试

仅 HTTP 接缝：TestClient + mock RobotService/WaypointManager（复用 gui/test_debug_routes.py 的
MagicMock(gui) 模式），只测外部 HTTP 行为。

## 文件词典

- `__init__.py` — 包标记
- `test_arm_routes.py` — `/api/debug/arm/*` 路由：位姿读写、控制（move_rel/goto_pose/command）、状态与限位、错误路径、激活闸三态；hub 用真实 MotionControlHub 注入（缺省已激活 debug 的常规态，激活闸用例自建 hub）

---

写/改测试前先读 [`tests/AGENTS.md`](../../AGENTS.md) 核心纪律（分层模型/公开接口断言/testkit 复用）。
