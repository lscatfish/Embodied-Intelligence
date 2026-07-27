# AUBO 逐轮抓取放置程序

本目录只保留最终机械臂程序及其中文注释版；调试用冒烟服务端位于
`tools/aubo_smoke_server/`（`uv run embodied-agent debug robot`）。

## 文件说明

| 文件 | 用途 |
| --- | --- |
| `iterative_pick_place_client.aubo` | AUBO PE 实际运行的 ASCII 主程序 |
| `iterative_pick_place_client_commented.aubo` | 与主程序执行代码一致的中文分模块注释版 |
| `tools/aubo_smoke_server/` | 状态化 TCP 冒烟服务端（`uv run embodied-agent debug robot`） |

注释版采用 UTF-8 无 BOM。如果 AUBO PE 导入中文文件时乱码或解析失败，请使用
ASCII 主程序；两份 AUBO 文件去掉注释和空行后的执行代码一致。

## 系统结构

```text
AUBO 机械臂 <-> 总控电脑 <-> VisionMaster
```

机械臂不直接连接 VisionMaster。机械臂作为 TCP 客户端连接总控电脑；
总控电脑负责触发 VisionMaster、完成坐标转换，并一次性返回同一轮的抓取点和放置点。

本程序只负责机械臂运动，不控制吸盘、电平或其他 I/O。

## TCP 协议

报文均以 LF（`\n`）结尾：

```text
AUBO -> PC: CAPTURE,n
PC -> AUBO: TASK,n,pick_x,pick_y,pick_rz,place_x,place_y,place_rz
AUBO -> PC: DONE,n
AUBO -> PC: ERROR,n,reason
AUBO -> PC: ALL_DONE
```

- `n` 为任务编号，默认从 1 到 6。
- X/Y 为机器人 Base 坐标系中的坐标，单位为米。
- Rz 单位为弧度。
- 抓取点和放置点位于同一固定高度平面，Z 高度取启动时拍照位记录的工作平面高度。
- 收到 `ERROR,n,reason` 后，总控应等待机械臂重新请求同一编号的 `CAPTURE,n`。

## AUBO PE 配置

打开 `iterative_pick_place_client.aubo` 顶部，重点确认：

```lua
SERVER_IP = "192.168.247.1"
SERVER_PORT = 8888
TASK_COUNT = 6
RUN_MODE = "FULL"
DESCEND_DISTANCE = 0.05
```

- `SERVER_IP`：总控电脑在机械臂所在网段的 IPv4 地址。
- `SERVER_PORT`：总控程序监听端口，双方必须一致。
- `TASK_COUNT`：任务数量，比赛使用 6。
- `DESCEND_DISTANCE`：从工作平面上方下降的距离，真机前必须按示教结果确认。
- `RUN_MODE`：调试阶段选择下列三种模式之一。

| 模式 | 行为 |
| --- | --- |
| `COMMUNICATION_ONLY` | 只收发并解析任务，不求逆解、不运动 |
| `ABOVE_ONLY` | 只移动到抓取点上方、放置点上方并返回拍照位 |
| `FULL` | 执行下降、抓取流程、抬升、移动、放置流程并返回拍照位 |

程序启动时的当前位置会被记录为拍照位，因此启动前必须先用示教器把机械臂移动到
已经确认安全的拍照姿态。

## 调试用冒烟服务端

`tools/aubo_smoke_server/`（`uv run embodied-agent debug robot`）是状态化 TCP 冒烟服务端，
完整实现命令-响应协议（MOVEJ→OK / GETPOSE→POSE,...），支持 Web 控制页实时调位姿。

在仓库根目录运行：

```bash
uv run embodied-agent debug robot
```

默认监听 `0.0.0.0:8888`（TCP）+ `0.0.0.0:9091`（HTTP 控制页）。

## 推荐调试顺序

1. Windows 启动模拟总控，确认 8888 端口正在监听。
2. AUBO 设置 `TASK_COUNT = 1`、`RUN_MODE = "COMMUNICATION_ONLY"`，验证协议。
3. 切换为 `ABOVE_ONLY`，低速确认抓取点上方、放置点上方及返回拍照位路径。
4. 切换为 `FULL`，继续保持单轮、低速和空载，确认完整运动路径。
5. 恢复 `TASK_COUNT = 6`，完成六轮仿真。
6. 正式运行前停止模拟总控，由真实总控程序接管 8888 端口。

真机运行前仍需根据现场示教结果确认工具 TCP、负载、拍照位、工作平面、下降距离、
速度和姿态。首次真机测试应保持低速、单轮，并随时准备停止机械臂。
