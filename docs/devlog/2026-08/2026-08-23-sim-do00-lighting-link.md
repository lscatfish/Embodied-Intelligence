# 仿真 DO_00 协议命令联动渲染光影切档（issue #763）

日期：2026-08-23。语义裁决：issue #763 body「裁决/方案方向」+ 评论「启动初值冲突裁决」
（协议为源、渲染为果；启动以协议状态为准一次性对齐；反向不打通）。

## 修改文件

- `src/simulator/world/entities.py` — `ToolHead.light_on` 默认值 False → **True**
- `src/simulator/world/world.py` — `reset_to_default` 灯态跟随 `fresh.toolhead.light_on`（原硬编码 False）
- `src/simulator/net/robot_server.py` — `SimRobotTcpServer.__init__` 新增可选参数 `on_light_change: Callable[[bool], None] | None = None`；LIGHT_ON/LIGHT_OFF 处理器写 `world.toolhead.light_on` 后经 `_notify_light_change` 回调
- `src/simulator/runner.py` — 新增模块级纯函数 `align_lighting_with_light_on(preset, light_on)`（启动一次性对齐）；`run_sim` 构造渲染器前对 `load_lighting_preset()` 初值做对齐、构造 `SimRobotTcpServer` 时注入 `on_light_change` 闭包（对 CAPTURE + 面板预览两个渲染器同步 `set_lighting`）
- 测试：`tests/simulator/test_robot_server.py`、`tests/simulator/test_sim_cli.py`、`tests/simulator/test_panel_lighting.py` 增补用例
- 文档：`docs/design/12-simulator-realistic-rendering.md` §3.4/§7、`src/simulator/AGENTS.md`、本 devlog

## 新增/变更的功能点

1. **协议联动（协议为源、渲染为果）**：TCP `LIGHT_ON`/`LIGHT_OFF` 在写灯态后回调
   runner 闭包，对两个渲染器同步切 `default`/`lights_off`；渲染器不进 net 层
   （同 motion_executor 注入先例 #481），缺省不注入回调时协议行为与迁移前完全一致
   （既有测试零改动）。
2. **启动一次性对齐**（owner 裁决）：`load_lighting_preset()` 后、构造渲染器前按
   `world.toolhead.light_on` 校正——灯关 → 强制 `lights_off`（忽略 yaml）；灯开 +
   yaml 初值 `lights_off`（矛盾态）→ 强制 `default`；其余尊重 yaml（dim 保留）。
   校正逻辑收在 `align_lighting_with_light_on` 纯函数（单测直测）。
3. **`light_on` 默认初值改 True**（偏离施工白名单，见下）：issue 裁决明文
   「light_on 初值 = true（默认）」与代码现状 `False` 冲突，按「以 issue 为准」
   改默认值——不改则默认启动被对齐成 `lights_off` 全暗，破坏「好识别默认场景」
   红线且既有 runner 光影接线测试（load_lighting_preset → dim）必红。
   `reset_to_default` 相应改为跟随 fresh（reset = 回默认世界状态，默认灯开）。
4. **反向不打通**：`/api/render/lighting`、面板下拉、`set_lighting` 均不动 `light_on`
   （dim 档无协议对应物）；新增面板测试断言切档不回写灯态。
5. 注入路径同样联动：回调闭包引用最终生效的两个渲染器实例（capture_renderer/
   panel_renderer 注入或缺省构造均可）；注入替身未覆盖 `set_lighting` 时走
   SceneRenderer 基类空操作（FakeJpegRenderer 注入的既有测试不受影响）。

## 偏离清单

- 施工白名单外动了 `src/simulator/world/entities.py` 与 `src/simulator/world/world.py`
  （reset 灯态一行）：理由见上第 3 点，issue 裁决「light_on 初值 = true（默认）」
  是施工语义的一部分，与代码现状冲突时以 issue 为准。其余改动均在白名单内
  （robot_server.py、runner.py、三个测试文件、三处文档）。

## 测试结果

- `uv run ruff check src/ tests/` 通过。
- 新增用例 5 个全绿：
  - `test_robot_server.py::test_light_on_off_notifies_injected_callback`（回调序列 [True, False, True] + 灯态翻转 + 协议应答恒 OK）
  - `test_sim_cli.py::test_align_lighting_with_light_on_startup_states`（三态 + 灯关覆盖 dim + 灯开保 default）
  - `test_sim_cli.py::test_default_world_light_on_initial_state`（默认灯开）
  - `test_sim_cli.py::test_run_sim_do00_light_commands_link_renderers`（矛盾态启动对齐 + TCP LIGHT_OFF/LIGHT_ON → 两渲染器同步切档）
  - `test_panel_lighting.py::test_post_lighting_does_not_touch_light_on`（反向不打通）
- 全量 `uv run pytest tests/ -q` 通过（详见交付报告）。

## 遗留问题 / 下一步

- 面板 reset（`POST /api/reset`）把灯态回默认开但不接渲染联动（本票范围外，
  web 层不在白名单）：reset 前若曾 LIGHT_OFF，reset 后状态栏「开」与画面
  lights_off 短暂不一致，下一次 LIGHT_ON/OFF 命令即自愈；已在设计文档 §3.4
  记为已知边界。
- 仿真侧无 LIGHT_ON/OFF 的面板按钮（协议命令是唯一开关入口，与真机一致）；
  如需面板手动控灯应走 TCP 命令，待需求再立项。

## 打回修复记录（双轴评审通过后两小项）

- S2：`tests/simulator/test_panel_app.py::test_reset_restores_default_layout_in_place`
  灯态搅乱值 True → False（默认已开，关灯才是搅乱），reset 后显式断言回 True——
  恢复「reset 恢复灯态」维度覆盖。
- S3：`tests/simulator/test_robot_server.py::test_light_on_off_notifies_injected_callback`
  回调记录改 (参数, 调用时世界灯态) 二元组并断言逐次相等——锁「先写 light_on
  后回调」顺序（回调挪到写入之前则测试必红）。
- 验证：`uv run pytest tests/simulator/test_panel_app.py tests/simulator/test_robot_server.py -q`
  34 passed；`uv run ruff check tests/` 通过。
