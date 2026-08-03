# 视觉单一接缝 + TCP 基类 + 探活复用业务连接 —— 重构实施方案

> 日期：2026-07-28 · 分支：`refactor/vision-seam-tcp-base`
> 状态：**批次①已完成**（459 passed / 8 skipped，见 `docs/devlog/2026-07/2026-07-28-视觉单一接缝重构批次1.md`）。
> 本方案经 grilling 逐条确认（14 项决策），分三批次落地。
> 权威约束：[`AGENTS.md`](../../../AGENTS.md)、[`docs/design/coordinate-system.md`](../../design/coordinate-system.md)、赛题任务书（业务目标不可动）。

> **批次重划说明（执行中动态调整，详见 `2026-07-28-refactor-batch1-supplement.md`）**：
> 原计划批次①"视觉输出绝对坐标但任务对象暂用 `to_pick_pose(ctx.transform)`、批次②再改"不可行——
> `compute_pick_target` 内部会 `camera_to_robot` 再变换一次，对绝对坐标会**二次变换**出错。
> 故视觉↔机器人边界（`PickTarget` 契约 + `RobotService` 包办位姿 + `transform` 出 ctx）**已并入批次①**；
> 删 PC=服务端模式亦因 TCP 基类只有客户端模型而并入批次①。批次②随之收窄为剩余清理。

---

## 1. 背景与根因（实锤，非推测）

| # | 现象 | 根因（代码定位） |
|---|------|------------------|
| 1 | **首页徽标红、标定页拍照检测却成功** | `VmClient.probe()`（`vm_client.py:93-121`）开**独立短连接**发 `PING`；VisionMaster 与 AUBO Lua（`tcp.server` 按单一 `PC_IP` 寻址）是**单客户端**服务端，业务连接占着槽位时第二条连接拿不到响应 → 假离线。拍照/检测走**业务连接**（`send_raw`，锁内惰性重连）故成功。两条连接测的不是同一件事。 |
| 2 | **线上 `VISION_BACKEND=opencv` 但装配检测静默走 VM** | `VisionService.detect_blocks/trays` 分支 `if self._backend and waypoint:`（`service.py:103/114`）；所有任务对象调用**都不传 waypoint**（`assembly_task.py:111/123/140/167/169`、`offset.py:104/117`）→ 条件恒假 → 回落 VM TCP。OpenCV 后端在真实任务流里从未被走到。 |
| 3 | **状态条定格、徽标永不更新** | `_collect_service_status`（`server.py:251-256`）用默认 `asyncio.gather`（`return_exceptions=False`），任一路探活抛异常 → 整轮作废，`self._status_items = items`（`:245`）不可达 → 缓存定格；异常被吞在 `level="debug"`（`:228`），`LOG_LEVEL=INFO` 下不可见。 |
| 4 | **点"启动语音"冻结整个 GUI 最长 30s** | `LocalSpeechServiceManager.start/stop/status`（`speech_service.py:48/83/99`）全同步阻塞（`time.sleep` 轮询 ≤30s、`subprocess.run` netstat/taskkill、阻塞 `httpx.get`）；三个 `async def` 处理器（`routes.py:197-207`）直接调用、无 `asyncio.to_thread`。 |
| 5 | **检测能力四套并存** | VM 协议检测（`vm_client.detect_objects`）、OpenCV 标定检测（`opencv/backend.detect`）、Debug 页像素检测（`debug_routes.py:40-63`）、标定页像素检测（`routes.py:649-658`）。`detect_raw/probe/capture` 全硬连线 VM。 |

---

## 2. 架构决策（grilling 共识，14 项）

**视觉**
1. 接缝**只盖检测**；`capture`/`probe` 留在 `VmClient` 共享连接层（两模式都走 VM TCP，非分叉点）。
2. 探活**复用业务连接**、主动往返（重开批次④"独立短连接"决策——看门狗已在后台，锁竞争前提不成立）。
3. **VM / OpenCV 两个对等检测适配器**并存，`vision_backend` 真正可切换。
4. 适配器契约 `detect(color, waypoint, capture_pose, *, layer=None) -> list[VisionObject]`；`waypoint`+`capture_pose` 必填；**统一输出绝对坐标（机器人基坐标系，x/y/z 米，angle 度，世界系逆时针正）**；删除 `world_frame` 分支与 `_wrap`/`_wrap_world` 双包装。
5. 视觉只输出绝对坐标；`RobotService.pick_at/place_at` 内部包办运动位姿；`transform` 移出 `AgentContext`、沉入 VM 适配器。

**TCP 层**
6. 抽**基础 `TcpLineClient`**（连接/锁/`transact`/模板 `probe`），差异（分隔符/探活命令与判定/协议解析）归子类；**删除 Robot 的 PC=服务端模式**。

