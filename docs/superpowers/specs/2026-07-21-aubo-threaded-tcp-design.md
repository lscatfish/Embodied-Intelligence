# AUBO PE 后台 TCP 通信设计

## 目标

在 AUBO PE 中建立最小双线程数据链路：后台线程持续接收 Windows 发送的机器人 Base 坐标，主程序读取并打印坐标。本阶段不驱动机械臂。

## 架构

- Windows 客户端连接 `192.168.247.128:6666`，发送一条 `X,Y,Z` 字符串。
- PE 的 `Thread` 节点运行 `tcp_server.aubo`，负责网络通信与格式校验。
- 通信线程通过四个 PE 全局变量与主程序交换数据：
  - `V_D_posX`：X 坐标，double，单位 m。
  - `V_D_posY`：Y 坐标，double，单位 m。
  - `V_D_posZ`：Z 坐标，double，单位 m。
  - `V_B_ready`：数据就绪标志，bool。
- 主程序运行 `read_xyz.aubo`，等待 `V_B_ready == true`，读取并打印 XYZ，最后将 `V_B_ready` 恢复为 `false`。

## 数据流

1. 通信线程启动 TCP 服务器并等待 Windows 客户端。
2. Windows 发送例如 `0.350,-0.120,0.180`。
3. 通信线程检查字段数量和数值格式。
4. 校验成功后，通信线程先写入 XYZ，最后写入 `V_B_ready=true`。
5. 主程序检测到就绪标志，读取并打印三个坐标。
6. 主程序写入 `V_B_ready=false`，表示该组数据已处理。

先写 XYZ、最后写 ready，防止主程序读到只更新了一部分的数据。

## 错误处理

- 字段不是三个：回复 `FORMAT_INVALID`，不设置 ready。
- 任一字段无法转换为数字：回复 `XYZ_INVALID`，不设置 ready。
- 数据有效：回复 `XYZ_SAVED`。
- 本阶段一次只允许一组待处理坐标；新数据必须等待上一组数据处理完成。

## 验收标准

- Windows 客户端收到 `XYZ_SAVED`。
- PE 主程序日志打印：
  - `MAIN_X = 0.35`
  - `MAIN_Y = -0.12`
  - `MAIN_Z = 0.18`
- 主程序处理后，运行时变量 `V_B_ready` 回到 `false`。
- 测试过程中机械臂不发生运动。

## 后续扩展

双线程链路验证完成后，在主程序中加入坐标范围检查、安全高度生成和动态运动。该扩展不属于本设计的实现范围。
