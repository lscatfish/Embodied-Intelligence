# 2026-07-25 VM 协议 V2.0 对齐 + CAPTURE 拍照 + 固定偏移校核

分支：`feat/vm-v2-capture-calibration`
计划文档：`docs/superpowers/specs/2026-07-25-vm-v2-capture-calibration-plan.md`

## 背景

代码仍停留在旧协议（`B_RED`/`T_RED` + `OK/NG/ERR` 双格式 + 多行 idle 读取），而权威协议
文档与冒烟服务端已是 V2.0（裸颜色 + 单报文多点）。同时确认三个新需求：

1. `CAPTURE` 拍照保留（弱解析 `SUCCESS`/`FAILED`，照片命名 `00_时间戳XXXX.jpeg`，上限 50 张）。
2. 视觉侧后续会改协议（请求携带机器人位姿 x,y,r → VM 直接返回世界坐标），需要协议 seam。
3. 固定偏移校核：矫正相机↔吸盘与相机安装↔机器人坐标系的固定偏差（dx/dy/dz/dr 四项），
   分上半（吸取位）/下半（放置位）两段，人工示教微调取差值样本，多样本平均后生效。

## 修改文件

### Phase A：协议 V2.0 对齐

- **新增 `src/embodied_agent/vision/protocol.py`**：协议策略层。
  `VmProtocolV2`（`build_detect`/`parse_detect`/`build_capture`/`parse_capture`）+
  `create_protocol(name)` 工厂；`ERROR`/`FAILED` 均弱匹配（报文含关键字即判错）；
  头部字段 `split(";", 3)`（点串内部也含分号，不能整行 split）。
- **`vision/vm_client.py` 重写**：连接层只做收发；`detect_block/detect_tray` 合并为
  `detect_objects(color)`（VM 不感知区域）；去掉多行 idle 窗口（V2.0 单报文）；
  取图收紧为 `00_*.jpeg` 且只认本次拍照后新生成的文件。
- **`vision/models.py`**：删除 `width/height/area`（V2.0 不返回）。
- **`vision/service.py`**：`detect_blocks/detect_trays` 对外签名不变，内部统一调
  `detect_objects`，按调用入口包装 Block/Tray 类型（区域上下文在服务层）。
- **`config.py`**：`vm_idle_read_ms` → `vm_protocol`（默认 `v2`）。
- **`cli.py`**：按配置装配协议策略。
- **`calibration/nine_point.py`**：适配 async 客户端（此前调同步 API 已失效）。
- **`tools/vm_smoke_server/main.py`**：补 `CAPTURE`（写 `00_时间戳XXXX.jpeg`、50 张上限、
  `--image-pool` 循环取真实照片、`--capture-fail` 模拟失败、连拍同名递增后缀）。
- **照片池**：`data/image_pool/`（9 张托盘数据集照片，`data/` 已 gitignore）。
- **测试适配**：`test_agent_flow.py` MockVm 改区域感知（`region` 由 MockRobotClient
  按移动目标 y 翻转，贴近真机"区域由拍照位决定"语义）。

### Phase B：固定偏移校核

- **`transform/coordinate.py`**：补偿升级为四分量（dx/dy/dz/dr），dz 叠加工作高度、
  dr 叠加目标 Rz；`set_offset` 热更新。
- **`config.py`**：新增 `COMPENSATION_DZ/DR`。
- **新增 `calibration/offset.py`**：
  - `CalibrationStore`：样本（`data/calibration/samples.json`）与生效偏移
    （`offset.json`，存在时优先于 .env 手动值）持久化。
  - `CalibrationService`：`start_pick_check`（上半）/`start_place_check`（下半）→
    识别 → 移动到理论位 → `save_sample`（当前位姿 vs 理论位，dr 归一化 ±180°）→
    `compute_offset`（平均）→ `apply_offset`（写文件 + 热更新）。
  - 注意：`@logged` 仅支持 async 方法，同步方法（delete_sample/apply_offset）不能用。

### Phase C：Web 校核页

- **`gui/routes.py`**：`/api/zones`（列表/保存当前位置/移动过去，复用 WaypointManager）、
  `/api/calibration/*`（detect/check_start/sample/samples/offset/apply）。
- **前端**：新增 `CalibrationView.vue`（拍照区卡片 + 6 色识别测试 + 校核流程 +
  样本表格/删野点 + 应用偏移），路由 `/calibration`，导航与 zh/en 词条同步。

### Phase D：测试与文档

- 新增 `tests/agent/test_vm_protocol.py`（13 条：多点/零结果/ERROR 弱匹配/回显不一致/
  畸形报文/CAPTURE 弱解析/工厂）。
- 新增 `tests/agent/test_calibration.py`（18 条：角度归一化/存储往返/dz·dr 解算/
  校核流程/平均与删除/offset.json 优先级）。
- 新增 `tests/agent/test_vm_client.py`（5 条：VmClient↔冒烟服务端全链路）。
- `tools/vm_smoke_server/tests`：+4 条 CAPTURE 测试。
- 修复预存失败：`test_core_modules.py` 的 `ai_max_tokens` 断言 7000 → 5000
  （main 上即失败，迁移 LM Studio 时默认值已改、断言未同步）。
- 文档：协议文档第 8 节"待确认"→"已确认"（角度约定/CAPTURE 细节/V3 方向）+ V2.1 记录；
  `design/03-vision.md`、`09-transform.md` 演进头注；冒烟服务端 README 补 CAPTURE；
  AGENTS.md 写入"面向对象范式（强制）"与"修改不得破坏已有业务逻辑"约束、待完成项刷新。

## 角度约定（用户确认）

图像坐标系：照片长边水平方向为 0°，**顺时针为正、逆时针为负**。正常情况下相机不旋转，
角度只需匹配。真机联调时验证 dr 符号。

## 测试结果

- 全量：`uv run pytest tests/ tools/` —— **189 passed, 2 skipped**。
- ruff：`src/ tests/` 全过；`tools/vm_tcp_test` 有 3 个预存错误（重构带入，非本次范围）。

## 遗留 / 下一步

- VM 协议 V3（带机器人位姿、返回世界坐标）：视觉侧未定稿，落地时加 `VmProtocolV3`。
- 校核页上机走完整流程（含 dr 符号验证）。
- 任务一/任务二任务卡点位已拆分（用户确认不共用）：任务一用新点位 `scene_obs`，
  任务二卡保留 `task_card_obs`；旧 waypoints.json 无 `scene_obs` 时任务一回退 go_home，
  在校核页"保存当前位置"示教后即正常。
- 3 点采样建图（CAPTURE_POSITIONS=3）端到端验证。