**GUI**
7. 语音三路由 `asyncio.to_thread` 卸载；`LocalSpeechServiceManager` 保持原样（用户控制的启动器，非越界）。
8. 看门狗**每路探活隔离**、缓存每轮都写、聚合异常记 `warning`；纯定时主动探活。
9. **3s 一轮（全在线）/ 6s（有离线退避）、阈值 2、单路 2s 封顶**，最坏 ≈5–6s 检出离线。

**日志**
10. `LogSink` 契约 + `get_logger(module)` 零样板 + `@logged` 统一分级 + 每进程组合根接 sink。

**测试**
11. 分层接缝测试 + 一条 E2E 冒烟主链路（编程式拉起 `aubo_smoke_server`/`vm_smoke_server`，语音 mock）；xdist 并行 + 压缩 `move_delay` + 修 2 个环境污染测试，守 <2min。

**批次**
12. 批次① = TCP 基类 + 视觉双适配器 + probe 复用业务连接 + 看门狗隔离/3s → **修好红徽标 bug**。
13. 批次② = 机器人深化（pick/place 包办位姿、任务只传绝对坐标、删 server 模式、`transform` 出 ctx）。
14. 批次③ = GUI to_thread + 日志层 + 全链路测试 + xdist。

---

## 3. 目标分层（依赖只向下）

```
┌────────────────────────────────────────────────────────────┐
│ 任务对象 agent/tasks/    只编排服务对象高阶方法，只传数据      │
├────────────────────────────────────────────────────────────┤
│ 服务对象                                                        │
│  VisionService（消歧；持有 WorldState）                        │
│    ├─ VmDetectAdapter（持 VmClient + CoordinateTransform）     │
│    └─ OpenCVDetectAdapter（持 OpenCVDetectBackend）            │
│  RobotService（pick/place 位姿合成；批次②）                    │
│  SpeechClient（网络客户端，不管理语音进程）                    │
├────────────────────────────────────────────────────────────┤
│ TCP 抽象层                                                    │
│  TcpLineClient（基类：连接/锁/transact/模板 probe）            │
│    ├─ VmClient（CRLF；CAPTURE；PING→ERROR 探活；VmProtocolV2） │
│    └─ RobotClient（LF；GETPOSE→POSE 探活；OK/ERROR 命令）      │
├────────────────────────────────────────────────────────────┤
│ LogSink 契约 + get_logger（批次③）                            │
└────────────────────────────────────────────────────────────┘
```

**对象传递规则**：长生命周期对象（服务对象、`WorldState`）进 `AgentContext`；短生命周期对象（一次检测结果、一个位姿）按值过接口。服务对象/`transform` 不再深传到别的层。

---

## 4. 批次①：详细设计

### 4.1 TCP 基类 `TcpLineClient`

**新文件** `src/embodied_agent/net/tcp_line_client.py`（新建 `net/` 包）。

抽 `VmClient` 与 `RobotClient` 的共性（连接生命周期、命令锁、一问一答 transact、探活模板），差异由子类钩子提供：

```python
class TcpLineClient:
    """行分隔 TCP 客户端基类：连接/锁内惰性重连/一问一答 transact/模板探活。

    子类提供：分隔符、探活命令与成功判定、协议解析（各自保留）。
    探活复用业务连接（同一把锁、同一条 socket），不开独立连接——
    单客户端服务端（VM/AUBO）下独立连接拿不到响应会假离线。
    """

    _DELIMITER = b"\n"          # 子类覆盖（VM=b"\r\n"）
    _PROBE_TIMEOUT_S = 2.0      # 探活整体封顶（含锁内惰性建连）

    def __init__(self, host, port, timeout=5.0, logger=None): ...

    # 连接生命周期（共性）
    async def connect(self) -> bool: ...          # 软失败：连不上返回 False 不抛
    async def disconnect(self) -> None: ...
    async def _close(self) -> None: ...
    @property
    def is_connected(self) -> bool: ...

    # 一问一答（共性）：锁内惰性重连 → 写一行 → 带超时读一行
    async def _transact_line(self, command: str, *, timeout: float | None = None) -> str: ...

    # 模板探活（Q2 复用业务连接）：发探活命令 + 读一行 + 子类判定，整体 2s 封顶
    async def probe(self) -> bool:
        try:
            async with asyncio.timeout(self._PROBE_TIMEOUT_S):
                resp = await self._transact_line(self._probe_command(), timeout=self._PROBE_TIMEOUT_S)
            return self._probe_ok(resp)
        except (OSError, asyncio.TimeoutError, ConnectionError):
            return False

    # 子类钩子
    def _probe_command(self) -> str: raise NotImplementedError
    def _probe_ok(self, resp: str) -> bool: raise NotImplementedError
```

