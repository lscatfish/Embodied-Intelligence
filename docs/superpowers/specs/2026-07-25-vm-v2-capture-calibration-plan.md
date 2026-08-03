# VM 协议 V2.0 对齐 + CAPTURE 拍照 + 固定偏移校核 — 修改计划

日期：2026-07-25
分支：`feat/vm-v2-capture-calibration`
状态：**待用户确认**

## 0. 背景与已确认决策

代码现状：`vm_client.py` 仍说旧协议（`B_RED`/`T_RED` + `OK/NG/ERR` 双格式 + 多行 idle 读取），
而权威协议文档与冒烟服务端已是 V2.0（裸颜色 + 单报文多点）。需要对齐，并为视觉侧下一次
协议变更（传入机器人位姿、直接返回世界坐标）预留 seam。

已与用户确认的决策：

1. **拍照流程**：方块区 / 托盘区 / 任务卡各有固定拍照点位（WaypointManager 已有），
   先拍方块区识别并抓取 → 移到托盘区上方 → 拍照识别托盘 → 放置。区域由机械臂位姿决定，
   VM 不感知区域。
2. **协议 seam**：请求构造 + 响应解析抽成可替换策略，配置 `VM_PROTOCOL=v2`，
   未来 v3（颜色 + x,y,r → 世界坐标）只加策略类，业务层不动。
3. **固定偏移校核**：矫正"相机↔吸盘"与"相机安装↔机器人坐标系"的固定偏差，
   偏移量含 **x, y, z, r 四项**。分两段：
   - **上半（pick 校核）**：识别方块 → 解算理论位 → 机械臂移动到理论位暂停 →
     人工用示教器平移到吸盘正对物块中心 → 前端"保存校核样本"→ 记录差值。
   - **下半（place 校核）**：吸住物块到托盘区 → 拍照 → 解算理论放置位 → 下放
     （吸盘不断电）→ 人工调整（含旋转对正凹槽）→ 保存校核样本 → 记录差值。
   - 多样本取平均（可在页面删除野点），样本 json 留档。
4. **CAPTURE**：响应报文至少含 `SUCCESS` / `FAILED`（文件名未约定），`\r\n` 结尾，
   做弱解析 + TCP 超时处理；成功后读图片目录最新 jpeg；VM 侧最大保存 50 张，
   我们只接受本次拍照后新生成的文件（按 mtime），不读悬空旧图。
5. **Web**：专门开一个"拍照区与校核"页面：各拍照区点位管理（保存当前位置 /
   移动到该位置）+ 颜色识别测试 + 校核样本采集与管理。

## 1. Phase A：VM 协议 V2.0 对齐

### A1. 协议策略层（新建 `src/embodied_agent/vision/protocol.py`）

- `VmProtocolV2`：
  - `build_detect(color_en) -> "RED"`
  - `parse_detect(raw, command) -> DetectResult`：解析
    `BRANCH;COUNT;COLOR;(X;Y;ANGLE)(...);\r\n` 单报文多点；
    `BRANCH;0;COLOR;;` → not_found；`ERROR;0;CMD;` → 抛 `VmProtocolError`；
    颜色回显不一致 → 告警日志但仍解析。
  - `build_capture() -> "CAPTURE"`，`parse_capture(raw)`：弱解析——含 `FAILED` 抛
    `VmProtocolError`，其余（含 `SUCCESS` 或任意回执）视为成功；超时按通信错误处理。
- 基类/协议接口 `VmProtocol`（抽象 build/parse），v3 未来新增文件即可。
- 配置：`VM_PROTOCOL=v2`（默认 v2），`VmClient` 按配置装配策略。

### A2. `vm_client.py` 改造

- 删除 `B_/T_` 命令与旧双格式解析；`detect(color)` 发裸颜色。
- 接收按协议要求：持续缓存直到 `\r\n`（`readline` 天然满足），去掉多行 idle 窗口
  （V2.0 是单报文）；保留 5s 命令超时。
- `detect_block/detect_tray` 合并为 `detect_objects(color)`（裸颜色查询）；
  Block/Tray 类型由 VisionService 按区域上下文赋予。
- `capture_task_card`：改走 `parse_capture` 弱解析；保留"拍照前记录最新图 →
  轮询等待 mtime 更新的文件"，glob 收紧为 `00_*.jpeg`。

### A3. `models.py` / `service.py` 适配

- `VisionObject` 保留 x/y/angle；`width/height/area` 字段删除（V2.0 不返回）。
- `VisionService.find_block/find_tray/confirm_placed/detect_blocks/detect_trays`
  对外签名不变，内部统一调 `vm.detect_objects(color)`，按调用入口包装成
  BlockObject/TrayObject。消歧/WorldState 逻辑不动。
- `CoordinateTransform`：v2 下逻辑不变（相机坐标 + 拍照位姿 → 基坐标）；
  预留 v3 模式开关（VM 直接给世界坐标时只做偏移补偿），本 Phase 只留接口不实现。

### A4. 冒烟服务端补 CAPTURE

- `tools/vm_smoke_server/main.py`：支持 `CAPTURE` 命令——按
  `00_YYYYMMDDhhmmssXXXX.jpeg` 命名写一张测试 jpeg 到 `--image-dir` 指定目录，
  回 `SUCCESS;0;CAPTURE;\r\n`（FAILED 路径用参数模拟）。
- 维护 50 张上限（超出删最旧），贴近真机行为。

## 2. Phase B：固定偏移校核（x/y/z/r）

### B1. `CalibrationService`（新建 `src/embodied_agent/calibration/offset.py`）

