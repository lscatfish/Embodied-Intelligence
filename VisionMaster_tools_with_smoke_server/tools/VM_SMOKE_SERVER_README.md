# VisionMaster 冒烟测试模拟服务端

`vm_smoke_server.py` 用 Python 模拟 VisionMaster TCP 服务端。它不调用相机，也不调用真实 VisionMaster，只接收总控发来的颜色指令，并返回符合当前约定的模拟识别结果。

## 1. 通信协议

编码：ASCII  
报文结束符：真实的 `\r\n`，即十六进制 `0D 0A`

请求：

```text
<COLOR>\r\n
```

`COLOR` 只能是：

```text
RED
ORANGE
YELLOW
GREEN
BLUE
PURPLE
```

成功响应：

```text
BRANCH;<COUNT>;<COLOR>;<POINTS>;\r\n
```

每个点的格式：

```text
(<X>;<Y>;<ANGLE>)
```

示例：

```text
BRANCH;2;RED;(-47.437;-232.965;-9.174)(-15.530;-51.353;-0.348);\r\n
```

零结果：

```text
BRANCH;0;RED;\r\n
```

非法命令：

```text
ERROR;0;<COMMAND>;\r\n
```

## 2. 托盘区和物块区如何切换

每一条新 TCP 连接都有自己独立的顺序：

```text
第 1 个有效颜色请求 -> 查询托盘区
第 2 个有效颜色请求 -> 查询物块区
第 3 个有效颜色请求 -> 查询托盘区
第 4 个有效颜色请求 -> 查询物块区
……
```

非法命令不会改变顺序。TCP 断开再连接后，下一个有效请求重新从托盘区开始。

因此总控一次完整识别应在同一条 TCP 连接中依次发送两次：

```text
第一次：要查询的托盘区颜色
第二次：要查询的物块区颜色
```

两次请求的颜色可以相同，也可以不同。

## 3. 初始模式

初始模式表示六个物块都还在物块区，没有物块移到托盘。

使用默认地址 `192.168.0.200:8000`：

```powershell
python vm_smoke_server.py initial
```

在同一台电脑上测试时，可以改用回环地址和其他端口：

```powershell
python vm_smoke_server.py --host 127.0.0.1 --port 18000 initial
```

## 4. 移行模式

参数写法：

```text
物块颜色:目标托盘颜色
```

例如：

```powershell
python vm_smoke_server.py moved YELLOW:RED PURPLE:PURPLE
```

表示启动时已经发生两次移动：

- 黄色物块已经移到红色托盘；
- 紫色物块已经移到紫色托盘。

也可以覆盖监听地址：

```powershell
python vm_smoke_server.py --host 127.0.0.1 --port 18000 moved YELLOW:RED PURPLE:PURPLE
```

启动参数不允许：

- 同一个物块重复移动；
- 两个物块同时占用同一个托盘；
- 使用六种颜色以外的名称。

## 5. 场景返回规则

- 未移动物块：物块区查询能找到一个，托盘区存在一个同色托盘。
- 已移动物块：物块区查询返回零个。
- 物块移到不同颜色托盘：该托盘被物块遮住，不再返回原托盘颜色。
- 物块移到同色托盘：两者位置重合，只返回一个同色目标。
- 某颜色物块移到其他颜色托盘，同时自己的同色托盘没有被占用：托盘区查询该颜色会返回两个目标。

最后一条正是下面这个场景：

```powershell
python vm_smoke_server.py moved RED:YELLOW
```

新连接第一次发送 `RED\r\n` 时，托盘区会返回两个红色目标：

1. 没有被占用的红色托盘；
2. 已经移动到黄色托盘位置的红色物块。

## 6. PowerShell 终端测试

先启动模拟服务端，再另开一个 PowerShell 窗口运行：

```powershell
$serverIp = "127.0.0.1"
$serverPort = 18000
$encoding = [System.Text.Encoding]::ASCII

$client = [System.Net.Sockets.TcpClient]::new()
$stream = $null
$reader = $null

try {
    $client.Connect($serverIp, $serverPort)
    $stream = $client.GetStream()
    $stream.ReadTimeout = 5000
    $reader = [System.IO.StreamReader]::new(
        $stream,
        $encoding,
        $false,
        1024,
        $true
    )

    foreach ($command in @("RED", "YELLOW")) {
        $request = $encoding.GetBytes($command + "`r`n")
        $stream.Write($request, 0, $request.Length)
        $stream.Flush()

        $response = $reader.ReadLine()
        Write-Host "发送：$command"
        Write-Host "返回：$response" -ForegroundColor Cyan
    }
}
finally {
    if ($null -ne $reader) { $reader.Dispose() }
    if ($null -ne $stream) { $stream.Dispose() }
    if ($null -ne $client) { $client.Dispose() }
}
```

这里第一条 `RED` 查询托盘区，第二条 `YELLOW` 查询物块区。`ReadLine()` 会读取并移除行尾的 `\r\n`，所以终端显示的返回文字中看不到 `\r\n`，但线路上实际存在。

## 7. 注意事项

- 真实 VisionMaster 和模拟服务端不能同时监听同一个 IP、同一个端口。
- 若默认 `192.168.0.200` 不是当前 Windows 网卡实际拥有的地址，启动会失败；可用 `ipconfig` 核对，或用 `--host 0.0.0.0` 监听所有本机网卡。
- 坐标是可重复的测试数据，不是真实相机标定结果。需要其他数据时，可直接修改脚本顶部的 `TRAY_POSES` 和 `BLOCK_POSES`。
- 修改坐标后仍要保持单位和总控预期一致；脚本固定输出三位小数。

