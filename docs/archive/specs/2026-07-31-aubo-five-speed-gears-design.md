# AUBO 五挡逐段调速设计

## 目标

在 AUBO 机器人作为 TCP 服务端的现有协议上，为每一段运动增加可选速度挡位。当前恒定速度定义为
`MEDIUM`，客户端可为单段运动以及抓取、放置流程中的各运动阶段分别选择挡位。旧客户端不传挡位时行为保持不变。

本功能必须同时覆盖机器人 Lua 脚本、Python 客户端、`RobotService` 上层流程、自动化测试和使用说明，并作为同一个 PR 交付。

## 非目标

- 不改变吸盘、灯光、位姿查询等非运动命令。
- 不通过挡位改变加速度。
- 不改变现有的动作完成确认语义；服务端仍须等待本段动作完成后才回复 `OK`。
- 不引入任意数值速度作为新的逐段参数，避免单位和安全范围不明确。

## 五挡定义

当前速度作为 `MEDIUM` 基准。挡位只缩放关节速度和末端速度，加速度保持现有配置。

| 挡位 | 倍率 | 末端速度 | 关节速度 |
| --- | ---: | ---: | ---: |
| `VERY_SLOW` | 0.25 | 0.025 m/s | 0.05 rad/s |
| `SLOW` | 0.50 | 0.05 m/s | 0.10 rad/s |
| `MEDIUM` | 1.00 | 0.10 m/s | 0.20 rad/s |
| `FAST` | 1.50 | 0.15 m/s | 0.30 rad/s |
| `VERY_FAST` | 2.00 | 0.20 m/s | 0.40 rad/s |

加速度继续使用当前值：关节加速度 `0.30 rad/s²`，末端加速度 `0.20 m/s²`。

## TCP 指令协议

挡位作为运动指令末尾的可选字段：

```text
MOVEJ,x,y,z,qw,qx,qy,qz,MEDIUM
MOVEL,x,y,z,qw,qx,qy,qz,SLOW
MOVE_REL,dx,dy,dz,FAST
ROTATE_REL,droll,dpitch,dyaw,SLOW
DESCEND,distance,VERY_SLOW
ASCEND,distance,FAST
HOME,MEDIUM
```

协议规则：

- 挡位名称不区分大小写，Lua 服务端统一转换为大写。
- 旧格式未携带挡位时使用 `MEDIUM`，保证向后兼容。
- 挡位字段仅允许上述五个枚举值。
- 非法挡位返回 `ERROR,BAD_SPEED_GEAR`，且不得启动机械臂运动。
- `GRIP`、`RELEASE`、`LIGHT_ON`、`LIGHT_OFF`、`GETPOSE` 等非运动命令格式不变。
- 现有 `SPEED,value` 暂时保留用于兼容；下一条运动命令会按照其显式挡位或默认 `MEDIUM` 重新设置速度。

## Lua 服务端执行流程

`0731LYX_SuperCode.aubo` 是本次修改的机器人脚本基线，保留用户已完成的文件改名，不恢复旧的
`0730LSC_HANDLE.aubo`。

每条运动命令按以下顺序执行：

1. 解析运动参数和末尾的可选挡位。
2. 未提供挡位时选择 `MEDIUM`。
3. 规范化并校验挡位；非法时立即回复 `ERROR,BAD_SPEED_GEAR`。
4. 用基准速度乘以挡位倍率，设置本段关节最大速度和末端最大速度。
5. 保持关节及末端加速度为当前固定配置。
6. 发起对应运动。
7. 使用现有到位确认逻辑等待本段动作完成。
8. 确认完成后回复 `OK`；执行失败时返回现有对应 `ERROR`。

挡位按命令生效，不保存为依赖历史的持久状态，从而避免上一段速度意外影响下一段运动。

## Python 客户端接口

为全部单段运动方法增加末尾可选参数 `speed_gear`，默认值为 `MEDIUM`：

```python
movej(pose, speed_gear="MEDIUM")
movel(pose, speed_gear="MEDIUM")
move_rel(dx, dy, dz, speed_gear="MEDIUM")
rotate_rel(droll, dpitch, dyaw, speed_gear="MEDIUM")
descend(distance, speed_gear="MEDIUM")
ascend(distance, speed_gear="MEDIUM")
go_home(speed_gear="MEDIUM")
```

客户端在发送前校验并规范化挡位，生成带挡位字段的 TCP 指令。默认参数使现有调用方无需修改。

## RobotService 接口

普通运动服务方法继续代理到 `RobotClient`，并增加相同的可选挡位参数。

抓取和放置均包含“移动到目标上方、下降、抬升”三段运动，因此分别提供三个可选参数：

```python
pick_at(
    target,
    hover_speed="MEDIUM",
    descend_speed="MEDIUM",
    ascend_speed="MEDIUM",
)

place_at(
    target,
    hover_speed="MEDIUM",
    descend_speed="MEDIUM",
    ascend_speed="MEDIUM",
)
```

三个参数依次传给现有安全抓放流程的 `movel`、`descend` 和 `ascend`。悬停高度及下降距离继续按
`hover_clearance`、`pick_press_offset` 和工作高度计算，不恢复旧的固定绝对高度。吸盘吸取或释放动作不接收速度挡位。所有参数均为可选，
所以现有任务编排和调用方保持兼容。

示例：

```python
await robot.pick_at(
    target,
    hover_speed="FAST",
    descend_speed="VERY_SLOW",
    ascend_speed="SLOW",
)
```

## 错误处理

- Python 调用方传入非法挡位时，在发送网络命令前抛出明确的 `ValueError`。
- 直接 TCP 客户端传入非法挡位时，Lua 服务端返回 `ERROR,BAD_SPEED_GEAR`。
- 缺少运动参数、数值格式错误、运动失败和到位超时继续沿用现有错误响应。
- 挡位解析失败不得设置速度或启动运动。

## 测试与验收

自动化测试至少覆盖：

1. 五个挡位与关节、末端速度的映射正确。
2. 加速度不随挡位变化。
3. 每一种运动命令都接受末尾挡位。
4. 旧格式不带挡位时使用 `MEDIUM`。
5. 挡位大小写兼容。
6. 非法挡位返回 `ERROR,BAD_SPEED_GEAR` 且不执行运动。
7. Python 客户端每个运动方法生成正确命令，非法挡位不发送。
8. `RobotService.pick_at()` 和 `place_at()` 将三个挡位传递到 `movel` 直线接近、下降和抬升阶段。
9. 未指定挡位的现有业务测试保持通过。
10. 服务端只在动作到位确认完成后回复 `OK`。

最终验收还需要在真实 AUBO 上依次验证五个挡位，重点观察 `VERY_FAST` 的安全性和下降阶段的控制效果；
真机联调结果不作为离线自动化测试通过的前置条件，但须在 PR 中明确标注待验证项。

## PR 交付范围

本功能使用新的 `codex/` 分支提交并创建 PR。PR 必须包含：

- `0731LYX_SuperCode.aubo` 的五挡逐段调速实现；
- Python 客户端全部运动方法的可选挡位参数；
- `RobotService` 普通运动及抓取、放置三段独立挡位；
- 协议、兼容性、错误处理及动作完成确认测试；
- 使用说明和本次开发日志。
