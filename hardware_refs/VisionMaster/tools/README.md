# VisionMaster TCP 联调工具

这是一个面向 Windows 总控端的轻量桌面工具，用于连接 VisionMaster TCP 服务端、发送识别命令并查看原始响应、解析结果和状态日志。

## 环境要求

- Windows 10/11
- Python 3.10 或更高版本
- Python 安装包含 Tkinter（官方 Windows Python 默认包含）
- 不需要安装第三方 Python 包

验证 Tkinter：

```powershell
python -c "import tkinter; print(tkinter.TkVersion)"
```

## 启动

进入本目录后运行：

```powershell
python vm_tcp_tester.py
```

默认连接参数：

| 参数 | 默认值 |
|---|---|
| VisionMaster IP | `172.20.10.7` |
| 端口 | `8000` |
| 读取超时 | `5.0` 秒 |
| 编码 | ASCII |
| 报文结束符 | `\r\n`，即 `0D 0A` |

## VisionMaster侧要求

VisionMaster需要：

1. 配置为TCP服务端。
2. 监听界面中填写的本机IP和端口。
3. 启用数据上传。
4. 接收事件能够解析一行ASCII指令。
5. 流程分支执行后，通过同一连接返回一行以 `\r\n` 结尾的数据。

工具是TCP客户端。即使工具与VisionMaster运行在同一台Windows电脑上，也属于两个不同程序之间的本机TCP通信。

## 使用方法

1. 先在VisionMaster中启动流程和TCP服务端。
2. 确认IP、端口和超时，点击“连接”。
3. 连接状态变为绿色“已连接”后，点击快捷指令或输入自定义指令。
4. 程序自动追加真实的 `\r\n`，输入框中不要手动填写结束符。
5. 查看原始响应以及状态、命令、X、Y解析值。
6. 需要时保存日志，结束联调后点击“断开”。

发送命令后，工具会等待一条响应。在收到响应或发生错误前，其他发送入口会暂时禁用，避免请求与响应错位。

## 预设指令

| 指令 | 目标 |
|---|---|
| `B_RED` | 红色物料方块 |
| `B_ORANGE` | 橙色物料方块 |
| `B_YELLOW` | 黄色物料方块 |
| `B_GREEN` | 绿色物料方块 |
| `B_BLUE` | 蓝色物料方块 |
| `B_PURPLE` | 紫色物料方块 |
| `T_RED` | 红色托盘 |
| `T_ORANGE` | 橙色托盘 |
| `T_YELLOW` | 黄色托盘 |
| `T_GREEN` | 绿色托盘 |
| `T_BLUE` | 蓝色托盘 |
| `T_PURPLE` | 紫色托盘 |

## 返回格式

当前标准返回格式：

```text
BRANCH;<COMMAND>;<X>;<Y>;
```

示例：

```text
BRANCH;B_RED;40.156;10.392;
```

界面解析为：

```text
状态：BRANCH
命令：B_RED
X：40.156
Y：10.392
```

如果响应字段不足、坐标不是数字或返回命令和请求不一致，原始响应仍会保留，并在日志中显示解析警告。

## 状态日志

- `连接`：建立、断开和工具启动状态。
- `发送`：本次发送的命令。
- `接收`：VisionMaster返回的原始文本。
- `警告`：响应可以接收，但不完全符合预期格式。
- `错误`：连接失败、读取超时、对端断开或协议错误。

“清空”只清除当前界面日志，不影响TCP连接。“保存日志”使用UTF-8文本格式。

## 常见问题

### 连接被拒绝

检查VisionMaster流程是否运行、TCP服务端设备是否启用、监听IP和端口是否与工具一致。可先运行：

```powershell
Test-NetConnection 172.20.10.7 -Port 8000
```

### 读取超时

说明连接已建立且命令可能已经发出，但在设定时间内没有收到带换行结束符的完整响应。检查VM分支是否执行、发送数据模块是否运行，以及VM返回报文是否以真实 `0D 0A` 结束。为避免迟到响应污染下一次请求，工具会在超时后关闭连接。

### 指令包含非ASCII字符

通信指令应使用类似 `B_RED` 的英文字符。中文只用于界面标签，不会作为协议命令发送。

### 原始响应存在但解析失败

检查响应是否至少包含：

```text
状态;命令;X;Y;
```

其中X和Y必须能够转换为数字。

## 自动测试

本目录下运行：

```powershell
python -m unittest discover -s tests -v
python -m py_compile vm_tcp_tester.py tests\test_vm_tcp_tester.py
```

测试使用本机模拟TCP服务端，不依赖真实VisionMaster。测试通过能够证明客户端协议、长连接、超时和异常处理符合预期，但不能证明真实VisionMaster流程已经启动或识别结果正确。
