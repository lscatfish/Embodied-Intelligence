# 2026-08-28 #961 OptiX 档位运行时切换与 full_resolution 改名（#947 PR-C）

Part of #947（施工顺序 #960 → #955 → #961 的最后一环）。PR 基于最新 sim
（含 #969 OptiX 卡纹理），worktree `feat/issue-961-full-resolution-auto`。

## 落地内容

### 档名定稿（破坏性，v1.0.0 schema 收口期）

- `reference` → `full_resolution`（3072×2048、16 spp、无 NIS，auto 首选默认档），
  旧名直接删除不保留别名：`native/simulator_optix/profiles.py` 四档表改名 +
  `get_profile("reference")` ValueError 测试；`config/mount.py` `OPTIX_PROFILES`
  同步、`DEFAULT_OPTIX_PROFILE = "full_resolution"`、`load_render_config` 对旧名
  明确报未知档；simulator.yaml `render.optix.profile: full_resolution` + 四档
  注释（含性能口径 mean ≤200ms / P95 ≤220ms）。
- **`DEFAULT_RENDER_BACKEND` 保持 `webgl`**：票面规定只在本票所有闸（含真实
  sm_120 + 真实 AI 服务的任务一三连读卡人工业务闸）通过后的最终 commit 才切
  `auto`，本 PR 不含该 commit。

### 配置写回

- `save_render_optix_profile(profile, path)`：先过同一白名单再落盘（不出现
  「能写进文件却读不回来」的值），ruamel round-trip 只写
  `render.optix.profile` 一键、保留注释/backend/webgl/其他节。

### 选择结果冻结值对象

- `selection.py` 新增 `RendererSelection(backend, renderer, profile)`（frozen
  slots）：auto 降级后的真后端身份 + OptiX 档名——面板档位服务的身份真源；
  WebGL 的 profile 恒 None（不伪装）。

### CaptureService 帧边界替换

- 帧锁 `_renderer_lock`（RLock）序列化同一 service 的 adapter 调用（快照构造
  锁外）；`replace_renderer(candidate)`：锁外 prepare 候选（旧 renderer 全程
  服务）→ 帧锁内确认未关闭后原子交换 → 锁外 close 旧实例；prepare 失败只关
  候选原错抛出；`close()` service 层幂等（closed 标志，renderer 单次关闭），
  close 后 render/replace 拒绝（不复活）。行为变化：close 幂等从「逐次委托
  renderer」上移到 service 层，`test_renderer.py` 相应断言迁移。

### OptixProfileService（新增 render/optix/profile_service.py）

- 面板「OptiX 渲染档」唯一业务入口（view/apply/save/reload）；backend 非
  optix 或选择未完成 → available=False、操作抛 SimulatorError（路由 409）。
- **对票面签名的最小偏离**：构造注入 `capture_provider`/`selection_provider`
  回调而非直接 `CaptureService`/`RendererSelection`——runner 组合根（panel
  app）构造在 CAPTURE selection 完成之前（ADR 0025 决策 3 启动顺序：WebGL
  probe 依赖面板页可达），直接注入会引入半初始化 service 或要求重排启动顺序；
  provider 返回 None = 启动未完成/注入替身路径（视为不可用）。测试同样以
  lambda 注入，I/O 边界全部可替换不变。
- 切换锁 `threading.Lock` 非阻塞取得（`@contextmanager` 守卫），在途并发
  apply/save/reload 全拒；apply 同档 no-op；saved 每次从 load_render_config
  重读；reload 走与 apply 相同的私有切换路径（失败 active 保持）。
- 本模块不 import native（工厂懒导入/注入），`web/app.py` 组合根可安全 import
  构造 unavailable 服务（`render/optix/__init__.py` docstring 已注明例外）。

### runner 装配

- 消费 `selection.renderer` 构造 CAPTURE；选择结果与 capture 服务经
  `capture_binding` 槽 + provider 回调晚绑给 OptixProfileService（注入
  panel）；注入替身路径无选择结果 → 面板档位控件恒 unavailable（无 None
  分支散落 routes/UI）；finally 只由 CaptureService.close() 关当前 renderer
  （被替换旧实例由 replace 当场关闭，不双关）。

### REST + 前端

- `PanelContext.optix_profiles` 字段 + `create_panel_app(optix_profiles=)` 缺省
  自建 unavailable 服务；`routes/render.py` 四端点（GET/apply/save/reload），
  阻塞段全部 `asyncio.to_thread`（native 构造/prepare/close 不进事件循环），
  未知档 422、非 OptiX/切换中 409；失败后 GET 可见旧 active 与真实 saved。
- index.html「OptiX 渲染档」区（select + 应用/保存/重置）；panel_logic.js 纯
  函数 `OPTIX_PROFILE_LABELS`/`optixProfileOptions`/`optixProfileRequest`/
  `flattenOptixProfileResponse`（选项集合由服务端 profiles 字段传入，面板不
  硬编码第二份清单；full_resolution 固定「全分辨率」）；render_controls.js
  控制器（独立按操作回读，不进 10Hz panel view；切换期间禁用全部控件；成功
  回显 active/saved，失败 GET 权威状态）。

### 闸门

- `test_optix_gpu.py` 四档性能矩阵（full_resolution 不再只记录），统一红线
  mean ≤200ms / P95 ≤220ms；纹理闸改名 full_resolution（稳态 + A/B 换图）。
- `benchmark.py` 四档全门控（gating 特例删除），P95 红线 200→220。
- 新测试：`test_panel_optix_profile.py`（20 用例：路由 422/409、候选先就绪
  再换入、同档 no-op、prepare 失败保留旧档、save 只写 active、reload 同路
  径、并发切档拒绝、close/replace 竞态不泄漏不复活、事件循环不被阻塞——
  factory 替身在 to_thread 工作线程断言无 running loop）；panel_js
  `optix_profile.test.mjs`（8 用例）。
