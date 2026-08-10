# AUBO 可调参数集中标注设计

## 目标

整理 `src/embodied_agent/robot/lua/0730LSC_HANDLE.aubo` 的现场可调参数，在脚本顶部建立带中文说明的集中配置区，使操作人员无需进入执行逻辑即可完成网络、到位确认、吸盘、光源和运动速度配置。

## 修改范围

### 普通现场参数

- `LISTEN_PORT`：AUBO TCP 服务端监听端口。
- `PC_IP`：允许连接机器人的 PC 有线网卡 IP。
- `SUCTION_IO_NAME`：吸盘工具数字输出端口。
- `SUCTION_GRIP_LEVEL`：吸取有效电平。
- `SUCTION_RELEASE_LEVEL`：释放有效电平。
- `SUCTION_GRIP_DELAY`：吸取后建立真空的等待时间。
- `SUCTION_RELEASE_DELAY`：释放后的稳定等待时间。
- `LIGHT_IO_NAME`：光源控制输出端口。

### 需要谨慎调整的参数

- `MOTION_ARRIVAL_TOLERANCE`：六轴到位容差，单位 rad。
- `MOTION_ARRIVAL_POLL_INTERVAL`：到位复核间隔，单位秒。
- `MOTION_ARRIVAL_TIMEOUT`：运动函数返回后的额外到位复核时间，单位秒。
- `JOINT_MAX_VELOCITY`：六轴最大速度，单位 rad/s。
- `JOINT_MAX_ACCELERATION`：六轴最大加速度，单位 rad/s²。
- `END_MAX_VELOCITY`：末端最大速度，单位 m/s。
- `END_MAX_ACCELERATION`：末端最大加速度，单位 m/s²。

## 代码组织

脚本顶部按以下顺序建立“用户可调参数区”：

1. 网络；
2. 运动到位确认；
3. 吸盘；
4. 光源；
5. 运动速度和加速度；
6. 内部固定常量与运行状态。

原先写在初始化代码中的速度和加速度字面量改为上述命名变量：

```lua
set_joint_maxvelc(JOINT_MAX_VELOCITY)
set_joint_maxacc(JOINT_MAX_ACCELERATION)
set_end_maxvelc(END_MAX_VELOCITY)
set_end_maxacc(END_MAX_ACCELERATION)
```

## 注释要求

- 每个参数使用简体中文说明用途、单位和调整风险。
- 明确 `HOME` 不是固定坐标参数，而是脚本启动时记录的机械臂位置。
- 明确 `GRIP` 的等待时间不等于真空压力传感器确认。
- 明确到位容差越小，误报超时的概率越高。
- 明确速度和加速度首次调试必须使用低速，并确保可以随时急停。

## 保持不变

- 所有参数当前数值保持不变。
- TCP 协议、命令格式和返回格式保持不变。
- 运动、逆解、到位复核、吸盘、光源、STOP 和重连逻辑保持不变。
- 不新增客户端改动。

## 验证

- 静态测试检查可调参数均集中在首个函数定义之前。
- 静态测试检查初始化函数使用命名速度变量，不再使用原字面量。
- 原有 0730 脚本测试、RobotClient 测试和 RobotService 测试继续通过。
- Ruff 和 Git 差异检查通过。
