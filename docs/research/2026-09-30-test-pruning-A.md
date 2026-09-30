# 测试修剪评估报告 — A 区（tests/simulator、robot_protocol、embodied_agent/agent、ai）— 2026-09-30

> 范围：`tests/simulator/`（含 render/、panel_js/）、`tests/robot_protocol/`、`tests/embodied_agent/agent/`、`tests/embodied_agent/ai/`。由分析子代理产出，协调者落盘。

## 1. 概览

- **扫描范围**：`tests/simulator/` 顶层 32 个 test_*.py + `render/` 15 个 + `panel_js/` 24 个 .mjs（node 测试，pytest 不收集）+ `tests/robot_protocol/` 4 个 + `tests/embodied_agent/agent/` 36 个（含 step_testkit/testkit_data 共享件）+ `embodied_agent/ai/` 5 个，共 **116 个文件**。
  - 注：任务书所述「simulator 47 个」实际是 test_*.py 计数（32+15），panel_js 的 24 个 .mjs 未计入；「约 92」= 47+4+36+5 恰好吻合，统计口径差异不影响任何决策。
- **建议整文件删除**：0 个。
- **建议删单个用例**：1 个（`test_panel_mount.py::test_busy_defaults_false`，trivial getter 断言）。
- **建议瘦身**：`test_ai_mock.py`（4 处锁私有方法直测改写/删除 + 场景重复用例合并 + 意图 5 连测参数化）；`test_panel_camera_fov/exposure/grain/distortion/tray_print` 五个旋钮端点文件的样板用例收敛（可选，低风险）。
- **保留**：约 111 个文件（含 1 个「删除时限已登记、到时再删」组）。
- **保留（存疑）**：`test_debug_vm_cli.py`、`test_ai_mock.py` 的私有直测（建议改写而非删）、`test_robot_tcp_server_script.py`/`hold_script.py`（Lua 文本金锁，脆弱但护真件）、`test_motion_architecture.py`（AST 架构锁）、`test_core_modules.py` 的「已删功能不存在」不变量断言。

## 2. 决策表

### tests/robot_protocol/（4 个，全部保留）

| 测试文件 | 决策 | 命中标准 | 依据 | 风险 |
|---|---|---|---|---|
| test_pose.py | 保留 | — | L0 已知值断言 + 与 rotate_vector 独立 oracle 互证（src/robot_protocol/pose.py），合规 | — |
| test_colors.py | 保留 | — | 九色词表唯一锁定层（tests/AGENTS.md 明示「在 robot_protocol 层只锁这一次」）；`TestBlockSpecs.test_aliases_normalized_to_same_spec` 与 `TestNormalize.test_to_en/zh` 参数化有别名重叠，但分别锁 colors 归一与 block_edge_m 命中同一规格，非同一实现重复 | 低 |
| test_placement_math.py | 保留 | — | L0 规范角（canonical_angle_from_corners，闭式解 oracle），原 vision 孤儿模块下沉至此，合规 | — |
| test_robot_protocol.py | 保留 | — | pose 序列化指纹/RPY 往返/挡位归一契约 | — |

### tests/embodied_agent/ai/（5 个）

| 测试文件 | 决策 | 命中标准 | 依据 | 风险 |
|---|---|---|---|---|
| test_ai_mock.py | **瘦身** | 3、5 | 见第 3 节执行说明 | 中 |
| test_ai_hedge.py | 保留 | — | 对冲时序行为，替身只伪造 I/O | — |
| test_ai_retry.py | 保留 | — | 真实 ThreadingHTTPServer 验证 SDK max_retries=0 接线（含 apply_config 重建路径），非框架测试（锁的是业务侧防重试决策） | — |
| test_ai_probe.py | 保留 | — | probe 探活/事件循环不阻塞红线（真 httpx 拒连端口），含 to_thread 回归 | — |
| test_ai_live.py | 保留 | — | L3 真实 LM Studio（lm_studio_online 守卫登记），数据集已随退役删除 | — |