面向对象，对上只暴露高阶方法：

- `start_pick_check(color)`：在源区拍照位识别颜色 → 解算理论吸取位姿 →
  机械臂移动到理论位 → 返回理论位姿（页面显示）。
- `start_place_check(color)`：在托盘区拍照位识别 → 解算理论放置位姿 →
  机械臂带块移动到位（吸盘保持吸附）→ 返回理论位姿。
- `save_sample(kind)`：读当前机器人位姿，与理论位姿求差
  `dx, dy, dz, dr`（四元数→Rz 差，角度归一化到 ±180°）→ 追加样本。
- `list_samples() / delete_sample(id)`：样本管理。
- `compute_offset()`：各分量取平均 → 返回建议偏移。
- `apply_offset()`：写入偏移存储并**即时生效**（transform 热更新）。

### B2. 偏移存储与配置

- 样本留档：`data/calibration/samples.json`（含时间戳、kind、理论/实际位姿、差值）。
- 生效偏移：`data/calibration/offset.json`（`dx, dy, dz, dr`，米/度），
  启动时由 config 加载；`.env` 的 `COMPENSATION_DX/DY` 保留为手动兜底，
  **offset.json 存在时优先**（页面"应用偏移"只写 json，不改 .env）。
- 新增 `COMPENSATION_DZ` / `COMPENSATION_DR` 配置项。

### B3. `CoordinateTransform` 扩展

- 目标位姿 = 现有公式 + `dz` 加到 z + `dr` 加到 Rz（rz 由四元数换算后加减再转回）。
- `set_offset(dx, dy, dz, dr)` 热更新接口。

### B4. RobotPose 辅助

- 四元数 ↔ Rz（偏航角）换算工具（现有 `rpy_to_quaternion` 基础上补 `quaternion_to_rz`）。

## 3. Phase C：Web"拍照区与校核"页面

### C1. 后端路由（`gui/routes.py` 新增）

- `GET /api/zones`：四个拍照区点位（task1_obs / task2_card_obs / source_area_obs /
  target_area_obs，复用 WaypointManager，key 映射现有点位名）。
- `POST /api/zones/{name}/save`：读机器人当前位姿覆盖保存。
- `POST /api/zones/{name}/goto`：移动到该点位。
- `POST /api/calibration/detect`：在指定区拍照位识别指定颜色（调 VisionService），
  返回识别坐标（相机系 + 解算后基坐标）。
- `POST /api/calibration/goto-target`：移动到理论目标位（内部缓存理论位姿）。
- `POST /api/calibration/sample`：保存校核样本（当前位姿 vs 缓存理论位姿）。
- `GET /api/calibration/samples` / `DELETE .../samples/{id}`。
- `POST /api/calibration/apply`：计算平均偏移并生效。
- 全部走现有 `_spawn_background` 后台化模式，不阻塞事件循环。

### C2. 前端新页面 `CalibrationView.vue`

- **拍照区卡片 ×4**：显示已存坐标；"移动到该位置"、"保存当前位置"按钮。
- **识别测试**：选区 + 6 色按钮 → 显示返回坐标列表 → "移动到目标"。
- **校核**：到位后人工示教 → "保存样本"；样本表格（时间/类型/dx/dy/dz/dr/
  删除）；"应用偏移"按钮 + 当前生效偏移显示。
- 导航加"校核"页签；i18n zh/en 词条同步。

## 4. Phase D：测试 + 文档

- 单测：V2 解析器（多点/零结果/ERROR/颜色回显不一致）、CAPTURE 弱解析
  （SUCCESS/FAILED/超时/杂回执）、offset 平均与 Rz 差归一化、transform dz/dr、
  offset.json 优先级。
- 集成：冒烟服务端 V2 + CAPTURE 全链路（detect → capture → 取新图）；
  校核流程 mock 机器人端到端（识别→理论位→模拟示教偏移→样本→应用→验证解算含偏移）。
- 既有测试适配：`test_core_modules.py` 等旧协议断言改 V2。
- 文档：
  - `docs/VisionMaster_TCP视觉接口协议.md` 第 8 节"待确认"更新
    （CAPTURE 保留 + SUCCESS/FAILED 弱解析约定）。
  - `docs/design/03-vision.md`、`09-transform.md` 加实现演进头注。
  - `docs/devlog/2026-07/2026-07-25-vm-v2-capture-calibration.md` 开发日志。
  - `AGENTS.md` 待完成项刷新。

## 5. 待确认小问题（不阻塞，plan 确认后可边做边定）

1. **角度约定**：V2.0 的 `ANGLE` 零点/方向视觉侧未定（协议第 8 节），`dr` 先按
   "直接对 Rz 加加减减"实现，真机联调时再校准符号。
2. **下半校核的 place 样本**：用户描述"吸盘不断电、人工旋转对正凹槽后保存"，
   实现上下半样本都记 dx/dy/dz/dr 四项；两段偏移**合并成一个固定偏移**应用
   （用户确认偏差是固定值）。若后续要分 pick/place 两套偏移，结构上加字段即可。
3. 拍照区是否包含左右斜采样位（建图用 6 个点位）也进页面——倾向只放 4 个主拍照区，
   斜采样位仍在原点位面板管理。

## 6. 不做的事

- 不实现 v3 协议（只留 seam）。
- 不动任务对象（scene/assembly）业务逻辑——它们只经 VisionService 高阶方法，
  协议切换对它们透明。
- 不做九点标定自动化采集（`calibration/nine_point.py` 已有，不在本次范围）。