**要点**：
- `probe()` 走 `_transact_line` → 复用业务连接与命令锁；整体 `asyncio.timeout(2s)` 封顶（离线时锁内惰性建连也被 2s 截断，不会等满 30s 业务超时）。
- 探活失败**不再 `_close()` 误断业务连接**（批次④的副作用根因之一）；半开连接由 `_transact_line` 收发失败时自行关闭。
- `asyncio.timeout` 需 Python 3.11+；本项目 py310，改用 `asyncio.wait_for` 包裹（实现时注意）。

### 4.2 `VmClient` 瘦身为基类子类

`src/embodied_agent/vision/vm_client.py`：
- 继承 `TcpLineClient`，`_DELIMITER = b"\r\n"`。
- `_probe_command() -> "PING"`；`_probe_ok(resp) -> bool(resp)`（协议 4.3：非法命令必有 `ERROR;0;PING` 回执，非空即活）。
- **删除独立短连接版 `probe()`**（`:93-121`）。
- 保留 `send_raw`（改调 `_transact_line`）、`detect_objects`、`capture_task_card`、`_wait_for_new_image`、`_latest_image`、`apply_config`。
- 统一"最新图片"选择器：`_latest_image` 现状 `00_*.jpeg` 按名倒序；OpenCV 后端是 `*.jpeg` 按 mtime。**统一为 `00_*.jpeg` 按名倒序**（VM 真机命名规则），OpenCV 后端复用 `VmClient._latest_image`（见 4.4）。

### 4.3 `RobotClient` 瘦身为基类子类（删 server 模式）

`src/embodied_agent/robot/client.py`：
- 继承 `TcpLineClient`，`_DELIMITER = b"\n"`。
- `_probe_command() -> "GETPOSE"`；`_probe_ok(resp) -> resp.startswith("POSE")`。
- **删除 PC=服务端模式**：删 `mode` 参数与校验、`_server`、`_on_lua_connected`、`establish()` 的 server 分支、`probe()` 的 server 分支、`apply_config` 的 server 返回 False 分支、`_send_command` 里 `mode == "client"` 条件。`establish()` 简化为"客户端首连（软失败）"。
- 保留全部原子命令（movej/movel/.../get_pose/stop）与 shield 取消模型。
- **红利**：候选③的 gather 异常源（server 模式 probe 不捕获 `OSError/TimeoutError`）随之消失；但每路隔离修复仍要做。

### 4.4 检测适配器接缝

**改写** `src/embodied_agent/vision/backend.py`（接缝升格为完整检测管线）：

```python
@runtime_checkable
class DetectBackend(Protocol):
    """检测后端：完成「拍照 → 检测 → 绝对坐标解算」全链路，输出世界系。"""

    async def detect(
        self, color: str, waypoint: str, capture_pose: RobotPose, *, layer: str | None = None
    ) -> list[VisionObject]:
        """返回绝对坐标候选（x/y/z 米，angle 度，世界系逆时针正）。"""
        ...

    def reload(self, waypoint: str) -> None: ...   # 标定热更新（VM 后端空实现）
    def remove(self, waypoint: str) -> None: ...   # 移除标定（VM 后端空实现）
```

**新文件** `src/embodied_agent/vision/vm_adapter.py` — `VmDetectAdapter`：
- 持有 `VmClient` + `CoordinateTransform`（**transform 沉入此处**）。
- `detect(color, waypoint, capture_pose, *, layer=None)`：忽略 `waypoint`/`layer`；`vm.detect_objects(color)` → 对每个 `VisionObject` 用 `transform.camera_to_robot(obj.x, obj.y, capture_pose)` 解算绝对 `(x_m, y_m, z_m)`，angle 取 VM 已归一的世界系角度（度）→ 返回**绝对坐标 VisionObject**。
- `reload`/`remove`：空实现（VM 无标定层概念）。
- 暴露 `set_offset(...)`/`offset` 透传 transform（供校核热更新）。

**改写** `src/embodied_agent/vision/opencv/backend.py` — `OpenCVDetectBackend` 对齐契约：
- `detect(color, waypoint, capture_pose, *, layer=None)`：用 `capture_pose` 派生 `current_pose_xy=(capture_pose.x, capture_pose.y)` 做位移补偿（现签名是 `current_pose_xy`，改为从 `capture_pose` 取）；`image_path` 入参移除（统一由内部 CAPTURE）。
- 输出**单位归米**：现 `model.transform` 出 mm，统一 `/1000` → 米；angle 保持度（世界系）。
- `_latest_image` 改为复用 `VmClient._latest_image`（统一 `00_*.jpeg` 按名倒序），消除两套选择器。
- `reload`/`remove` 不变。

### 4.5 `VisionService` 瘦身