### tests/simulator/ 顶层（32 个）

| 测试文件 | 决策 | 命中标准 | 依据 | 风险 |
|---|---|---|---|---|
| test_camera_noise_tolerance.py | 保留 | — | 标定噪声→世界精度实测（合成 ground truth 喂生产 calibrate），业务 5mm 门槛锚 | — |
| test_e2e_assembly.py | 保留 | — | 真实 RobotService+VisionService+全局相机闭环入槽，GPU skipif 已登记；与 tools/task2_verify 是「pytest 闭环 vs CLI 全流程」互补，非残留 | — |
| test_layout_store.py | 保留（到期删） | 4 | save 恒写 schema v2；`_migrate_v1` 内存升级测试仍在（src/layout_store.py 注释：v2 合入后第二个版本删 `_migrate_v1` 与其测试）——**到时按承诺删**，现在不是残留 | 低 |
| test_motion_executor.py | 保留 | — | 运动语义/独占窗口/碰撞钳制直测 | — |
| test_mount_config.py | 保留（到期删一部分） | 4 | `migrate_legacy_knobs` 及其 4 个测试为过渡期搬迁（src/AGENTS.md 登记删除时限：profile 系统合入后第二个版本删本函数+load_camera_distortion/load_tray_print_line_width/load_materials 及其测试）；届时随函数同批删，现在保留 | 低 |
| test_panel_app.py | 保留 | — | 快照/裁判/场景锁 REST 契约 + 前端接线断言（架构锁，非脆弱文本锁） | — |
| test_panel_arm.py | 保留 | — | 点动/直达/场景锁行为 | — |
| test_panel_block_height.py | 保留 | — | #1422 高度端点：世界写+引擎重建+档案 blocks 节往返，运动中/持有中 409 | — |
| test_panel_camera_fov.py | 保留（瘦身可选） | 5 | 见第 3 节（样板收敛） | 低 |
| test_panel_distortion.py | 保留（瘦身可选） | 5 | 同上 | 低 |
| test_panel_exposure.py | 保留（瘦身可选） | 5 | 同上 | 低 |
| test_panel_grain.py | 保留（瘦身可选） | 5 | 同上 | 低 |
| test_panel_layouts.py | 保留 | — | 布局存档端点 + #1105 to_thread 红线守卫（3 个 off-loop 守卫测试高价值） | — |
| test_panel_lighting.py | 保留 | — | 双光源正交/反向不打通/未知档 422 | — |
| test_panel_materials.py | 保留 | — | 材质端点 | — |
| test_panel_mount.py | 保留（删 1 用例） | 7 | **删 `test_busy_defaults_false`**（第 185-189 行，只断言 `executor.busy is False` 默认值；busy 语义已被 `test_adjust_and_reload_rejected_while_motion_busy` 真实覆盖）；其余保留 | 低 |
| test_panel_optix_profile.py | 保留 | — | 档位服务/路由/并发切档/事件循环红线 | — |
| test_panel_profiles.py | 保留 | — | 设备档案五节语义 | — |
| test_panel_tray_print.py | 保留（瘦身可选） | 5 | 见第 3 节 | 低 |
| test_panel_ux.py | 保留 | — | 吸盘/扶正/yaw 步进/钳制/故障注入 | — |
| test_physics_world.py | 保留 | — | mujoco 封装契约（自由落体/确定性/weld 相对锁） | — |
| test_profile_store.py | 保留 | — | 档案 I/O 层损坏/白名单/兼容缺键，docstring 明示不读 ._ 私有 | — |
| test_renderer.py | 保留 | — | camera 投影 L0（cv2.projectPoints 独立 oracle，含 40/80° fov 硬编码锚防 lockstep） | — |
| test_robot_server.py | 保留 | — | 真实 RobotClient 直连 TCP 契约 + 碰撞钳制 | — |
| test_sim_cli.py | 保留 | — | runner 生命周期/清理链/CLI 解析（FakeJpegRenderer 只伪造浏览器 I/O） | — |
| test_suction_carry_eccentricity.py | 保留 | — | #1937 锥摆偏心物理回归（量级+单调性锁） | — |
| test_tilted_settle_offset.py | 保留 | — | #1939 倾斜沉降 (h/2)sinθ 机理锁；`world.physics.set_pose`/`block_body` 属引擎级 L0 手段，断言仍走公开位姿结果，非生产对象 `._` | — |
| test_vision_server.py | 保留 | — | 真实 VmClient 直连 CAPTURE/落盘/故障注入 | — |
| test_world_coords.py | 保留 | — | L0 纯坐标变换，闭式解 oracle（设计好的分层：方法层行为由 world_model/ops 锁） | — |
| test_world_model.py | 保留 | — | snapshot schema 红线守护 + 弹簧/抓放/随机布局 | — |
| test_world_ops.py | 保留 | — | 围栏/扶正/yaw 步进/骑板随动/拖拽钳制 | — |
| test_yaw_animator.py | 保留 | — | 动画终态=原子等价/节奏/打断/让位，行为锁 | — |

