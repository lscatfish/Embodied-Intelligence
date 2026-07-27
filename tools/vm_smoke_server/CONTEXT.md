# VM 冒烟服务 — 术语表

`vm_smoke_server` 用 Python 模拟 VisionMaster 相机 TCP 服务端。本表锁定该工具内部术语，避免「发送 / 拍照 / 图像池」等 overloaded 词汇在自定义文件夹功能里产生歧义。实现细节不写进本表。

## 图像来源

**图像池 (Image Pool)**:
服务端持有的有序图片列表，CAPTURE 时从中按序取一张写到 `data/images`。任一时刻只来自一个来源。
_Avoid_: 图片列表

**池来源 (Pool Source)**:
当前图像池的取数模式，取值 `scene` 或 `custom`，两者互斥。上传自定义文件夹 → 切 `custom`；点场景按钮 → 切 `scene` 并清空自定义字节与指针。
_Avoid_: 模式（太泛）

**场景模式 (Scene Mode)**:
池来源 = `scene`：从 `data/smoke_images/<场景>/` 顶层读盘上的预设图，按文件名升序。发送行为为**循环**。

**自定义模式 (Custom Mode)**:
池来源 = `custom`：池由用户经浏览器上传的文件夹字节构成，只存内存。发送行为为**一次性队列**。

## 发送语义

**CAPTURE**:
总控经 TCP 发来的拍照指令，是触发出图的**唯一**入口。HTTP 控制页不触发 CAPTURE。
_Avoid_: 拍照（口语同义，但协议术语用 CAPTURE）

**发送 / 出图 (Send)**:
一次 CAPTURE 把池里「下一张」图写到 `data/images` 这一动作。「已发送 / 下一张 / 待发」的划分只在自定义模式下成立；场景模式不引入此划分。
_Avoid_: 网络发送、上传（与本义无关）

**循环 (Cycle)**:
场景模式的发送模型：`pool[pool_index % len(pool)]`，CAPTURE 永远成功、永不空。

**一次性队列 (One-shot Queue)**:
自定义模式的发送模型：`pool_index` 从 0 走到 `len(pool)`，每张只发一次；发完后再 CAPTURE 回 `FAILED;0;CAPTURE;`、不写图。

**指针 (Pointer)**:
`pool_index`——已从队头发出的张数计数。把池切成顶部「已发送」（锁定）与下方「待发」（可拖动重排）两段。
_Avoid_: 游标、cursor

**已发送 (Sent)**:
自定义模式下已被 CAPTURE 出图的池成员，锁死在顶部、不可拖动，是已发生的历史。

**下一张 (Next)**:
池里 `pool[pointer]`，即下一次 CAPTURE 将出图的那张。

**待发 (Pending)**:
「下一张」之后的池成员，可在彼此间拖动或按文件名排序；不含已发送。

**重头开始 (Reset to Head)**:
把指针拨回 0，全部图变回待发；仅自定义模式可用。

## 上传

**打开文件夹 (Open Folder)**:
页面上的文件夹选择对话框（`<input webkitdirectory>`），读取所选文件夹**顶层**的 `.jpg` / `.jpeg`（大小写不敏感）。中途重传 = 整体替换池 + 指针归 0（二次确认）。