`src/embodied_agent/vision/service.py`：
- 构造改为 `VisionService(vm, backend, world, logger=None)`——`backend` **必填**（VM 模式传 `VmDetectAdapter`，OpenCV 模式传 `OpenCVDetectBackend`）；**移除 `transform` 参数**（已沉入 VM 适配器）。
- `detect_blocks/detect_trays(color, capture_pose, *, waypoint, layer=None)`：**`waypoint` 改必填**；删除 `if self._backend and waypoint` 内联分支，统一 `objects = await self._backend.detect(color, waypoint, capture_pose, layer=layer)`；包装只做"绝对坐标 → BlockObject/TrayObject（带 capture_pose）"，**删除 `_wrap`/`_wrap_world` 双包装与 `world_frame` 判断**。
- `_base_xy` 简化为 `(obj.x, obj.y)`（已是绝对米）；`base_position` 同理。消歧阈值 `DISAMBIGUATE_THRESHOLD_M=0.02` 不变（已是米）。
- `probe()` 透传 `vm.probe()`（现复用业务连接）；`capture_task_card()` 透传 `vm.capture_task_card()`；`detect_raw()` 透传 `vm.detect_objects()`（调试用，保留 VM 裸检测语义）。
- `reload_calibration`/`remove_calibration` 透传 backend（VM 适配器空实现）。

### 4.6 看门狗每路隔离 + 3s/6s

`src/embodied_agent/gui/server.py`：
- 常量：`_PROBE_INTERVAL_HEALTHY_S = 3.0`、`_PROBE_INTERVAL_DEGRADED_S = 6.0`、`_PROBE_FAIL_THRESHOLD = 2` 不变。
- `_collect_service_status`：**每路探活各自 try/except**（一路抛 → 该项 `ok=False, msg="探活异常"`，不牵连其余），不再用裸 `asyncio.gather` 全有或全无。可用 `gather(..., return_exceptions=True)` 后逐项归一，或四个独立小协程。
- `_probe_services_once`：缓存**每轮都写**（即便部分项异常）。
- `_status_watchdog_loop` 的 `except` 日志 `level="debug"` → **`warning`**（INFO 下可见）。
- `get_service_status` 首次同步探活包 try/except（避免 500、缓存留 None）。
- `_run_precheck` 三项同样每路 try/except（与看门狗一致）。

### 4.7 CLI 接线

`src/embodied_agent/cli.py`（`:236-298`）：
- 构建 `transform = CoordinateTransform(config)` + 校核 offset 加载（不变）。
- **按 `vision_backend` 构建适配器**：
  - `vm`：`backend = VmDetectAdapter(vm_client, transform)`
  - `opencv`：`backend = OpenCVDetectBackend.load_all(image_dir=..., vm_client=vm_client)`（detect 内部用 transform？不——OpenCV 用 homography，不持 transform）
- `VisionService(vm_client, backend, world, logger=...)`（去掉 transform 参数）。
- `RobotClient(host=config.robot_host, port=..., logger=...)`（去掉 `mode`、去掉 `robot_bind_host` 的 server 分支）。
- `ctx = AgentContext(...)`：**批次①暂保留 `transform` 字段**（任务对象 `to_pick_pose(ctx.transform)` 仍在用），批次②移除。
- `CalibrationService(robot_service, vision_service, transform, calib_store, ...)`：transform 仍传入（校核写 offset → VM 适配器热更新；批次①让 `CalibrationService` 通过 `vision_service` 拿到 VM 适配器设 offset，或暂保留直接持 transform——实现时取耦合更小者）。

### 4.8 调用方补 `waypoint`（消灭静默回落）

- `agent/tasks/assembly_task.py`：`find_block/find_trays/confirm_placed/detect_blocks/detect_trays` 调用补 `waypoint=`——源区 `"source_area_obs"`、目标区 `"target_area_obs"`、建图循环用循环变量 `wp`（`:108/120/138/164` 已有观察位名，直接传入）。
- `calibration/offset.py:104/117`：`find_block/find_trays` 补 `waypoint=`（校核流程的观察位名，实现时按其上下文确定）。
- `agent/tasks/scene_task.py`：只用 `capture_task_card`，不受影响。

### 4.9 GUI 路由收口（检测走适配器）

- `gui/debug_routes.py` `/vision/detect`：**删除 OpenCV 分支里自建 `ColorDetector` 的像素检测**，统一走 `ctx.vision` 的检测接口（返回绝对坐标）。若 Debug 页需要**裸像素坐标**用于排障，则在适配器上加一个明确命名的 `detect_pixels`（或保留 `detect_raw` 仅 VM），**不允许在路由里手搓第四套检测**。
- `gui/routes.py` 九点标定 `collect`（`:649-658`）：这是 **homography 标定采集，本质需要裸像素坐标**（标定求解的输入），不属于"生产检测"。保留其调用 `ColorDetector` 取像素，但**收敛为一个标定专用入口**（实现时可放在 `OpenCVDetectBackend` 上暴露 `detect_pixels_for_calibration`），消除路由内手搓。

### 4.10 标定工具说明（不改）

