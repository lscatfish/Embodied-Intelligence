# 仿真器拟真渲染 PR-3：材质系统管线接线（#752 / #742）

日期：2026-08-23。分支 `feat/sim-materials-pr3`（基于 sim e8e613fd）。施工计划见
issue #752 评论「PR-3 材质系统——施工计划」。分工纪律：**管线接线由子代理完成，
材质参数/方块侧面色值为占位值，观感调校由主会话对照 `data/benchmark_photos/degamma/`
参照图定**（#752 既定口径）。

## 修改文件

| 文件 | 变更 |
| --- | --- |
| `simulator_materials/{painted_steel,white_paper,reflective,tray_default}.json` | 新建：四档材质档案（glTF metallic-roughness：name/label/baseColor/metalness/roughness/clearcoat/clearcoatRoughness） |
| `src/simulator/web/static/scene/materials.js` | 新建：档案消费模块（校验 parseProfile / 工厂 materialFromProfile / surface 白名单 SURFACES / 静态路由 fetchProfile+缓存 / applyMaterials）。刻意不 import three（THREE 依赖注入），node 可直接单测 |
| `src/simulator/web/static/scene/entities.js` | 方块侧面白化：`BLOCK_SIDE_COLOR` 0x646464 → 0xf0f0f0（占位），注释同步（翻倒可见 + 保持翻倒不可检测语义 #503） |
| `src/simulator/web/static/scene/index.js` | renderCapture 应用 `payload.materials`（出图页宿主；fetch 静态路由档案换材质） |
| `src/simulator/config/mount.py` | `_KNOWN_SECTIONS` 加 `materials`；`MATERIAL_SURFACES`（surface 白名单，服务端单一来源）/ `DEFAULT_MATERIALS` 常量；`load_materials()`（镜像 load_lighting_preset 口径） |
| `src/simulator/render/renderer.py` | SceneRenderer 抽象加 `materials` property（默认 None）+ `set_materials`（默认空操作），镜像 lighting 两成员 |
| `src/simulator/render/webgl/renderer.py` | WebGLRenderer 覆盖二者（构造参数 `materials`、实例属性、set_materials），render_jpeg 放进 CapturePayload |
| `src/simulator/render/webgl/protocol.py` | `CapturePayload` 加 `materials: dict[str, str] \| None = None` 字段 |
| `src/simulator/runner.py` | `load_materials()` 取启动初值，注入两个 WebGLRenderer（镜像 lighting 接线） |
| `src/simulator/web/app.py` | GET `/api/materials`（available 扫档案目录 + active 渲染器属性）、POST `/api/materials/activate`（双渲染器同步 set_materials；缺字段/非字符串/未知 surface/档案不在目录 422）、视图载荷附加 `materials` 字段、静态挂载 `simulator_materials/` → `/materials/`（目录缺失抛 SimulatorError）、文件头 API 清单与材质段落 |
| `src/simulator/web/static/index.html` | 「表面材质」区：桌面材质下拉 `#materialSelect`（托盘单档不出下拉） |
| `src/simulator/web/static/panel_logic.js` | 材质纯逻辑：`materialOptions`（[{name,label}]→选项，缺 label 回落档名）、`materialRequest`（激活载荷） |
| `src/simulator/web/static/app.js` | 材质接线：初始化 GET /api/materials + 逐档 fetchProfile 组装下拉、change → POST activate → applyMaterials 即时生效、轮询视图载荷 `materials` 字段同步（镜像 lighting 链路） |
| `AGENTS.md` / `src/simulator/AGENTS.md` | 速查表加 `simulator_materials/` 行；simulator 文件地图/一键启动/API/测试段同步 |
| `tests/simulator/panel_js/materials.test.mjs` | 新建：materials.js 纯逻辑 + panel_logic 材质部分（16 用例） |
| `tests/simulator/test_mount_config.py` | 增补 load_materials 9 用例（缺省默认/合法/部分回落/容忍他节/未知 surface/非字符串/空串/非映射/未知档案名放行） |
| `tests/simulator/test_panel_materials.py` | 新建：GET 清单、静态路由、POST 激活（双渲染器同步 + tray_board 机制 + 单渲染器）、三种 422、视图载荷跟随（12 用例） |
| `tests/simulator/render/webgl/test_protocol.py` | CapturePayload.materials 序列化断言 |
| `tests/simulator/render/webgl/test_webgl_renderer.py` | 材质激活进入出图链路（真实 headless Edge：切换后出图成功、世界状态不变、不断言观感） |
| `tests/simulator/render_testkit.py` | 加 `MaterialsRecordingRenderer` 替身（镜像 LightingRecordingRenderer）；FakeJpegRenderer 经基类默认成员天然满足抽象契约，无需补 |
| `tests/simulator/test_sim_cli.py` | 现有 SpyingRenderer 兼容 materials 构造参数；新增 runner 材质接线断言（启动初值 + GET/静态路由/POST 同步/双 422） |
| `tests/simulator/test_panel_app.py` | 视图载荷精确相等断言 pop 新增的 `materials` 字段（接口演进跟随） |

