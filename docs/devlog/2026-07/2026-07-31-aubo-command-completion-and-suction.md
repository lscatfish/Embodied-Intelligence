# 2026-07-31 AUBO 完成确认与吸盘修复

## 修改文件

- `src/embodied_agent/robot/lua/0730LSC_HANDLE.aubo`
- `tests/agent/test_0730_lsc_handle_script.py`

## 功能变化

- 所有运动命令保留 AUBO 原生阻塞调用，并在调用返回后检查实际关节位置。
- 六个关节均进入 0.01 rad 容差范围后才向客户端回复 `OK`。
- 未能在 25 秒到位复核时间内进入容差时，回复 `ERROR,MOTION_TIMEOUT`。
- 吸盘工具输出从 `T_DI/O_00` 切换为已验证脚本使用的 `T_DI/O_01`。
- `GRIP` 和 `RELEASE` 分别输出配置电平，并等待 0.5 秒后回复 `OK`。
- `STOP` 调用失败时改为回复 `ERROR,STOP_FAILED`，不再错误回复 `OK`。

## 测试结果

- 修改前新增静态测试：3 个测试全部按预期失败。
- 修改后独立静态测试：3 passed。
- 联合回归测试：
  - `tests/agent/test_0730_lsc_handle_script.py`
  - `tests/agent/test_robot_client.py`
  - `tests/agent/test_robot_service.py`
  - 结果：22 passed。
- Ruff：`All checks passed!`。
- 完整 `tests/` 验证未进入测试执行：临时环境补齐 `speech/vision` 可选依赖时，清华 PyPI 镜像下载
  `protobuf==7.35.1` 连续三次 TLS 握手中断。该外部依赖下载问题与 Lua 修改无关。

## 遗留问题与下一步

- 当前测试只能验证脚本结构和上位机逻辑，不能代替 AUBO 真机运行。
- 需要在低速、空载、可随时急停的条件下确认机械臂停稳后客户端才收到 `OK`。
- 需要在示教器 I/O 页面确认 `T_DI/O_01` 电平变化，并使用轻质测试块验证实际抓取。
- 没有真空压力输入，因此 `GRIP` 的 `OK` 表示输出设置及 0.5 秒稳定等待完成，不代表传感器确认工件已吸牢。

## 可调参数标注

- 网络、到位确认、吸盘、光源、速度和加速度参数已集中到脚本顶部。
- 增加简体中文用途、单位和安全说明。
- 速度初始化改为引用命名变量，当前数值与执行行为保持不变。
- 参数标注完成后的相关联合回归结果：41 passed；Ruff 和 Git 差异检查通过。
