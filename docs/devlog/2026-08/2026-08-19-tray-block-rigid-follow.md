# 2026-08-19 issue #549：托盘移动/旋转时其上方块钢体随动（摩擦力简化等效）

分支 `feat/tray-block-rigid-follow`（基线 sim），7 个功能提交 + 本日志。前置 #503（托盘拖拽/整板旋转/围栏钳制）与 #485/#507 已在主线。

## 修改文件

- `src/simulator/world/world.py`：新增常量 `TRAY_RIDE_Z_TOL = 5e-3`（骑板方块「底面贴板面」判定的 z 容差——方块静置板面时 z 精确等于 `Plate.thickness`，容差只吸收引擎 ~1e-5 级浮点/沉降噪声；注释如实表述板面/台面判别边界仅差 `plate.thickness = 6mm`，5e-3 距台面只留 1mm 裕度，改厚度或调大容差时须防误收台面方块）与 `SimWorld.set_tray_pose(x, y, yaw)`（托盘位姿写入 + 骑板方块钢体随动，见功能点）；`rotate_yaw` 的 `tray` 分支改调 `set_tray_pose`（docstring 同步随动语义，板体保持直立无俯仰/翻滚）。
- `src/simulator/web/app.py`：`POST /api/tray/move` 端点改调 `world.set_tray_pose`（落点钳制逻辑不动，随动判定/变换/状态重判全部收敛在 `set_tray_pose` 内部）。
- `src/simulator/web/static/panel_logic.js`：新增纯函数 `trayRiderOffsets(view)`（骑板判定前端镜像，见功能点）。
- `src/simulator/web/static/app.js`：pointerdown 托盘分支用 `trayRiderOffsets` 记录按下时骑板方块相对托盘中心的基系偏移；pointermove 拖托盘时对每个骑板方块 mesh 按偏移相对托盘中心摆绝对位置（z 保持、拖拽只平移不改 yaw），与工作台拖拽 `rel.blocks` 摆绝对位置同款模式（issue #441 不累计增量）。
- `tests/simulator/test_world_ops.py`：重写托盘整板旋转测试为随动语义（骑板方块相对托盘中心向量随 Δyaw 转动、yaw 同步增加、底面贴板面、落槽状态保持、台面方块不动）；新增翻倒方块用例（引擎 `set_pose` 摆躺倒姿态，断言姿态 = Rz(45°)⊗原四元数、中心绕托盘中心转动、不被扶正）；新增 `set_tray_pose` 纯平移用例（骑板方块同向量平移、yaw 不变、z 贴板面、落槽状态重判正确）。
- `tests/simulator/test_panel_app.py`：`test_move_tray` 增补随动断言——放方块到板面（落槽）后拖托盘，响应视图里骑板方块 x/y 同增量平移、yaw 不变，台面方块不动。
- `tests/simulator/panel_js/panel_logic.test.mjs`：`trayRiderOffsets` 用例 7 例（直立/躺倒/台面/gripped/板外/带 yaw 旋转偏移/容差分叉带锁定 (3e-3, 5e-3]）。
- `src/simulator/AGENTS.md`：姿态人工干预约定行 `rotate_yaw` 语义改为随动（托盘整板刚性旋转/移动时板上接触方块钢体随动，翻倒方块保持翻倒姿态、持有中不随动）；world.py 文件地图补 `set_tray_pose`；「Web 面板前端纯逻辑（node）」测试清单补 `trayRiderOffsets` 与单测条目。

## 新增/变更功能点

1. **语义（摩擦力简化等效）**：托盘移动（拖拽）/旋转（±5°/±45° 步进）时，与托盘上表面接触的方块钢体随动（相对托盘中心位姿不变）。接触口径三条：① 非吸盘持有（`state is not GRIPPED`）；② 中心在托盘板矩形内（复用 `_rest_z_for_xy` 判定，禁止复制几何判定代码）；③ 底面贴板面 `abs(z − plate.thickness) ≤ TRAY_RIDE_Z_TOL`。翻倒方块保持翻倒姿态（禁止扶正）；持有中方块不随动；旋转原子到位无动画。
2. **实现（后端单一实现）**：`set_tray_pose` 为唯一实现，两处写入点收敛——`rotate_yaw` 的 tray 分支与 `web/app.py` 的 `/api/tray/move` 端点。流程：按**旧位姿**收集骑板方块并缓存引擎 3D 位姿（含翻倒姿态）→ 写托盘位姿并 `_sync_plate_to_engine` 镜像板体 → 逐骑板方块把相对托盘旧中心向量绕 Δyaw 旋转叠到新中心（工作台局部系 ↔ 基系纯 yaw 变换），姿态四元数左乘 Rz(Δyaw)，**z 保持引擎原值**（翻倒姿态不丢）→ `refresh_block` 刷新缓存并按 `tray.slot_at` 重判 IN_SLOT/ON_TABLE。托盘位姿变化只发生在工作台局部系内、不改变「局部系 ↔ 基系」变换，故只 `_sync_plate_to_engine`，**不需要** `sync_entities_to_engine()` 整体重镜像与围栏同步（围栏只随工作台）。从引擎读权威 3D 位姿做平面刚体变换写回，符合 ADR 0019「实体 = 引擎刚体的视图」——不是从缓存 x/y/yaw/z 投影重镜像（翻倒姿态会丢）。
3. **前端拖拽预览随动（无平行世界模型）**：`trayRiderOffsets(view)` 纯函数镜像服务端骑板三条件（`state !== "gripped"` + 板矩形内（托盘基系朝向 = `tray.yaw + workbench.yaw`，与后端 `table_yaw_to_base` 同语义，直接相加不重算旋转数学）+ 中心 z 贴板面 `|pose3d.z − (plate_thickness + block_edge/2)| ≤ 5e-3`），几何尺寸一律读 `view.geometry` 单一事实源；返回各骑板方块相对托盘中心的基系偏移。拖拽期间前端只做即时预览，**服务端在松手提交时做权威随动**，无平行世界模型。

## 测试结果

- `uv run pytest tests/simulator/`：259 passed，全绿。
- `uv run ruff check src/ tests/`：全过。
- `node --test tests/simulator/panel_js/*.test.mjs`：45 passed（含 `trayRiderOffsets` 7 例新增）。

## 遗留问题 / 下一步

- 旋转过程动画未做（目前原子到位无动画）——如需托盘旋转拖拽式动画，另开 issue。
- 前端容差字面量 `5e-3` 镜像后端 `world.py TRAY_RIDE_Z_TOL=5e-3`（两侧注释互相引用），未经 geometry 面板透出——后端是服务端权威，前端只做预览，口径分叉已由边界测试锁定，但若未来想彻底单一化可从 `panel_view` geometry 透出。
