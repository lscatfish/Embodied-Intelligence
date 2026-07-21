# AUBO Dynamic Above Move Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让 AUBO PE 仿真机械臂根据 TCP Thread 收到的 Base XYZ，经过安全检查后低速移动到目标上方 0.10 m。

**Architecture:** 后台 `tcp_server.aubo`保持不变；主程序用`move_above.aubo`替换`read_xyz.aubo`。主程序读取全局变量，检查绝对边界、单步距离和逆解，合法时调用一次阻塞式`move_joint`，最后清除ready。

**Tech Stack:** AUBO PE 4.5、AUBO Lua风格脚本、`get_current_waypoint`、`get_target_pose`、`move_joint`。

## Global Constraints

- 第一轮仅在PE仿真机械臂运行。
- 输入为机器人Base坐标，位置单位m。
- 目标Z固定增加0.10m；禁止下降和吸盘IO。
- PE全局速度滑块保持10%至20%。
- 真机前必须用现场测量值替换仿真边界。

---

### Task 1: 动态目标上方运动脚本

**Files:**
- Create: `aubo_pe/move_above.aubo`

**Interfaces:**
- Consumes: `V_D_posX`、`V_D_posY`、`V_D_posZ`、`V_B_ready`。
- Produces: 安全拒绝日志或一次低速`move_joint`；处理后写`V_B_ready=false`。

- [x] **Step 1: 创建完整脚本**

```lua
X_MIN = -0.80
X_MAX = 0.80
Y_MIN = -0.80
Y_MAX = 0.80
Z_MIN = 0.05
Z_MAX = 0.55
ABOVE_OFFSET = 0.10
ABOVE_Z_MAX = 0.65
MAX_STEP_DISTANCE = 0.30

print("MOVE_WAITING_XYZ")
while (not (get_global_variable("V_B_ready"))) do
    sleep(0.01)
end

x = get_global_variable("V_D_posX")
y = get_global_variable("V_D_posY")
z = get_global_variable("V_D_posZ")
target_z = z + ABOVE_OFFSET

print("MOVE_INPUT_X = " .. tostring(x))
print("MOVE_INPUT_Y = " .. tostring(y))
print("MOVE_INPUT_Z = " .. tostring(z))

workspace_ok = (
    x >= X_MIN and x <= X_MAX and
    y >= Y_MIN and y <= Y_MAX and
    z >= Z_MIN and z <= Z_MAX and
    target_z <= ABOVE_Z_MAX
)

if (not workspace_ok) then
    print("MOVE_REJECTED_WORKSPACE")
else
    current = get_current_waypoint()
    dx = x - current.pos.x
    dy = y - current.pos.y
    dz = target_z - current.pos.z
    distance = math.sqrt(dx * dx + dy * dy + dz * dz)
    print("MOVE_STEP_DISTANCE = " .. tostring(distance))

    if (distance > MAX_STEP_DISTANCE) then
        print("MOVE_REJECTED_STEP_DISTANCE")
    else
        target_joint = get_target_pose({x, y, target_z}, false)
        if (target_joint == false) then
            print("MOVE_REJECTED_IK")
        else
            init_global_move_profile()
            set_joint_maxvelc({0.20, 0.20, 0.20, 0.20, 0.20, 0.20})
            set_joint_maxacc({0.30, 0.30, 0.30, 0.30, 0.30, 0.30})
            print("MOVE_ABOVE_START")
            move_joint(target_joint, true)
            print("MOVE_ABOVE_DONE")
        end
    end
end

set_global_variable("V_B_ready", false)
print("MOVE_INPUT_CONSUMED")
```

- [x] **Step 2: 静态检查脚本**

确认脚本不包含`move_line`、数字输出、吸盘IO、循环运动或SDK调用；唯一运动调用为`move_joint(target_joint, true)`。

### Task 2: PE工程接入

**Files:**
- Modify in PE: `TCP_Test`主程序结构。

**Interfaces:**
- Consumes: Task 1的`move_above`脚本文件。
- Produces: 主程序运行`move_above`，Thread继续运行`tcp_server`。

- [x] **Step 1: 在PE中新建并保存move_above脚本**

复制`aubo_pe/move_above.aubo`全部内容到PE脚本编辑器并保存为`move_above`。

- [x] **Step 2: 替换主程序脚本节点**

把主程序中的`read_xyz`节点改为`move_above`；Thread内部仍为`tcp_server`。

- [x] **Step 3: 检查最终结构**

```text
TCP_Test
├── move_above
└── TCP_Receiver_Thread
    └── Loop
        ├── Wait
        └── tcp_server
```

### Task 3: 仿真安全验证

**Files:**
- Modify: `tools/tcp_test_client.py`（仅修改`TEST_MESSAGE`进行人工用例测试）。

**Interfaces:**
- Consumes: PE TCP服务。
- Produces: 越界拒绝、过远拒绝和合法运动三类验证结果。

- [x] **Step 1: 验证明显越界坐标**

发送`2.0,0.0,0.2`。预期日志包含`MOVE_REJECTED_WORKSPACE`，机械臂不运动。

- [x] **Step 2: 验证单步距离限制**

发送绝对边界内但距离当前TCP超过0.30m的点。预期日志包含`MOVE_REJECTED_STEP_DISTANCE`，机械臂不运动。

- [ ] **Step 3: 验证附近合法坐标**

先读取当前TCP坐标；发送与当前X/Y接近、且使目标上方点距离不超过0.10m的数据。预期依次出现`MOVE_ABOVE_START`和`MOVE_ABOVE_DONE`。

- [ ] **Step 4: 检查处理结束状态**

确认`V_B_ready=false`且仿真机械臂末端姿态未改变。

- [ ] **Step 5: 提交可复用文件**

```powershell
git add aubo_pe/tcp_server.aubo aubo_pe/read_xyz.aubo aubo_pe/move_above.aubo tools/tcp_test_client.py
git commit -m "feat: add AUBO TCP-driven simulation scripts"
```