- `calibration/nine_point.py`：这是**求解相机↔吸盘偏移的 VM 九点标定 CLI**（与 OpenCV homography 标定是两回事），需要**相机系原始坐标**，直接用 `VmClient.detect_objects` 合理，**不纳入生产检测接缝**（它是标定工具，不是检测消费者）。保持现状，仅在删 server 模式后把 `_build_clients` 的 `mode=config.robot_mode` 去掉。

---

## 5. 批次①测试改动

| 文件 | 改动 |
|------|------|
| `tests/agent/test_vm_client.py` | probe 测试改"复用业务连接"契约：断言 probe 走业务 socket（不开新连接）、`PING→ERROR` 判活；删"独立连接"旧断言。 |
| `tests/agent/test_robot_client.py` | 删 server 模式相关用例；probe 改基类模板契约；`test_probe_does_not_touch_business_connection` 改写为"probe 复用连接但 2s 封顶、不堵业务"。 |
| **新增** `tests/net/test_tcp_line_client.py` | 基类契约：transact 一问一答、锁内惰性重连、模板 probe（子类钩子）、2s 封顶、失败不抛返回 False。 |
| `tests/vision/test_service_opencv.py` / `test_backend_protocol.py` | 适配器新契约：`detect(color, waypoint, capture_pose, layer)` 输出**绝对坐标米**；VM/OpenCV 两适配器输出同构。 |
| **新增** `tests/vision/test_vm_adapter.py` | `VmDetectAdapter` 把相机坐标解算为绝对米（mock VmClient + 真 CoordinateTransform）。 |
| `tests/agent/test_vision_service.py` | 消歧在绝对坐标上进行；`waypoint` 必填；无 `world_frame` 分支。 |
| `tests/gui/test_service_status.py` | **每路隔离**：一路抛异常其余照常写缓存；缓存每轮更新；异常 warning 级。 |
| `tests/gui/test_precheck.py` | 预检每路隔离；删 server 模式提示语断言（批次②同步）。 |
| `tests/agent/test_agent_flow.py` | 任务对象检测调用断言带 `waypoint`。 |

**环境隔离修复（批次①顺带，2 个失败转绿）**：`tests/vision/test_backend_protocol.py::test_config_has_vision_backend_field` 与 `tests/gui/test_routes.py::test_restart_required_only_for_changed_keys` 用 `monkeypatch.delenv("VISION_BACKEND", raising=False)` 隔离进程环境。

---

## 6. 风险与缓解

| 风险 | 缓解 |
|------|------|
| 单位归一（mm→m）改动面广，消歧/校核/WorldState 全受影响 | 在适配器边界**一次性**归米；`_base_xy`/`base_position` 简化后写专项单测覆盖 mm/m 边界。 |
| `waypoint` 必填破坏所有检测调用方 | 调用方有限（assembly_task/offset/scene_task），逐个补传；编译器 + 测试兜底。 |
| probe 复用业务连接后，离线时占业务锁 ≤2s/3s | 看门狗在后台、不在请求路径；2s 封顶（含建连）；可接受。真机若发现与运动命令抢锁，再评估降频。 |
| 删 server 模式波及 `apply_config`/预检提示/CLI | 已盘点所有 `robot_mode` 引用（cli.py:245/323、server.py:160、config.py），批次①②分批清理。 |
| transform 沉入 VM 适配器后校核 offset 热更新链路 | `CalibrationService` 经 `VisionService` 暴露的适配器接口设 offset；写校核→VM 适配器→detect 的集成测试。 |
| 真机单客户端行为冒烟服务复现不了 | 冒烟服务是多客户端，probe 复用业务连接后**多客户端/单客户端都能正确判活**（不开第二连接），冒烟服务即可验证；真机最终确认。 |

---

## 7. 验收标准（批次①）

1. 全量测试通过（含新增），`ruff check`/`ruff format` 通过。
2. `VISION_BACKEND=opencv` 下，装配任务的 `find_block/find_trays` **确实走 OpenCV 适配器**（用日志或断言证明，不再静默回落 VM）。
3. 看门狗：任一路探活抛异常，其余四项状态照常更新；缓存不再定格。
4. probe 复用业务连接：单客户端语义下不再假离线（冒烟服务 + 真机各验一轮）。
5. 业务目标零回归：任务一/任务二流程与播报不变（`test_agent_flow` 全绿）。

---

## 8. 批次②③范围（批次①完成后细化）

**批次② — 机器人深化**
- `RobotService.pick_at(abs_target)/place_at(abs_target)`：入参改为绝对坐标目标（x/y/z 米 + angle 度），内部用迁入的 `CoordinateTransform.compute_pick/place_target`（或等价逻辑）合成完整 6 自由度位姿。
- 任务对象改 `await robot.pick_at(block.abs_target)`，不再持 transform。
- 删 `VisionObject.to_pick_pose/to_place_pose/to_base`、`models.py` 的 transformer 依赖。
- `AgentContext` 移除 `transform` 字段；`compute_pick/place_target` 迁入机器人侧。
- 清理所有 `robot_mode` 残留（config 字段、预检提示、文档）。

