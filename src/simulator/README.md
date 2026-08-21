# simulator — 全量仿真：虚拟机器人 + 视觉世界

一句话定位：`simulator` 是与 `embodied_agent` 并列的顶层包，在纯 Python 里造出一个
**虚拟的机器人 + 视觉世界**——工作台、6 色方块、六槽托盘、任务卡，以及带弹簧吸盘与
腕部相机的工具头。它用三条协议服务全真复刻真机对外接口（机械臂 TCP 8888 / 视觉 TCP
8000），让真实 agent 只需把 `.env` 里的地址指到本机就能在虚拟世界里跑完整装配流程；
另带一个 three.js Web 面板做观察窗与裁判操作。与 `tools/` 下的冒烟服务不同，这里出的是
**当前世界状态的真渲染图**、**真运动时长**、**真吸盘物理**，不是固定假数据。

## 目录结构

```
src/simulator/
├── __init__.py / cli.py / runner.py   # 门面 re-export、独立启动入口 embodied-sim、三件套一键启动编排
├── config/                            # 配置（mount=simulator.yaml 安装参数加载、settings=端口/image_dir 默认）
├── world/                             # 世界数据模型（entities/spring/errors/world/layout，纯 Python 无 I/O）
├── physics/                           # mujoco 3D 物理引擎封装（PhysicsWorld / PhysicsTicker）
├── render/                            # 渲染（camera=腕部虚拟相机、renderer=服务端针孔软渲染器）
├── motion/                            # 运动执行器（五档时长/插值/碰撞钳制/STOP，deep module）
├── net/                               # 仿真 TCP 服务端（robot_server=机械臂、vision_server=视觉）
├── store/                             # 布局存档（layout_store，世界层唯一文件 I/O 层）
├── web/                               # FastAPI 面板 + three.js 前端
├── AGENTS.md                          # 模块文档（文件地图/关键语义）
└── README.md                          # 本文件（使用说明）
```

## 快速启动

### 0. 准备环境（每个 worktree 一次）

```bash
uv sync --extra speech --extra dev --extra vision
```

### 1. 放 three.js vendor（只需一次，有网环境执行）

前端无构建、无 npm，three.js 以 ES module 直接 vendor 到本地且 **gitignore 不入库**
（现场无网可跑）。缺失时页面会提示本 README：

```bash
mkdir -p src/simulator/web/static/vendor
curl -L -o src/simulator/web/static/vendor/three.module.min.js \
  https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.min.js
curl -L -o src/simulator/web/static/vendor/OrbitControls.js \
  https://cdn.jsdelivr.net/npm/three@0.170.0/examples/jsm/controls/OrbitControls.js
```

### 2. 一键启动三件套

```bash
uv run embodied-sim
```

一条命令在同一个虚拟世界上拉起三个服务：

| 服务 | 默认地址 | 说明 |
|------|----------|------|
| 仿真机械臂 TCP | `127.0.0.1:8888` | 全真 AUBO 协议，真运动时长 + 真吸盘物理 |
| 仿真视觉 TCP | `127.0.0.1:8000` | 兼容 `VmClient`，`CAPTURE` 按当前法兰位姿出真渲染图 |
| Web 面板 | `http://127.0.0.1:8090` | three.js 观察窗 + 裁判模式 |

浏览器打开 `http://127.0.0.1:8090` 即可观察与操作。`Ctrl+C` 优雅退出，三件套全部关闭、端口释放。

### 3. 让真实 agent 对接（可选）

仿真端口默认与真机一致，`.env` 只需把地址指到本机：

```ini
ROBOT_HOST=127.0.0.1
VISION_HOST=127.0.0.1
```

然后另开终端 `uv run embodied-agent serve`，即可连到仿真机械臂/视觉跑完整流程。

## CLI 参数

```bash
embodied-sim [--host 0.0.0.0] [--robot-port 8888] [--vision-port 8000] [--panel-port 8090]
             [--seed N] [--image-dir PATH] [--time-scale 1.0] [--capture-fail]
```

| 参数 | 默认 | 说明 |
|------|------|------|
| `--host` | `0.0.0.0` | 三件套监听地址 |
| `--robot-port` | `8888`（.env `ROBOT_PORT`） | 仿真机械臂 TCP 端口 |
| `--vision-port` | `8000`（.env `VISION_PORT`） | 仿真视觉 TCP 端口 |
| `--panel-port` | `8090` | Web 面板端口 |
| `--seed` | 无（真随机） | 布局 + 渲染噪声种子；同种子完全复现 |
| `--image-dir` | .env `IMAGE_DIR` | `CAPTURE` 拍照图保存目录（保留最新 50 张） |
| `--time-scale` | `1.0` | 运动墙钟加速因子（5 = 5 倍速） |
| `--capture-fail` | 关 | 故障注入：`CAPTURE` 一律回 `FAILED` 不写图 |

## 工具头安装参数（simulator.yaml）

相机与吸盘的安装几何（ADR 0018）在仓库根 `simulator.yaml` 配置，手工编辑、长期保存、
重启仿真器生效；文件缺失时全部取内置默认值。该文件**仅仿真器消费**，与真机 `.env`
零关系（真机的 `CAMERA_TO_SUCTION_DX/DY` 是 VM 链路的真实补偿，两边各自维护）。

- `camera.dx/dy/dz`：相机光心相对法兰中心的位置偏移（法兰局部系，米；法兰朝下姿态时
  局部 +Z = 基系下方）。内置默认 `dx=0.10` 是**占位值**，待真机实测替换。