- 更新：test_selection（RendererSelection 身份断言 + 缺省 full_resolution）、
  test_mount_config（新默认/reference 拒绝/写回 round-trip）、test_sim_cli
  （fake_select 返回类型 + optix wiring 面板 GET 断言 + 注入替身 unavailable）、
  native test_profiles（改名 + reference ValueError）。

## 施工中自纠的错误

- **死锁**：`_switch_guard` 初版直接返回 `threading.Lock` 做 `with` 上下文
  ——`with` 进入时再次 `acquire()`（Lock 非重入），同线程第二次获取死锁（测试
  挂起 220s 超时）；改 `@contextmanager` 手写 acquire/release。
- `view()` 在锁内调用导致 apply 成功响应 switching 恒 True——移到锁外。
- 注入路径的显式 `capture_service.prepare()` 被误删（选择路径/注入路径分叉）。

## 测试结果

- `ruff format` + `ruff check`（src/simulator、tests/simulator、native python、
  tools/optix_probe）：全绿。
- `node --test tests/simulator/panel_js/`：94 全过（含新增 8）。
- native gate（wheel dev47 重建后）：52 全过。
- `tests/simulator/` 全量：470 全过（含 GPU 闸；test_optix_gpu 四文件连续两次
  4/4——首跑一次矩阵失败为 dev47 wheel 首次加载的冷启动毛刺，复跑稳定全绿）。
- wheel：`embodied_simulator_optix-0.9.1.dev47`（vsdev uv build，纯 Python 档
  表改动，native 二进制增量未变）。

## 双轴评审与修复

双轴评审（spec：0 Blocker/1 Major/2 Minor；standards：0 Blocker/2 Major/4 Minor/
5 Note），全部采纳修复于同一 commit：

- **跨包对拍测试缺失（两轴 Major 重叠）**：mount.py 注释声称「跨包测试锁两表一致」
  但测试不存在——补 `test_optix_profiles_mirror_native_registry`
  （`pytest.importorskip("simulator_optix")` 守卫，锁 OPTIX_PROFILES 与 native
  PROFILES 名集一致含次序），注释就此成真。
- **GET /api/render/optix-profile 事件循环读盘（standards Major）**：`view()` 每次
  读盘+全量 YAML 解析，补 `to_thread`；顺手收敛同文件 pre-existing 同类——
  save/reload_distortion 的读写盘也下放线程池。
- **白名单校验收敛（standards Minor）**：mount 内部抽 `_validated_optix_profile`
  共享 helper（load/save 同一文案单一来源；service 一行防线与路由 422 分流保持
  分层消费同一 OPTIX_PROFILES 常量）。
- **杂项**：renderer.py profile_name docstring 残留 reference 改 full_resolution；
  删 test_panel_optix_profile 重复的 close 幂等用例（语义属主 test_renderer）；
  render_controls.js 抽 `setOptixControlsDisabled`（禁用集合单一实现）+ 失败二次
  fetch 兜底；profile_service/selection 两处 `type: ignore` 以显式不变量断言与
  Literal 类型收窄消除；capture.replace_renderer 换出旧实例 close 失败改为
  warning 不回滚（交换已成事实，抛错会让 active 与真 renderer 错位）。

Spec 轴三条已知偏离复核全部认可（provider 晚绑 / backend 保持 webgl / 「重置」
文案）；Note「save 未 apply 时写启动档」语义合理不改。

修复后复验：ruff 全绿、panel_js 94 过、simulator 全量 470 过（跨包对拍真跑）。

## 遗留

- **缺省 backend 切 `auto`（最终 commit）**：等人工业务闸——backend=optix +
  profile=full_resolution 在真实 sm_120 + 真实 AI 服务跑真实任务一
  `move_to_scene_observation() → capture_task_card() → analyze_scene()` 三连，
  三次均命中关键事实后才改 `DEFAULT_RENDER_BACKEND = "auto"` 与
  simulator.yaml `render.backend`；任一失败保持 webgl 不降闸门。用户通知人工
  闸结果后追加该 commit（同 PR 或后续 PR）。
- 面板 OptiX 档位控件的人眼过一遍（切换即时性/禁用态文案）随人工业务闸同场
  检查。

## 最终 commit：缺省 backend 切 auto（追加）

PR #973 合入 sim 后追加：`DEFAULT_RENDER_BACKEND = "auto"` + simulator.yaml
`backend: auto` + 缺省断言/文档四处同步（test_mount_config / runner docstring /
src/simulator/AGENTS.md×4 / ADR 0025 状态行）。

**时序说明**：票面原定「真实任务一三连读卡人工闸通过后才切」；owner 指示先切、
人工闸后补（「你先完成，我之后再来测试」）——已按指示执行并在注释/ADR/本日志
如实记录；若三连任一失败，回滚本 commit（恢复 webgl 缺省）。

**人工闸准备过程中的环境问题**：worktree venv 曾装着旧构建 dev28（无 #955
TextureDesc，`uv run embodied-sim` backend=optix 时 ImportError）——旧包来自
早期带 optix extra 的源码路径构建，此后日常标准 sync（不带 optix）从不更新它；
已 `uv pip install` dev47 wheel 修复。native 源码变化后需重跑
`vsdev uv sync --extra optix --extra speech --extra dev --extra vision --extra webgl`
或直接装新 wheel。

**人工闸执行清单（后补）**：backend=optix（现缺省 auto 即首推 OptiX）+
full_resolution，真实任务一 `move_to_scene_observation → capture_task_card →
analyze_scene` 三连；三次均命中卡片关键事实 = 通过；任一失败回滚本 commit。
