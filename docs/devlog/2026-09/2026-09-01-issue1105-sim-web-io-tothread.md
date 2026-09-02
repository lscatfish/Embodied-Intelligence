# 仿真 Web 布局存档/工具头配置端点磁盘 I/O 下放线程池（issue #1105）

## 背景

全仓静态扫描票 #1105 指出：`web/routes/mount.py` 与 `web/routes/layouts.py` 六个
async handler 在事件循环内同步磁盘 I/O，未按同目录 render.py 先例 `asyncio.to_thread`
下放，违反根 AGENTS.md「禁止在事件循环中调用阻塞 I/O」。复查判定真问题
（ready-for-agent）。

历史核实（与 issue 陈述一致）：`git show f2bac1a2^:src/simulator/web/app.py` 证实
#868 拆分前这些 handler 就是同步 I/O（同文件 L498 `render_jpeg` 已 to_thread）；
render.py 的 to_thread 纪律是 #923/#961 后补（commit c13e46b9），mount/layouts 是历史
遗留漏网，非回归。runner 启动恢复 last 布局在「服务拉起前」同步执行，非事件循环内，
维持现状不动。

## 修复（比 issue 建议修正一点：引擎读写不进线程池）

issue 建议把 `ctx.layout_store.save/apply` 整包包进 `asyncio.to_thread`。**修正**：
`save` 内含 `snapshot`（引擎读 `block_pose`）、`apply` 内含 `world.apply_layout`
（引擎写 + step 沉降）——整包进线程池会破坏 scene.py 既定纪律「世界/引擎变更留在
事件循环的 `scene_write_window` 内」（引擎虽带内部锁线程安全，但按仓库 idiom 引擎
读写不上线程池）。故只把**纯文件 I/O** 下放线程池：

- `save_layout`：`snapshot`（引擎读，保证读取原子）留事件循环；落盘拆出
  `LayoutStore.write_snapshot(name, data)`（新增公开方法，save 的 I/O 段）to_thread。
- `load_layout`：`list_layouts`（404 预检）/`load_data`（读盘，可能数 MB 卡片图片）/
  `write_last` to_thread；`world.apply_layout`（引擎重摆）留事件循环的
  `scene_write_window` 内。
- `get_layouts` / `delete_layout`：纯文件 I/O（列表扫描/read_last/delete）to_thread。
- `mount.py` `save_mount` / `reload_mount`：`current_mount` 在事件循环侧求值（纯字段
  读取），`save_toolhead_mount` / `load_toolhead_mount`（simulator.yaml 读改写）to_thread。

`LayoutStore` 其余接口与语义零变化：`save(world, name)` 行为不变（命名校验 → 快照 →
落盘），runner 启动恢复 last、单测直接调用均同步消费。HTTP 契约零变化：
`asyncio.to_thread` 原样 re-raise，`SimulatorError` → ok:false / 404 / 409 语义不变。
模块 docstring 补「磁盘 I/O 一律 to_thread 下放」纪律，对齐 render.py 防再遗漏。

## 测试结果

- 新增事件循环红线测试 4 条（对齐 test_panel_optix_profile 手法，`get_running_loop`
  断言线程身份）：save/reload 的写盘/读盘在工作线程（off-loop）；save 的
  `write_snapshot` off-loop + `snapshot` on-loop；load 的 `load_data`/`write_last`
  off-loop + `apply_layout` on-loop；get/delete off-loop。on-loop 断言把「引擎读写
  留事件循环」这个修正点锁成回归红线。
- 核心影响面（test_panel_mount / test_panel_layouts / test_layout_store）：51 passed。
- 扩展影响面（test_sim_cli / test_panel_app / test_panel_ux / test_panel_distortion /
  test_panel_optix_profile）：85 passed。
- ruff check / format 干净。

## 遗留

- 同名并发 save 的写盘在线程池可能交错（旧事件循环串行语义丢失）。面板单人操作、
  写盘毫秒级、且这些路由本就容忍 precheck→op 的 TOCTOU（#1098 单列），按仓库
  「不过度设计」原则不为此加锁；评审若要求可给 LayoutStore 加一把单锁。