**批次③ — GUI + 日志 + 测试**
- 语音三路由 `asyncio.to_thread`；`homography_finish` CPU 解算补 `to_thread`。
- 日志抽象层：`LogSink` 契约 + `get_logger(module)` + `@logged` 统一分级 + 每进程组合根接 sink（agent FileSink / GUI FanoutSink / 语音 loguru）。
- 全链路分层接缝测试 + E2E 冒烟主链路（编程式拉起两个冒烟服务，语音 mock，断言业务目标达成）。
- pytest-xdist 并行 + 压缩 `test_agent_flow` 的 `move_delay` → 守 <2min。

---

## 9. 推进节奏

1. 本方案批准后，先做批次①；每批做完跑全量测试 + ruff + 写开发日志（`docs/devlog/`），再进下一批。
2. 大量变更按逻辑分组拆分 commit（遵循 AGENTS.md 提交纪律）。
3. 每批不破坏业务目标为硬门槛。
4. **每批开始前回顾设计、完成后开子代理 review**——详见第 11 节执行协议。

---

## 10. 批次②③详细设计

> 以下为**初始设计**，落地时按第 11 节动态补充；补充设计归档到 `docs/superpowers/specs/2026-07-28-refactor-batchN-supplement.md`。

### 10.1 批次② — 机器人深化（transform 唯一归属 + pick/place 包办 + 删 server 模式）

**目标**：视觉只输出绝对坐标（批次①已完成）；本批把"绝对坐标 → 完整运动位姿"的合成收进 `RobotService`，`transform` 唯一归属机器人侧，任务对象/标定/ GUI 都不再直接持 transform；删除 PC=服务端模式残留。

#### 10.1.1 transform 唯一归属 RobotService

- `RobotService.__init__` 增加 `transform: CoordinateTransform` 参数（cli.py 注入那个唯一实例）。
- **同一个 transform 实例**也注入 `VmDetectAdapter`（批次①已建）——VM 适配器用 `camera_to_robot` 解算绝对坐标，RobotService 用 `compute_pick/place_target` 合成位姿、`set_offset` 热更新。**全系统只有这一个 transform 实例，由 RobotService 持有**；VisionService/任务对象/CalibrationService 都不再持。
- `RobotService` 暴露：
  - `set_transform_offset(dx, dy, dz, dr)` / `transform_offset` 属性（供校核与 GUI 读偏移）。

#### 10.1.2 pick/place 位姿合成下沉 RobotService

- `compute_pick_target(obj) / compute_place_target(obj)` 迁入 `RobotService`（改造自 `CoordinateTransform` 同名方法）：入参为带**绝对坐标（米）+ angle（度）+ capture_pose** 的物体对象，内部合成完整 6 自由度 `RobotPose`。
  - pick：`xy` 取物体绝对坐标；`z = work_z + offset_dz`；`Rz = 物体angle + offset_dr`；`Rx/Ry` 取 `capture_pose`。
  - place：`xy` 取物体绝对坐标；`z` 同上；`Rz = capture_pose.rz + offset_dr`（保持拍照位姿态）；`Rx/Ry` 取 `capture_pose`。
  - 注意：绝对坐标已由视觉解算（含 `camera_to_suction` + offset dx/dy），此处**不再重复叠加** dx/dy，只用 dz/dr。实现时核对公式，避免偏移重复补偿。
- `RobotService.pick_at(obj) / place_at(obj)`：入参从 `RobotPose` 改为**物体对象**（内部 `compute_pick_target(obj)` → 现有序列 hover→descend→grip/release→ascend）。
- `CoordinateTransform` 瘦身为**纯解算工具**：保留 `camera_to_robot`（VM 适配器用）、`set_offset`/`offset`；`compute_pick/place_target` 迁出后删除（或保留为 RobotService 调用的静态解算，二选一，实现时取耦合更小者）。

#### 10.1.3 数据契约（避免 robot → vision 反向依赖）

- `pick_at/place_at/compute_*_target` 的入参用**结构化位姿数据**，不让 `robot/service.py` import `vision/models.py`：
  - 方案 A（推荐）：在 `robot/pose.py` 定义轻量数据类 `PickTarget(x, y, z, angle_deg, capture_pose)`（纯数据，按值传递）；视觉侧 `VisionObject` 提供 `to_pick_target()` 产出它（替代现 `to_pick_pose(transformer)`）。
  - 方案 B：直接用 `VisionObject`（robot 依赖 vision.models）。耦合更重，不推荐。
- 任务对象：`block = await vision.find_block(...)` → `await robot.pick_at(block.to_pick_target())`，**全程不碰 transform**。

#### 10.1.4 调用方改造

