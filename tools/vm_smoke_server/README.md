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

零结果（未识别到该颜色色块，保留请求颜色做回显确认，点字段为空）：

```text
BRANCH;0;RED;;\r\n
```

非法命令：

```text
ERROR;0;<COMMAND>;\r\n
```

拍照命令：

```text
请求:  CAPTURE\r\n
响应:  SUCCESS;0;CAPTURE;\r\n   （--capture-fail 时回 FAILED;0;CAPTURE;）
```

拍照成功后按真机命名规则 `00_YYYYMMDDhhmmssXXXX.jpeg` 写一张图片到 `--image-dir`
（默认 `./data/images`，最大保存 50 张、超出删最旧）。图片来源：`--scene-image-base`
（默认 `tools/vm_smoke_server/data/smoke_images`）下当前场景子目录中的照片循环取，
池为空时写占位图。通过 HTTP 控制页（默认 `:9090`）可运行时切换场景。

## 2. 托盘区和物块区如何确定

真实 VisionMaster **不感知区域**——它只按颜色返回视野里同色色块的坐标，不知道也不关心当前看的是托盘区还是物块区。区域是由**机械臂移动到对应拍照位姿**决定的，**总控自己知道**当前在哪个区。

因此本服务在**启动时**用 `--region` 把区域定死，整个服务期间所有颜色查询都返回这一个区域的结果：

```text
--region block   本次服务固定观察物块区
--region tray    本次服务固定观察托盘区
```

同一颜色在同一条连接里查多次，结果始终一致（不再按请求顺序交替）。要测两个区域，分别起两个服务（用不同端口），或测完一个区再重启换 `--region`。

## 3. 初始模式

初始模式表示六个物块都还在物块区，没有物块移到托盘。

使用默认地址 `192.168.0.200:8000`（以观察物块区为例）：

```powershell
python vm_smoke_server.py --region block initial
```

在同一台电脑上测试时，可以改用回环地址和其他端口：

```powershell
python vm_smoke_server.py --host 127.0.0.1 --port 18000 --region block initial
```

## 4. 移行模式

参数写法：

```text
物块颜色:目标托盘颜色
```

例如（观察托盘区）：

```powershell
python vm_smoke_server.py --region tray moved YELLOW:RED PURPLE:PURPLE
```

表示启动时已经发生两次移动：

- 黄色物块已经移到红色托盘；
- 紫色物块已经移到紫色托盘。

也可以覆盖监听地址：

```powershell
python vm_smoke_server.py --host 127.0.0.1 --port 18000 --region tray moved YELLOW:RED PURPLE:PURPLE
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
python vm_smoke_server.py --region tray moved RED:YELLOW
```

发送 `RED\r\n` 查询时，托盘区会返回两个红色目标：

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

这里 `RED`、`YELLOW` 两次查询都在服务启动时固定的区域内进行（区域由 `--region` 决定，不随请求切换）。`ReadLine()` 会读取并移除行尾的 `\r\n`，所以终端显示的返回文字中看不到 `\r\n`，但线路上实际存在。

## 7. 自定义图像池（HTTP API）

服务启动后可通过 HTTP 控制页（默认 `:9090`）动态切换图像来源：

| 接口 | 方法 | 说明 |
|------|------|------|
| `/pool` | GET | 查询当前池状态 |
| `/pool/image?name=xxx.jpg` | POST | 上传一张 JPEG 到暂存区 |
| `/pool/commit` | POST | 把暂存区按文件名升序提交为自定义池 |
| `/pool/reorder` | POST | 对未发送区按 `id` 重新排序 |
| `/pool/sort` | POST | 对未发送区按文件名升序/降序排序 |
| `/pool/reset` | POST | 指针拨回 0，全部重发 |

`/pool` 返回的 `items` 包含 `id`、`name`、`state`（`sent/next/pending`），以及可选的 `waypoint` 字段：

- `waypoint` 表示该图片在回放池中的**点位归属**；
- 场景模式与手动上传池的 `waypoint` 为 `null`；
- 回放池装载时，`waypoint` 来自 `timeline.json` 中每张照片的 `waypoint` 字段。

## 8. 回放池装载（issue #174）

从管线测试集目录（`replay_parser` 输出的 `timeline.json` + `photos/`）直接装载一次性回放队列：

```powershell
POST http://localhost:9090/pool/replay
Content-Type: application/json

{"dataset_dir":"C:/path/to/dataset"}
```

装载规则：

- 照片顺序按 `timeline.json` 的 `capture_event_idx` 升序排列，**不是文件名序**；
- 每张照片携带 `waypoint` 点位归属，可在 `/pool` 状态里查看；
- 装载成功后 `CAPTURE` 按该顺序一张一张出图，耗尽后回 `FAILED;0;CAPTURE;`；
- 若 `timeline.json` 引用的照片文件缺失，接口返回 `FileNotFoundError` 错误信息。
- Python 装载入口 `load_replay_pool` 支持业务演进重剪：`skip_waypoints` 剔除不再前往站位的照片（建图位姿去重，issue #187），`order` 按文件名完整置换重排 CAPTURE 事件序（拍摄路径换序"先托盘后物块"，issue #188），`repeat_filenames` 让指定照片各喂两次（confirm_placed 空检出双帧确认，issue #193；与 `order` 组合时先重排再重复）；`order` 与过滤后照片集合不一致、`repeat_filenames` 含未知文件名时报 `ValueError`。

## 9. 注意事项

- `--region` 是必填项；要同时测物块区和托盘区，需用不同端口各起一个服务（如 `--port 18000 --region block` 与 `--port 18001 --region tray`）。
- 真实 VisionMaster 和模拟服务端不能同时监听同一个 IP、同一个端口。
- 若默认 `192.168.0.200` 不是当前 Windows 网卡实际拥有的地址，启动会失败；可用 `ipconfig` 核对，或用 `--host 0.0.0.0` 监听所有本机网卡。
- 坐标是可重复的测试数据，不是真实相机标定结果。需要其他数据时，可直接修改脚本顶部的 `TRAY_POSES` 和 `BLOCK_POSES`。
- 修改坐标后仍要保持单位和总控预期一致；脚本固定输出三位小数。

