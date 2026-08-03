# 2026-07-31 AUBO 五挡逐段调速

## 修改文件

- `src/embodied_agent/robot/speed.py`
- `src/embodied_agent/robot/client.py`
- `src/embodied_agent/robot/service.py`
- `src/embodied_agent/robot/lua/0731LYX_SuperCode.aubo`
- `tools/aubo_smoke_server/server.py`
- `tools/aubo_smoke_server/state.py`
- `tests/agent/test_robot_client.py`
- `tests/agent/test_robot_service.py`
- `tests/agent/test_agent_flow.py`
- `tests/agent/test_aubo_smoke_server_v2.py`
- `tests/agent/test_0731_lyx_supercode_script.py`
- `docs/design/04-robot.md`

同时将原来的 `0730LSC_HANDLE.aubo` 和对应测试正式改名为 0731 文件名，保留用户已有改名。

## 功能变更

- 新增 `VERY_SLOW`、`SLOW`、`MEDIUM`、`FAST`、`VERY_FAST` 五挡速度；当前固定速度为 `MEDIUM`。
- 每条运动命令可在末尾携带挡位；旧 TCP 格式不带挡位时默认 `MEDIUM`。
- 挡位只缩放关节速度和末端速度，不改变关节及末端加速度。
- Python `RobotClient` 的七个运动方法增加可选挡位，并在发送前拒绝非法值。
- `RobotService` 普通运动方法支持挡位；`pick_at()`、`place_at()` 的 `movel` 直线悬停、下降、抬升三段可独立选挡。
- 抓取和放置在任何运动开始前统一校验三个阶段的挡位，避免后续阶段的非法参数导致流程只执行一部分。
- Lua 在每段运动开始前应用挡位，非法挡位返回 `ERROR,BAD_SPEED_GEAR`，并继续保持动作到位后才回复 `OK`。
- 离线 AUBO 冒烟服务同步新旧协议，用于真实 TCP 自动化回归。

## 测试结果

- 聚焦回归：
  `uv run --no-sync pytest -o addopts='' tests/agent/test_robot_client.py tests/agent/test_robot_service.py tests/agent/test_aubo_smoke_server_v2.py tests/agent/test_0731_lyx_supercode_script.py -q`
  — `78 passed`。
- 静态检查：
  `uv run --no-sync ruff check src/embodied_agent/robot tools/aubo_smoke_server tests/agent/test_robot_client.py tests/agent/test_robot_service.py tests/agent/test_agent_flow.py tests/agent/test_aubo_smoke_server_v2.py tests/agent/test_0731_lyx_supercode_script.py`
  — `All checks passed!`。
- 完整 `tests/agent` 在测试收集阶段被既有环境问题阻塞：临时环境缺少 `cv2` 和 `websockets`。
  阻塞发生在本功能测试运行前，不是五挡代码失败。
- 最新项目 pytest 默认参数包含并行执行 `-n`，临时环境缺少 `pytest-xdist`；验证时通过
  `-o addopts=''` 禁用默认并行参数后运行，不改变测试内容。
- 临时 `--no-sync` 环境为 Python 3.12，而当前项目声明 Python 3.13；测试输出包含版本不匹配和 pytest
  timeout 插件配置警告，聚焦测试仍正常完成。

## 待真机验证

- 真实 AUBO 上必须从 `VERY_SLOW`、空载开始逐挡验证。
- 重点观察 `VERY_FAST` 的启停安全性，以及抓取下降阶段的控制效果。
- 确认客户端在不同阶段切换挡位时，每一段均在动作完成后才收到 `OK`。
