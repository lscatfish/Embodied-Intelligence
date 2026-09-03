# VisionMaster 冒烟测试模拟服务端（采图链路）

`vm_smoke_server` 用 Python 模拟 VisionMaster TCP 服务端的**采图链路**：CAPTURE 拍照 + 其余命令（含 `PING`）的 `ERROR` 回执 + HTTP 自定义图像池。它不调用相机，也不调用真实 VisionMaster。

> 颜色检测命令（裸颜色请求 + `BRANCH` 点串响应）已随 issue #1333 退役删除——
> 本服务不再模拟颜色识别，区域/移行/场景返回规则等检测相关能力同批移除。
> 颜色/方块/槽/托盘检测统一由本地 OpenCV 唯一检测后端完成。

## 1. 通信协议

编码：ASCII
报文结束符：真实的 `\r\n`，即十六进制 `0D 0A`

拍照命令：

```text
请求:  CAPTURE\r\n
响应:  SUCCESS;0;CAPTURE;\r\n   （--capture-fail 时回 FAILED;0;CAPTURE;）
```

其余一切命令（含 `PING` 与已退役的颜色命令）：

```text
ERROR;0;<COMMAND>;\r\n
```

PING 探活依赖该非空回执（协议 4.3：总控以 ERROR 回执判活）。

拍照成功后按真机命名规则 `00_YYYYMMDDhhmmssXXXX.jpeg` 写一张图片到 `--image-dir`
（默认 `./data/images`，最大保存 50 张、超出删最旧）。图片来源：`--scene-image-base`
（默认 `tools/vm_smoke_server/data/smoke_images`）下当前场景子目录中的照片循环取，
池为空时写占位图。通过 HTTP 控制页（默认 `:9090`）可运行时切换场景。

`--capture-no-save`：CAPTURE 回 `SUCCESS;0;CAPTURE;` 但**不写图**——模拟真机
「回执成功 ≠ 文件已落盘」（协议只约定回执含 SUCCESS/FAILED，未约定落盘时机），
用于测总控「等新图超时」路径（总控 3 秒未等到新图按失败处理）。

## 2. 启动

使用默认地址 `192.168.0.200:8000`：

```powershell
python vm_smoke_server.py
```

在同一台电脑上测试时，可以改用回环地址和其他端口：

```powershell
python vm_smoke_server.py --host 127.0.0.1 --port 18000
```

指定初始场景（CAPTURE 从该场景图像池循环取图；不指定默认 `source_area`）：

```powershell
python vm_smoke_server.py --initial-scene task_card_obs
```

也可经仓库 CLI 启动（自动接入 .env 的 IMAGE_DIR）：`embodied-agent debug vm`。

## 3. PowerShell 终端测试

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

    foreach ($command in @("CAPTURE", "PING")) {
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

`ReadLine()` 会读取并移除行尾的 `\r\n`，所以终端显示的返回文字中看不到 `\r\n`，但线路上实际存在。

## 4. 自定义图像池（HTTP API）

服务启动后可通过 HTTP 控制页（默认 `:9090`）动态切换图像来源：

| 接口 | 方法 | 说明 |
|------|------|------|
| `/pool` | GET | 查询当前池状态 |
| `/pool/image?name=xxx.jpg` | POST | 上传一张 JPEG 到暂存区 |
| `/pool/commit` | POST | 把暂存区按文件名升序提交为自定义池 |
| `/pool/reorder` | POST | 对未发送区按 `id` 重新排序 |
| `/pool/sort` | POST | 对未发送区按文件名升序/降序排序 |
| `/pool/reset` | POST | 指针拨回 0，全部重发 |

`/pool` 返回的 `items` 包含 `id`、`name`、`state`（`sent/next/pending`）字段（回放池装载能力与 `waypoint` 字段已随 issue #751 退役）。

## 5. 注意事项

- 真实 VisionMaster 和模拟服务端不能同时监听同一个 IP、同一个端口。
- 若默认 `192.168.0.200` 不是当前 Windows 网卡实际拥有的地址，启动会失败；可用 `ipconfig` 核对，或用 `--host 0.0.0.0` 监听所有本机网卡。
- 检测回归不经过本服务：颜色检测用真机照片数据集（tests/embodied_agent/vision/），本服务只服务采图与联调链路。
