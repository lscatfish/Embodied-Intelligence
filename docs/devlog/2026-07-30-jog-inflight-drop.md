# 2026-07-30 前端 jog 在途丢弃（#91）

## 背景

- #91：调试界面连点一个键，没收到 OK 就继续推下一个动作，导致机器人把队列里的命令执行完，出现"松手后机器人还在动"。
- 机器人 Lua 脚本 `src/embodied_agent/robot/lua/0730LSC_HANDLE.aubo` 为阻塞式
  （`move_line(joint, true)`，AUBO 手册 p36：isBlock=true 阻塞到运动完成），
  OK 在运动完成后才发。此脚本不做修改。
- #95（探活打断运动）已由 `src/embodied_agent/net/tcp_line_client.py:100` 的持锁
  快速路径修复（`if self._cmd_lock.locked(): return True`），本次不动。
- 本次只解决 #91 的"快速连点在 PC 端 `_cmd_lock` 上排队"问题。

## 修改文件

- `src/embodied_agent/gui/frontend/src/components/ArmDebugPanel.vue`（仅此一个文件）

## 变更功能点

1. `data()` 新增 `jogInFlight: false`：标记上一发 `/jog` 未返回 OK。
2. `jog(axis, dir)` 方法：进入时 `this.jogInFlight = true`，用
   `finally { this.jogInFlight = false }` 在 HTTP 返回（成功或报错）后复位。
3. `startJog(axis, dir)` 守卫由 `if (this.jogAxis) return` 改为
   `if (this.jogAxis || this.jogInFlight) return`：正在按住（jogAxis）或
   上一发未回 OK（jogInFlight）时，新按下直接丢弃，不进队列。

### 原理

之前 `jogAxis` 在 mouseup（stopJog）即被清空，所以快速连点时第二次 mousedown
能通过守卫、又开一个 loop、又发一个 `/jog`，多个 `/jog` 在后端 `_cmd_lock` 排队，
机器人挨个执行 -> "松手后还在动"。

加 `jogInFlight` 后，在途期间任何新按下被丢，不排队。按住 jog 的连续运动不受影响
（loop 自己 await 节流，不走 startJog）。

副作用（设计上可接受）：上一发 jog 在途时按住一个键会被丢，需松开重新按才会动——
即"在途期间按下不计数"。

## 测试结果

- 前端 `npm run build`（vite build）通过：107 modules transformed，1.03s，无报错。
- 未做真机运行测试（需现场机器人）。

## 遗留问题 / 下一步

- **真机验证**：部署前端后，验证连点不再造成"松手后机器人继续动"。
- 同时待真机验证 #95（探活不再打断运动）是否随阻塞 Lua + 探活持锁快速路径一并消失。
- **可选清理（未做）**：ArmDebugPanel 250ms 位姿轮询 `/arm/pose` 在运动期间也抢
  同一把 `_cmd_lock`，会卡顿；与本 bug 同源但非其原因，暂不处理。
- 本次未提交（用户未要求）。