### tests/simulator/render/（18 个 + 3 个共享件）

全部 **保留**。要点：`contract.py` 单点业务契约被 webgl/optix GPU 双 adapter 消费（非收集文件）；`test_protocol.py` 锁 Python↔JS 矩阵约定（JS 侧由 scene_math.test.mjs 锁，双实现各锁一层，合规）；`test_selection.py`/`test_webgl_fallback.py`/`test_optix_available.py` 全注入替身无浏览器可跑；`test_optix_renderer.py`/`test_params.py` 的接线锁注释（第 28-30/129 行）已按纪律 2 登记豁免；`test_optix_gpu.py` 四档性能矩阵红线。无重复数学多层锁定——投影数学在 test_renderer.py 锁 L0，webgl/optix 各自锁**自家实现的映射契约**，非同一实现重复断言。`render_testkit.py`/`camera_ground_truth_testkit.py` 为共享 testkit，合规。

### tests/simulator/panel_js/（24 个 .mjs）

全部 **保留**。与 pytest 旋钮端点文件是「同一契约、不同语言实现」的双侧锁（JS 纯逻辑锁 UI 表/载荷组装/回显铺平；pytest 锁 FastAPI 端点），AGENTS.md 已把分层边界写死，非重复覆盖。

- **发现一处存疑（非删测试）**：`camera_fov.test.mjs:20-24` 锁 `CAMERA_FOV_UI.defaultDeg=60`，而 `src/simulator/config/mount.py:163` `DEFAULT_CAMERA_FOV_DEG` = 实机 47.896°，`test_panel_camera_fov.py` 锁服务端默认 47.896°。前端滑块默认 60° 与服务端默认不一致（见第 4 节犹豫点）。

### tests/embodied_agent/agent/（36 个）