| 文件 | 改动 |
|------|------|
| `agent/context.py` | 移除 `transform` 字段与 import（`:12/:31`）。 |
| `agent/tasks/assembly_task.py:132/134` | `robot.pick_at(block.to_pick_target())` / `robot.place_at(tray.to_place_target())`。 |
| `calibration/offset.py` | 移除 `transform` 构造参数（`:86/:92`）；`:107/:120` 改 `robot.compute_pick_target(block)` / `robot.compute_place_target(tray)`；`:180` `apply_offset` 改 `robot.set_transform_offset(**offset)`。 |
| `agent/orchestrator.py:277` | `ctx.transform.set_offset(...)` → `ctx.robot.set_transform_offset(...)`。 |
| `gui/server.py:86` | `get_transform_offset` → `ctx.robot.transform_offset`。 |
| `vision/models.py` | 删 `to_pick_pose/to_place_pose/to_base`（`:28-63`）；按 10.1.3 加 `to_pick_target/to_place_target`（产出 `PickTarget`）。 |
| `cli.py` | `RobotService(robot_client, gui.waypoints, config, transform, logger=...)`；`CalibrationService(robot_service, vision_service, calib_store, ...)`（去 transform 参数）。 |

#### 10.1.5 删 PC=服务端模式残留

| 文件 | 改动 |
|------|------|
| `config.py:18` | 删 `robot_mode` 字段（删 server 模式后无意义）。 |
| `cli.py:245/246/323` | 删 `robot_bind_host` server 分支；`RobotClient(host=config.robot_host, ...)`；`main()` 删 server 日志分支。 |
| `orchestrator.py:253/278` | `restart.extend(...)` 去掉 `"robot_mode"`；注释更新。 |
| `server.py:160` | 预检提示语去掉 client/server 分支，统一 client 文案。 |
| `calibration/nine_point.py:150` | `RobotClient(host=config.robot_host, port=config.robot_port)`（去 `mode`）。 |
| 文档 | `docs/design/04-robot.md`、`AGENTS.md` 移除 server 模式描述。 |

#### 10.1.6 批次②测试

- `tests/agent/test_robot_service.py`：`pick_at/place_at` 收物体对象、内部合成位姿（断言 hover→descend→grip/release→ascend 序列 + 合成位姿正确）。
- `tests/agent/test_calibration.py`：校核经 `robot.compute_*_target` / `robot.set_transform_offset`，不持 transform。
- `tests/agent/test_config_hot_update.py`：删 `robot_mode` 相关；offset 热更新经机器人服务。
- `tests/agent/test_agent_flow.py`：任务对象不再引用 `ctx.transform`。
- 删/改所有 `robot_mode` 用例（`test_precheck.py` 等）。

---

### 10.2 批次③ — GUI to_thread + 日志抽象层 + 全链路测试

#### 10.2.1 GUI 阻塞卸载（候选④）

| 文件 | 改动 |
|------|------|
| `gui/routes.py:197-207` | 三路由改 `return await asyncio.to_thread(gui.speech_service.status/start/stop)`。 |
| `gui/routes.py` `homography_finish`（`:754-798`） | `model.calibrate(pairs)` + `model.save()` 包 `asyncio.to_thread`（CPU 解算不阻塞循环）。 |
| `LocalSpeechServiceManager` | **保持同步不动**（用户控制的启动器，to_thread 卸载即可）。 |

- 测试：`tests/gui/test_routes.py` 断言语音起停经 `to_thread`（mock 一个慢 `start()`，事件循环不被阻塞——并发探针仍即时响应）。

#### 10.2.2 日志抽象层（候选⑩）

四层落地（理想方案 A）：

1. **`LogSink` 契约**（新文件 `src/embodied_agent/logging/sink.py`，新建 `logging/` 包或并入 `logging_utils.py`）：
   ```python
   class LogSink(Protocol):
       def log(self, module: str, action: str, data: str, level: str = "info", **ctx) -> None: ...
   ```
2. **`get_logger(module)` 零样板**（`logging_utils.py`）：模块级默认 sink + `BoundLogger`（携带 module 名与可选 ctx）。服务对象 `logger=None` 时**自动接默认 sink**（不再静默）。
   ```python
   _default_sink: LogSink | None = None
   def set_default_sink(sink: LogSink) -> None: ...
   def get_logger(module: str) -> "BoundLogger": ...
   class BoundLogger:
       def log(self, action, data, level="info", **ctx): ...   # module 已绑定
   ```
3. **`@logged` 统一分级**：策略只在此处——业务方法 info、wire 收发 debug、异常自动 `{method}_error`（error）。`self._logger is None` 时回退 `get_logger(module)`（消静默漏日志）。
4. **每进程组合根接 sink**：
   - agent（`cli.py`）：`set_default_sink(AgentLogger(...))`（`AgentLogger` 实现 `LogSink`，保留 JSONL + GUI fanout）。
   - GUI：`AgentLogger` 已是 fanout sink，复用。
   - 语音进程（`speech/pc_service.py`）：loguru 包一个 `LoguruSink` 实现 `LogSink`（落文件，GUI tail）。

