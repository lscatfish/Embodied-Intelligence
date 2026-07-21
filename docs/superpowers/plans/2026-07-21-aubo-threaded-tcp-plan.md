# AUBO PE Threaded TCP Handoff Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 AUBO PE 中让后台 Thread 接收 Windows 坐标，主程序读取并打印一组 XYZ 数据，全程不移动机械臂。

**Architecture:** `tcp_server.aubo` 在 PE Thread 中监听 `192.168.247.128:6666`，校验 Windows 客户端 `192.168.247.1` 发来的 `X,Y,Z`。它先写三个 double 全局变量，最后设置 ready；主脚本等待 ready，读取打印后清除 ready。

**Tech Stack:** AUBO PE 4.5、AUBO Lua 风格脚本、TCP、Python 3 标准库 socket、VMware NAT/VMnet8。

## Global Constraints

- 坐标属于机器人 Base 坐标系，单位为 m。
- PE 地址固定为 `192.168.247.128`，Windows VMnet8 地址固定为 `192.168.247.1`，端口为 `6666`。
- 全局变量名固定为 `V_D_posX`、`V_D_posY`、`V_D_posZ`、`V_B_ready`。
- 本阶段禁止调用任何机械臂运动函数。
- 通信线程必须先写 XYZ，最后写 `V_B_ready=true`。

---

### Task 1: 建立可循环接收的 PE 后台脚本

**Files:**
- Create: `aubo_pe/tcp_server.aubo`

**Interfaces:**
- Consumes: Windows TCP 字符串 `X,Y,Z`。
- Produces: 三个 double 全局变量、一个 bool ready 标志，以及 `XYZ_SAVED`/错误回复。

- [ ] **Step 1: 创建脚本源文件**

将以下完整脚本保存为 `aubo_pe/tcp_server.aubo`，并在 PE 脚本编辑器中创建同名脚本：

```lua
function string.split(text, delimiter)
    local result = {}
    if text == nil or text == "" then
        return result
    end
    for item in (text .. delimiter):gmatch("(.-)" .. delimiter) do
        table.insert(result, item)
    end
    return result
end

port = 6666
windows_ip = "192.168.247.1"

set_global_variable("V_B_ready", false)
print("THREAD_TCP_START")
tcp.server.listen(port)

while (tcp.server.is_connected(windows_ip) ~= true) do
    sleep(0.5)
end
print("THREAD_CLIENT_CONNECTED")

while (true) do
    recv = tcp.server.recv_str_data(windows_ip)
    if (recv ~= "") then
        data = string.split(recv, ",")
        if (#data == 3) then
            x = tonumber(data[1])
            y = tonumber(data[2])
            z = tonumber(data[3])
            if (x ~= nil and y ~= nil and z ~= nil) then
                while (get_global_variable("V_B_ready")) do
                    sleep(0.01)
                end
                set_global_variable("V_D_posX", x)
                set_global_variable("V_D_posY", y)
                set_global_variable("V_D_posZ", z)
                set_global_variable("V_B_ready", true)
                print("THREAD_XYZ_SAVED")
                tcp.server.send_str_data(windows_ip, "XYZ_SAVED")
            else
                print("THREAD_XYZ_INVALID")
                tcp.server.send_str_data(windows_ip, "XYZ_INVALID")
            end
        else
            print("THREAD_FORMAT_INVALID")
            tcp.server.send_str_data(windows_ip, "FORMAT_INVALID")
        end
    end
    sleep(0.01)
end
```

- [ ] **Step 2: 在 PE 工程中建立 Thread**

选中工程根节点，进入“条件 -> 高级条件”，添加 `Thread`；将名称设为 `TCP_Receiver_Thread`。在 Thread 下添加 Script，选择 `tcp_server` 并确认。

- [ ] **Step 3: 验证后台脚本启动**

运行工程。预期工程日志包含：

```text
THREAD_TCP_START
```

此时机械臂不得运动。

### Task 2: 建立主程序坐标消费者

**Files:**
- Create: `aubo_pe/read_xyz.aubo`

**Interfaces:**
- Consumes: `V_D_posX/Y/Z` 和 `V_B_ready`。
- Produces: `MAIN_X/Y/Z` 日志，并将 `V_B_ready` 清回 false。

- [ ] **Step 1: 创建主程序脚本**

```lua
print("MAIN_WAITING_XYZ")

while (not get_global_variable("V_B_ready")) do
    sleep(0.01)
end

main_x = get_global_variable("V_D_posX")
main_y = get_global_variable("V_D_posY")
main_z = get_global_variable("V_D_posZ")

print("MAIN_X = " .. tostring(main_x))
print("MAIN_Y = " .. tostring(main_y))
print("MAIN_Z = " .. tostring(main_z))

set_global_variable("V_B_ready", false)
print("MAIN_XYZ_CONSUMED")
```

- [ ] **Step 2: 将 read_xyz 放在主程序中**

在工程根节点下添加普通 Script 节点，选择 `read_xyz`。它必须与 Thread 同级，不能放在 Thread 内。

- [ ] **Step 3: 检查程序树**

预期结构：

```text
TCP_Test
├── TCP_Receiver_Thread
│   └── tcp_server
└── read_xyz
```

### Task 3: 端到端验证

**Files:**
- Existing: `tools/tcp_test_client.py`

**Interfaces:**
- Consumes: PE TCP 服务。
- Produces: 测试坐标 `0.350,-0.120,0.180`。

- [ ] **Step 1: 启动 PE 工程并观察等待日志**

预期：

```text
THREAD_TCP_START
MAIN_WAITING_XYZ
```

- [ ] **Step 2: 从 Windows 发送测试坐标**

Run:

```powershell
python tools/tcp_test_client.py
```

Expected:

```text
已发送：0.350,-0.120,0.180
PE 回复：XYZ_SAVED
```

- [ ] **Step 3: 验证 PE 主程序日志**

Expected:

```text
THREAD_XYZ_SAVED
MAIN_X = 0.35
MAIN_Y = -0.12
MAIN_Z = 0.18
MAIN_XYZ_CONSUMED
```

- [ ] **Step 4: 验证运行时状态并停止工程**

在“变量状态”中确认 `V_B_ready=false`。确认没有任何 Move 节点执行，然后手动停止工程。

- [ ] **Step 5: 提交实现文件**

```powershell
git add aubo_pe/tcp_server.aubo aubo_pe/read_xyz.aubo
git commit -m "feat: add AUBO threaded TCP handoff scripts"
```