| 测试文件 | 决策 | 命中标准 | 依据 | 风险 |
|---|---|---|---|---|
| test_agent_flow.py | 保留 | — | 取消/异常/停止/复位/报告快速失败路径（happy path 已声明由 L2 覆盖）；替身 `._` 均为测试内 fake 自用属性（#685 豁免登记在注释） | — |
| test_agent_wiring.py | 保留 | — | 接线锁，tests/AGENTS.md 纪律 2 明示豁免（文件头部注释第 7-10 行） | — |
| test_assembly_position_prior.py | 保留 | — | 建档/同色多候选唯一性守卫 | — |
| test_assembly_recovery.py | 保留 | — | 恢复协调五态处置（monkeypatch 打在 AssemblyStepExecutor.execute 接口缝，非私有） | — |
| test_assembly_run_report.py | 保留 | — | summarize_steps 纯函数 L0 + block 未接线短路 | — |
| test_assembly_sequence.py | 保留 | — | tray/stack 显式序列/ADR 0030 复检契约 | — |
| test_assembly_step_order.py | 保留 | — | 找槽先于找块/观察位跳过阈值 | — |
| test_board_follow.py | 保留 | — | 板位姿跟随裁决入口 | — |
| test_board_pose.py | 保留 | — | 板位姿裁决与提交顺序 | — |
| test_centered_measurement.py | 保留 | — | 归中双拍（camera_model_testkit cv2 oracle 生成像素） | — |
| test_config_committer.py | 保留 | — | 配置事务全成才提交 | — |
| test_config_hot_update.py | 保留 | — | 各客户端热更新接线 | — |
| test_core_modules.py | 保留 | — | 混合档：AppConfig 默认/分组 i18n 双向锁/「已删速度机制/限位字段不存在」不变量断言（`not hasattr` 属删除护栏，非残留）；`test_defaults`（robot_port==8888 等）偏 trivial 但保 .env 语义，不单删 | 低 |
| test_debug_vm_cli.py | **保留（存疑）** | 3 | 直测 cli.py 私有模块级函数 `_CAPTURE_SCENE_MAP`/`_convert_moves`（src/cli.py:235/241 仍存在）。行为真实（颜色归一/任务卡映射），但锁私有名；改走 CLI runner 断言或保留均可，不建议删（见第 3 节） | 低 |
| test_mapping_single_station.py | 保留 | — | OpenCV 建档一图多色（fake 只伪造检测 I/O） | — |
| test_motion_architecture.py | 保留 | — | AST 扫 src 断言运动直调只过 motion/robot 边界——架构锁（非测框架，锁业务依赖方向） | — |
| test_motion_configuration.py | 保留 | — | 动作目录/档位分配 | — |
| test_motion_flows.py | 保留 | — | 配置快照/flow 语义（FakeRobotService 只留痕） | — |
| test_motion_hub.py | 保留 | — | 心跳租约/僵持自动释放/闩 | — |
| test_observation_stations.py | 保留 | — | 指定锁层（sub_station_name 公式，tests/AGENTS.md 明示改名实验合法红） | — |
| test_optical_centering.py | 保留 | — | 归中原语/服务对象，像素经 testkit cv2 oracle | — |
| test_orchestrator_error_latch.py | 保留 | — | ERROR 闩/显式复位/在途停止 | — |
| test_persistence_golden.py | 保留 | — | 补偿样本 golden 字节锁（fixtures 随库入库，同生共死合规） | — |
| test_placement_composition.py | 保留 | — | 放置校正栈合成（fake 不复制公式，委托生产 compose_place_pose） | — |
| test_robot_client.py | 保留 | — | TCP 客户端契约/探活/重连/双发 | — |
| test_robot_service.py | 保留 | — | RobotService 抓放/限位/挡位（文件内同名测试属不同类，非跨文件重复） | — |
| test_robot_tcp_server_hold_script.py | 保留（存疑） | — | Lua 部署件文本金锁（5 测）；真件无法在 CI 执行，文本断言是唯一自动防线；脆弱于重排版但语义价值真 | 中 |
| test_robot_tcp_server_script.py | 保留（存疑） | — | 同上（15 测，含「HOME 命令已移除」删除护栏）；与 hold_script 覆盖不同文件不同契约，非重复 | 中 |
| test_runtime_config.py | 保留 | — | 现场配置自愈/损坏校验/依赖方向 AST 守护 | — |
| test_same_color_placement_confirmation_repro.py | 保留 | — | 同色放置复测语义（可见性真分支×中英文入口 2 参数） | — |
| test_speech_parallel.py | 保留 | — | #340 运动不等播报/FIFO/取消掐播 | — |
| test_task_activity.py | 保留 | — | 播报文案逐字锁/GUI payload 契约 | — |
| test_vision_service.py | 保留 | — | 视觉服务组装/测量 | — |
| test_visual_search.py | 保留 | — | 反应式视觉搜索/站位遍历 | — |
| test_waypoint.py | 保留 | — | 点位管理/内设保护/原子写（含「4 个退役采样位不在模板」删除护栏） | — |
| test_workspace.py | 保留 | — | 台面 aggregate 两级确认语义 | — |
| step_testkit.py / testkit_data.py | 保留 | — | 共享 testkit 单一事实源；fake 委托生产纯函数（assemble_pick_target/select_candidates/compose_place_pose），不复刻生产公式（符合纪律 4） | — |