- `camera.rx/ry`：光轴相对法兰局部 +Z 的小倾角（弧度）。
- `suction.mount_drop`：吸盘安装点相对法兰中心的下垂距离（米）。
- `suction.tilt_sx/tilt_sy`：吸盘轴相对法兰局部 +Z 的小倾角（弧度）——倾斜后吸附判定
  与跟随以倾斜解算后的吸嘴尖为准，不再等于法兰 XY 投影。
- `suction.rest_length`：弹簧静止长度（安装点到吸嘴尖，默认 0.06m）。

吸附判定口径（issue #508 泵开关模型）：GRIP = 开泵、RELEASE = 关泵；泵开期间吸嘴与
方块**引擎接触中** 且吸嘴投影圆（唇边直径 9mm）完全落入方块顶面才吸附——压边拒吸，
压缩量不再是密封门槛（min_seal 已退役）。

## Web 面板操作

- **观察窗**：鼠标拖拽旋转视角、滚轮缩放、右键平移（three.js OrbitControls）。
- **裁判模式**：`pointerdown` 命中可拖对象（方块/托盘板/任务卡/台面）后拖到桌面任意位置；
  拖方块入槽会实时判 `IN_SLOT`（与 release 同一语义源 `Tray.slot_at`）。
- **一键随机**：随机摆放工作台与方块，可填种子复现。
- **任务卡**：上传任务卡 1/2 图片（裸字节体，PNG/JPEG 均可），贴到虚拟桌面被腕部相机真实拍到。
- **工作台锁定**：默认锁定，防止误拖；解锁后 `POST /api/workbench/move` 才放行（锁定时 409）。
- **重置**：就地恢复默认布局（不替换世界对象，与机械臂 TCP 共享的引用不断裂）。
- **布局存档**：侧栏「布局存档」区输入名字保存当前布局快照（含任务卡图片，同名覆盖）；
  下拉列表载入/删除任意命名存档。启动时自动恢复最后保存/载入的布局（`data/sim_layouts/<名>/`，
  损坏存档警告 + 回默认布局）；吸盘持有中禁止保存/载入，机械臂运动中禁止保存/载入。
- **状态栏**：法兰位姿（x/y/z + RPY 度）、吸盘持有状态、泵开关状态（开/关）、灯光状态、工作台锁定状态。
- **腕部相机画面**：`<img>` 轮询 `/api/frame.jpeg`（约 2Hz），即 `CAPTURE` 同款渲染流。

面板通信为 REST 轮询（V1 不上 Socket.IO，理由见 `web/app.py` 模块 docstring）；REST 端点契约
见 `web/app.py` 顶部 docstring 的「裁判 REST 一览」。

## 测试

测试在 `tests/simulator/`（tests/ 单树三块之一，issue #528 并入；pyproject testpaths 已含，
全量 `uv run pytest tests/`，单块快跑用显式路径）：

```bash
uv run pytest tests/simulator/ -v
```

覆盖：世界模型、渲染器、机械臂 TCP、视觉 TCP、面板、三件套启动，以及端到端装配联调
（真实 `RobotService`/`VisionService` 对仿真世界跑通「6 方块按色入槽」闭环，零 src 改动）。

## 保真度特性（对接时注意）

- **偏离光轴方块侧面色带**：相机朝下拍摄时，画面边缘的方块侧面色带会并入掩码，可能通不过
  检测器「实心正方形」约束——这与真机透视行为一致。拍照时把法兰移到目标正上方再拍即可避开。
- **泵开关吸附语义（issue #508）**：仿真 GRIP = 开泵、RELEASE = 关泵；吸附成功只由判定
  （吸嘴与方块引擎接触 + 投影圆包含）决定，不再要求弹簧压缩 ≥ 0.01m（密封门槛已退役）。
  标定层 `anchor_z` 的取值口径不变（如方块顶面 0.03 + 弹簧静止长 0.06 − 压缩 0.02 = 0.07，
  保证吸嘴压贴物块顶面后判定通过）；若在仿真上跑完整九点标定 sweep 再装配，此语义与真机
  vacuum 吸附略有差异。
- **`step_hz`/`time_scale`**：运动插值步进频率（默认 20Hz）与时间加速因子仅影响墙钟与中间
  轨迹，不影响到位位姿与抓放语义。
- **镜头畸变可配（issue #504）**：simulator.yaml `camera` 节 k1/k2/p1/p2/k3（OpenCV
  惯例，默认全 0 无畸变，对齐真机链路不纠畸变现状 vision #142）；真机镜头标定出系数
  后填入，渲染与投影同源应用；非零畸变下平面单应拟合有固有残差（径向非线性），默认
  0 无影响。

## 与 tools/ 冒烟服务的区别

| | `vm_smoke_server` | `src/simulator/` |
|---|---|---|
| 定位 | 离线联调替身，纯接口 | 全真物理/渲染仿真 |
| 运动 | 瞬时落位 | 按五档速度表真时长 + 插值动画 |
| 视觉 | 固定假坐标 / 图池轮换旧图 | 按当前法兰位姿真渲染图 |
| 物理 | 无 | 弹簧吸盘吸附/放下、落槽判定 |
| 依赖 | 不 import src/ | 协议原语走 `robot_protocol` 中立底座，不 import `embodied_agent` |

`tools/aubo_smoke_server` 已退役删除（issue #681），AUBO 侧的离线联调/测试替身由本包机械臂 TCP
服务端（`net/robot_server.py`）唯一承担；`vm_smoke_server` 仍保留（`debug vm`）。本包是全量仿真，
与冒烟服务定位不同。