## 新增/变更的功能点

- **材质档案唯一数据源**：`simulator_materials/*.json` 入库；JS 经 `/materials/` 静态路由
  按需 fetch + 缓存（`scene/materials.js`），Python 只存 `{surface: 档案名}` 不复制参数；
- **启动初值**：`simulator.yaml` `materials:` 节（缺省 table=painted_steel、
  tray_board=tray_default）→ runner 注入两个渲染器；面板切换不写回 yaml（同 lighting）；
- **运行时切换双通道**：面板下拉（change → POST → applyMaterials 即时生效 + 轮询跟随）
  与 REST API（`POST /api/materials/activate`，面向 Agent 回归脚本）；CAPTURE 出图经
  CapturePayload.materials 在下次渲染时生效；
- **不兜底**：未知 surface / 档案 404 / 档案缺键 / 参数越界（[0,1]）一律抛错；
  档案目录缺失（仓库损坏）create_panel_app 直接抛 SimulatorError；
- **方块侧面白化**（固定改色非切换）：0xf0f0f0 占位，白色 S=0 保持「翻倒方块检测不到」。

## 偏离计划说明

- 计划 D 节写「app.py 341 行附近构造两个渲染器传入」——实际 lighting 接线先例在
  `runner.py`（run_sim 构造 WebGLRenderer 处），按「镜像 lighting 接线」为准绳落在
  runner.py，app.py 只负责 API/视图载荷/静态挂载；
- 桌面下拉显示 available 全量（含 tray_default 共 4 项，计划文案「三档」）：档案
  schema 无 surface 归属字段、目录是唯一数据源，per-surface 过滤无数据源支撑，
  硬编码排除属第二份清单（违反纪律）。评审如需收窄，给档案加归属字段即可。

## 测试结果

- `uv run pytest tests/ -v`：全量通过（本机含真实 headless Edge 的 webgl 语义测试，
  `test_materials_activation_flows_into_capture` 真跑非 skip）；
- `uv run ruff check src/ tests/`：通过；
- `node --test tests/simulator/panel_js/`：16 用例全过（materials.test.mjs）+ 既有
  lighting/scene_math 等回归全过。

## 遗留问题（主会话调参项，非本 PR 收口）

- **材质参数全部为占位值**：painted_steel=现桌面值（0x808080/0.65/0.0）、white_paper
  （0xf5f5f5/0.9）、reflective（0x808080/0.15）、tray_default=现托盘板值（0x786e64/
  0.8）；主会话对照 `data/benchmark_photos/degamma/` 参照图调校（设计文档 §4.3）；
- **方块侧面色 0xf0f0f0 为占位**：主会话定终值（白/浅灰哑光）；
- available 无 per-surface 归属（见偏离说明），如需「桌面下拉只有桌面三档」给档案
  schema 加 surface 归属字段后服务端过滤即可。