## 3. 每个「删/瘦身」决策的可执行说明

**A. 删 `tests/simulator/test_panel_mount.py::test_busy_defaults_false`（标准 7，风险低）**
第 185-189 行，整函数删除。仅断言 `executor.busy is False` 的构造默认值，零逻辑；busy 的 True/False 语义与恢复已被同文件 `test_adjust_and_reload_rejected_while_motion_busy`（真实在途运动驱动）完整覆盖。删除不放行任何真实回归。

**B. 瘦身 `tests/embodied_agent/ai/test_ai_mock.py`（标准 3+5，风险中）**
1. **私有直测改写/删除（标准 3）**：
   - `test_rotate_180_file_swaps_halves`（694 行）：直接调 `AIClient._rotate_180_file`。180° 旋转语义已被公开路径 `test_analyze_scene_rotates_when_inverted`/`test_parse_assembly_rotates_when_inverted` 完整覆盖（左白右黑→左黑右白），**可整体删除**。
   - `test_inverted_temporary_file_removed`（672 行）：monkeypatch 私有 `_rotate_180_file` 计数临时文件清理。保留价值是「临时文件删除」资源语义；建议改由公开 `analyze_scene(orientation=1)` + 断言 tmp 目录无残留实现，或保留（临时文件泄漏属真实回归）。倾向保留改写，不删。
   - `test_quadrant_parts_rotation_semantics`（768 行）：直测私有 `_quadrant_parts` 的 0/90/180/270 形状语义。90° 族宽高互换断言**无公开等价覆盖**，删除会漏掉「旋转方向/正交性」回归 → **改写**：断言 `parse_assembly(card_mode="quadrant")` 的 mock 调用载荷中 4 图解码后的形状，替代直调私有。
   - `test_quadrant_parts_downscaled_to_1080p`（818 行）：直测私有 `_quadrant_parts` 锁云端带宽压缩目标（四图 <2.2MB）。这是真实业务预算，但应**改写为经公开 parse_assembly 载荷断言**。
2. **场景识别重复合并（标准 5）**：`test_valid_scene_response`/`test_scene_long_description_kept_full`/`test_scene_short_description_not_truncated`/`test_scene_strips_quotes` 四测均断言「描述透传/去引号」，可合并为一个参数化（content, expected, 是否断言全长），省 ~40 行。
3. **意图 5 连测参数化（标准 5）**：`test_intent_0/1/2/3/4_maps_to_*` 五个结构同构用例参数化为 (content, intent, confidence) 单测，省 ~40 行，无信息损失。
- 风险说明：私有直测若**直接删**，`_quadrant_parts` 的 90° 语义与 1080P 压缩预算会失去守卫（当前公开测试只查「4 图 part + 单次调用」），故标「改写优先」；180° 用例因公开等价覆盖确实可删。

