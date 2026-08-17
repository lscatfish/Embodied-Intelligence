# 2026-08-17 issue #456：修复吸盘形状和相机位置（仿真器工具头安装几何参数化）

## 背景

issue #456 报告仿真面板"吸盘下面一个方块、上方一个尖东西、相机看不见"。核查结论：
Python 世界模型方向自洽，问题在 three.js 面板——法兰朝下姿态 `(0,1,0,0)`（R=diag(1,-1,-1)）
下局部 −Z 实为基系上方，吸盘柱被画到法兰上方、相机盒落到下方，且相机偏移默认全 0
与法兰盘重合。经 grill-with-docs 四轮拷问扩展为"工具头安装几何全真模拟"（ADR 0018）。

## 修改文件

- `src/simulator/mount.py`（新增）：`ToolheadMount` 值类型 + `load_toolhead_mount()`（仓库根
  `simulator.yaml`，缺失取内置默认，未知键/非法 YAML 抛 SimulatorError）
- `src/simulator/spring.py`：位姿感知重构——安装点下垂 `mount_drop`、轴向小倾角
  (tilt_sx, tilt_sy)；`contact()` 签名改 `(flange: RobotPose, surface_z)`，`SpringContact.tip_z`
  改 `tip` 三元组；压缩沿倾斜轴解算；新增 `tip_rest/mount_point/axis_base/axis_local/
  mount_point_local`；吸嘴唇边直径 9mm 常量（SUCTION_TIP_DIAMETER/RADIUS）
- `src/simulator/entities.py`：ToolHead 相机偏移字段 `camera_to_suction_dx/dy` →
  五参数 `camera_dx/dy/dz/rx/ry`（语义改为相对法兰中心；dx 默认 0.10 占位待实测）
- `src/simulator/camera.py`：外参五参数——光心 = 法兰 + R_flange·(dx,dy,dz)（不含倾角），
  姿态 = 法兰 ∘ 光轴倾角（robot_protocol 四元数原语合成）
- `src/simulator/world.py`：`GRIP_RADIUS` 退役；吸附判定改"吸嘴投影圆完全落入方块顶面"
  （块局部系含 yaw，参考点 = 接触解算后的吸嘴尖，粗筛+精判两段）；跟随偏移参考点改
  无压缩吸嘴尖；快照 toolhead 改报 camera/suction 安装几何
- `src/simulator/layout.py` / `runner.py` / `cli.py`：mount 参数接线（cli 启动时加载
  simulator.yaml 并打印摘要）
- `src/simulator/web/static/app.js`：工具头重画——吸盘柱/吸嘴由快照几何（安装点+轴×长度）
  驱动画在局部 +Z 侧（朝下），相机盒按安装偏移摆放；方向约定落注释
- `simulator.yaml`（新增，入库）：安装参数模板（带注释）
- `pyproject.toml` / `uv.lock`：新增 pyyaml 依赖
- 测试：`tests_simulator/test_mount_config.py`（新增）；`test_world_model.py`（弹簧位姿化 +
  投影圆判定边界/方块 yaw/倾斜吸盘用例）；`test_renderer.py`（默认偏移下手算更新 + dz +
  光轴倾角用例）；`test_panel_app.py`（方向约定静态断言）；`test_sim_cli.py`（mount 转发）；
  `test_vision_server.py` / `test_e2e_assembly.py`（观察位改"相机正对目标"：法兰 X 预偏
  −CAMERA_DX_DEFAULT；e2e 标定网格以光心为中心；vision_server 拍照 z 0.4→0.35 避工作半径越界）
- 文档：ADR 0018（新增）、CONTEXT.md（吸嘴尖/吸嘴投影圆/相机安装偏移/吸盘安装几何/
  仿真器安装参数文件 5 条术语）、根 AGENTS.md 速查表、simulator/AGENTS.md、simulator/README.md

## 新增/变更功能点

1. 面板工具头方向修复：吸盘朝下、相机盒与法兰错开可见（默认 dx=0.10 占位）。
2. 相机安装五参数（dx/dy/dz + 光轴倾角 rx/ry）与吸盘安装三参数（下垂/倾角/静止长度）
   全部可经 `simulator.yaml` 长期调节；倾斜解算（弹簧沿倾斜轴、相机完整外参）落在服务端。
3. 吸附判定严格化：投影圆（直径 9mm）完全落块面才吸附，压边拒吸；带倾角时参考点为
   倾斜后吸嘴尖。
4. 上报坐标不变：GETPOSE 仍报法兰（真机 Lua 同口径），吸嘴尖/光心各由安装几何推算。

## 测试结果

- `uv run pytest tests_simulator/`：87 passed（含新增 mount/倾斜/投影圆边界/面板断言用例）
- `uv run pytest tests/`：1418 passed；`tests/speech`：112 passed, 2 skipped
- `uv run ruff check src/simulator/ tests_simulator/`：通过；ruff format：24 files already formatted

## 遗留问题 / 下一步

- 相机默认 dx=0.10 为占位值，待真机实测后回填 simulator.yaml（真机 .env 的
  CAMERA_TO_SUCTION_DX/DY 是否对齐另议，ADR 0018 明确本票不动真机配置）。
- 面板内滑块实时调参未做（本轮 YAML 优先，可作后续增强）。
- 相机 rz、椭圆投影近似、波纹唇边造型不做（范围外）。

## code-review 回合（两轴子代理审查后修复）

- Standards：spring.contact 复用 tip_rest（去重复）；world.grip 提取 `_xy_within_square`
  包含判定并复用候选 contact（不再重复解算）；测试改从 simulator.spring 直接 import
  SUCTION_REST_LENGTH。
- Spec：快照 `suction.reach` 标量改为 `suction.tip_base`（服务端解算的当前吸嘴尖，
  持有时按被吸方块顶面接触解算，与渲染器/判定同口径），面板被吸方块高度改用它——
  倾斜安装下面板/判定/跟随三处口径统一；mount 显式拒绝 YAML 布尔值；MOUNT_CONFIG_PATH
  从 CWD 相对改为锚定仓库根（`Path(__file__).parents[2]`）。
- 记录未改动项：pyyaml 新依赖（simulator.yaml 解析所需，spec 范围外但必要）；CLI 启动
  回显安装参数摘要（无害的未请求输出，保留便于现场确认配置生效）。