- **统一事件格式** `{time, source, level, module, action, data}`：三 sink 同构，前端日志查看器无差别归一化（现状 `gui/log_reader.normalize_entry` 已做，确认对齐）。
- 测试：`tests/infra/test_logging.py` 扩展——`LogSink` 契约、`get_logger` 零样板（注入 fake sink 捕获断言）、`@logged` 分级、`logger=None` 不再静默。

#### 10.2.3 全链路测试（候选⑪）

**分层接缝测试**：
- TCP 协议层：`tests/net/`（批次①已建基类测试）+ VM/AUBO 冒烟服务驱动协议测试（现有 `test_vm_client`/`test_aubo_smoke_server_v2` 适配新契约）。
- 服务对象层：vision 两适配器各自"拍照→检测→绝对坐标"（`test_vm_adapter`/`test_service_opencv`）、robot "发运动收位姿 + pick/place 合成"。
- 任务编排层：`test_agent_flow`（mock 服务注入）。
- GUI 聚合层：`test_service_status`（探活→状态条）。

**E2E 冒烟主链路**（新增 `tests/e2e/test_assembly_smoke.py`）：
- fixture **编程式拉起** `tools/aubo_smoke_server` + `tools/vm_smoke_server`（ephemeral 端口，import 其 `main`/`server` 模块；现有 `test_vm_client`/`test_aubo_smoke_server_v2` 已是此模式，复用扩展）。
- 跑通"意图→任务二→视觉检测出绝对坐标→机器人抓放→复测→语音播报"，**断言业务目标达成**（方块按指令放对托盘、完成播报触发）。
- **语音用 mock 引擎**（不进真实 ASR/TTS，避免 GPU 模型依赖）。

**<2min 保障**：
- `pyproject.toml` dev 依赖加 `pytest-xdist`；按需 `-n auto`（注意冒烟服务端口隔离，用 ephemeral port 避免并行冲突）。
- 压缩 `tests/agent/test_agent_flow.py:137` 的 `move_delay=2.0`（改小或虚拟时钟）。
- 环境隔离：`monkeypatch.delenv("VISION_BACKEND", raising=False)`（批次①已修 2 个，本批确认无新增环境污染）。

#### 10.2.4 批次③测试清单

- `tests/gui/test_routes.py`：语音 to_thread 不阻塞；homography_finish to_thread。
- `tests/infra/test_logging.py`：LogSink/get_logger/@logged 分级/不静默。
- `tests/e2e/test_assembly_smoke.py`：E2E 主链路（新增）。
- 全量 `-n auto` 跑通且 <2min。

---

## 11. 执行与 review 机制（工作机制，每批强制）

### 11.1 批次开始前 — 回顾设计
- 重读本方案对应批次章节 + 已有补充设计 + 相关开发日志。
- 用 `codegraph_explore`/`Read` 核对**待改文件的当前状态**（索引可能已变），确认设计假设仍成立。
- 列出本批 commit 切分与测试清单，再动手。

### 11.2 批次执行中 — 动态补充设计
- 发现设计未覆盖的细节/偏差，**先记录到补充设计文件** `docs/superpowers/specs/2026-07-28-refactor-batch{N}-supplement.md`（追加式），再实现。
- 补充设计须写明：偏离原设计的点、原因、影响面、测试调整。

### 11.3 批次完成后 — 子代理 review（强制）
- 开 **review 子代理**（`Agent` 工具，`subagent_type=general-purpose` 或 `code-review` 技能），输入：
  - 本方案对应批次的**原始设计**；
  - 该批的**补充设计**；
  - 本批 `git diff`（实际改动）。
- review 维度：
  1. **符合设计**：改动是否落在设计范围内，有无未声明的越界改动；
  2. **业务目标零回归**：任务一/任务二流程与播报不变；
  3. **分层纪律**：依赖只向下、transform/服务对象未深传、接缝宽度符合决策；
  4. **测试充分**：设计要求的测试都在、全量绿；
  5. **代码质量**：ruff 过、无新增静默兜底、符合 AGENTS.md。
- review 结论写入开发日志；发现问题先修再进下一批。

### 11.4 硬门槛与 commit 纪律
- 每批结束：全量测试绿 + `ruff check`/`ruff format` 过 + 开发日志（`docs/devlog/YYYY-MM-DD-<主题>.md`）+ review 子代理结论。
- 大量变更按逻辑分组拆分 commit；不破坏业务目标为不可逾越门槛。
- 真机验证项（单客户端探活、OpenCV 实走）在开发日志标注"待真机"，不阻塞合入但需跟踪。