**C. 瘦身（可选）五个旋钮端点文件的样板用例（标准 5，风险低）**
`test_panel_camera_fov.py`/`test_panel_exposure.py`/`test_panel_grain.py`/`test_panel_distortion.py`/`test_panel_tray_print.py` 五文件结构同构，每文件重复以下样板：
- `test_post_*_missing_field_422` + `test_post_*_non_numeric_422`（5×2=10 个，pydantic 拒收契约，跨文件同形）；
- `test_save_*_without_active_pointer_creates_default` + `test_reload_*_restores_default`（5×2=10 个，ProfileStore 指针/缺键兼容语义，跨文件同形）。
建议抽一个共享参数化 fixture（端点路径/键名/默认值/合法范围作为参数表），收敛为「每个旋钮保留：GET 默认 + POST 写共享状态 + 越界 422 + save/reload 往返」四个核心用例 + 一组共享样板。纯重构、断言不降敏感度。**不改也可接受**（单文件每测 <5s，仓库惯例是一旋钮一文件），故为可选。

**D. `test_debug_vm_cli.py`（标准 3，保留存疑）**
`_CAPTURE_SCENE_MAP`/`_convert_moves` 是 cli.py 私有模块级纯函数（src/cli.py:235/241）。建议后续随 CLI 重构改为经 `CliRunner` 或公开函数断言；**不建议现在删**——`_convert_moves` 的颜色归一化（中文→大写英文、去空白、格式校验 SystemExit）无其他自动化覆盖。风险低。

## 4. 犹豫过但最终拍板的点

1. **五个旋钮端点样板是否值得大动**：最终「可选瘦身」而非「必做」——每个测试都是独立端点的真实契约（422 拒收/档案指针回补），删合并需保证参数表覆盖不漏；考虑到仓库「每端点一文件」惯例与极快执行速度，收益在维护性而非速度，故降级为可选。
2. **`_quadrant_parts`/`_rotate_180_file` 私有直测是删还是改写**：拍板「180° 用例可删（公开等价覆盖）、90° 语义与 1080P 预算必须保留（无公开等价覆盖）」。纪律 2 对存量锁私有测试的正解是「迁移时同 PR 改为接口断言」，不是删除行为覆盖。
3. **`CAMERA_FOV_UI.defaultDeg=60` vs 生产 `DEFAULT_CAMERA_FOV_DEG=47.896°` 不一致**：panel_js/camera_fov.test.mjs 锁前端 UI 默认 60°，test_panel_camera_fov.py 锁服务端默认 47.896°，两者同时为绿意味着前端滑块默认值与服务端实际默认值不一致（滑块加载后会被服务端值校正）。这不属于测试冗余问题（两侧都各锁各的实现），但疑似真实漂移或「#1413 owner 裁决」的有意默认——**建议单独开 issue 由 owner 裁决**，不在本报告动任何测试。
4. **Lua 文本金锁（test_robot_tcp_server_script/hold_script）**：初判为「锁私有/文本格式」应瘦身，最终保留——AUBO Lua 是部署到真机的唯一形态，CI 无法执行，文本断言是唯一自动防线；且它们锁的是「可调参数分组/到达确认先于 OK/双阀并行」等业务语义而非排版。风险评级中（重排版会误红），但删掉会放过真件回归。
5. **`test_motion_architecture.py`/`test_core_modules` 的 AST 扫描与 `not hasattr` 断言**：不属于「测框架本身」，是依赖方向护栏与「少兼容/删除落实」护栏，保留。

## 5. 统计汇总

- 建议删：0 个整文件；1 个用例（`test_busy_defaults_false`）。
- 建议瘦身：`test_ai_mock.py`（必做，风险中）+ 5 个旋钮端点文件样板（可选，风险低）。
- 保留（存疑）：`test_debug_vm_cli.py`；`test_ai_mock.py` 中 `_quadrant_parts`/`_rotate_180_file` 两个私有直测建议改写而非删；两个 Lua 文本金锁文件。
- 到期删（登记在册，非残留）：`test_mount_config.py` 的 `migrate_legacy_knobs` 四测、`test_layout_store.py` 的 `_migrate_v1` 迁移用例——src AGENTS.md 已声明「profile 系统合入后第二个版本删除」。
- 保留：其余约 111 个文件。
