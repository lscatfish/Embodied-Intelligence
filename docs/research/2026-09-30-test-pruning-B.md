# 测试瘦身评估报告（B 区）— 2026-09-30

> 范围：`tests/embodied_agent/` 下 vision/gui/speech/calibration/camera/net/infra/deploy/debug/cli。由分析子代理产出，协调者落盘。

## 1. 概览

- 扫描范围：`tests/embodied_agent/` 下 vision(34，含 vm/ 4)、gui(32)、speech(24)、calibration(17)、camera(3)、net(3)、infra(5)、deploy(5)、debug(1)、cli(1)，共 **125 个测试文件**（约 2.8 万行）。
- 决策统计：**删 2 项**（1 项立即执行的 trivial 用例 + 1 批按声明时限待删的 golden 用例）｜**瘦身 3~4 个文件**｜**保留（存疑）12 个文件**｜**保留 107 个文件**。
- 总体判断：该区域近期已被系统修剪过（git log 见 `c4bf6aef` HomographyModel 孤儿模块退役、`a9905593` 删层内重复、`6db506a0` 删跨目录重复锁、`83900427` 清理数据集僵尸），绝大多数测试合规、分层清晰、用独立 oracle（cv2.projectPoints）不复刻生产数学，**可删/可瘦身的余地不大**。真正的删除机会集中在：跨层重复锁定的行为断言、少量私有实现访问、trivial 配置存取、以及已声明删除时限的兼容 golden。

## 2. 决策表

### 删（2 项）

| 测试文件 | 决策 | 标准 | 依据 | 风险 |
|---|---|---|---|---|
| `tests/embodied_agent/speech/test_audio_io.py` | **删 1 个用例** | 7 | `test_capture_audio_io_stores_config`（L~110）只断言 `CaptureAudioIO` 的四个字段等于构造入参（getter/setter 零逻辑），不构成业务行为；同文件其余用例为真实行为锁，保留 | 低 |
| `tests/embodied_agent/camera/test_camera_model_store.py` | **待删（按时限）** | 4/少兼容 | 含 `cup_eccentricity_xy` 键的读兼容 golden（约 L194~220、L360~380）对应 `src/embodied_agent/camera/store.py` 的 `_KEY_ABSENT` 哨兵分支（L37~46、L180~181、L318~333）。camera/AGENTS.md 已声明删除时限「2026 秋季赛前复标后到期，连同含键 golden 用例一起删」。今日 2026-09-30 已临/到时限。**前置条件**：确认现场相机模型文件已全部经 #735 后新版重发布（无键），方可连生产兼容分支同批删除；未确认前不删 | 低（若现场仍有含键文件则误删会丢读兼容覆盖） |

### 瘦身（3 个文件 + 1 可选）

| 测试文件 | 决策 | 标准 | 依据 | 风险 |
|---|---|---|---|---|
| `tests/embodied_agent/gui/test_service_status.py` | **瘦身** | 1 | `GuiServer.get_service_status()` 完全委托 `SystemHealthMonitor`（`src/embodied_agent/gui/server.py` L303~308，`_health_monitor` 单一拥有，server 明确「不缓存状态条」）。其中 `TestDebounce`（防抖）、`TestEaiBoxPassiveHeartbeat`（被动心跳恢复）、`TestProbeIsolation`（单探活失败隔离）、`TestStatusCache.test_repeated_calls_read_cache_without_reprobe`（单飞共享一轮探活）都是在聚合层**重断** `SystemHealthMonitor`（`src/embodied_agent/health.py`）已有单测锁定的行为（对照 `test_health_monitor.py` 的 `test_refresh_debounces_failures...`/`test_eai_box_heartbeat_immediately_recovers...`/`test_observer_failure_does_not_break_health_refresh`/`test_concurrent_refresh_calls_share_one_probe_round`）。保留：`TestServiceStatusAggregation`（五项名字/顺序装配）、`TestServiceStatusRoute`、`TestHealthSnapshotPushOnChange`（`_last_health_oks` 变化推送门控是 GuiServer 私有接线）、`test_box_activity_flips_display_immediately`（note_eai_box_activity→record_heartbeat 接线） | 中（删的是数值语义重断，接线仍由聚合/路由用例覆盖；若 `get_service_status` 未来不再走 monitor，聚合用例会红） |
| `tests/embodied_agent/vision/test_mvs_capture.py` | **瘦身** | 3 | L536/L542 访问生产私有常量 `mvs._CONVERGE_MAX_FRAMES`（`src/embodied_agent/vision/mvs.py` L96 私有）。改为公开只读访问或带注释字面量（同文件已有固定 `script` 字面量先例），不降断言敏感度 | 低 |
| `tests/embodied_agent/speech/test_audio_io.py` | **瘦身** | 5 | `test_capture_iter_keeps_all_blocks_after_idle_window` 与 `test_capture_iter_recovers_after_repeated_idle_polls` 是同源 #1055 回归（空窗轮询后恢复供块，断言 received 无丢失），机制几乎一致，可参数化合并为一条，无信息损失 | 低 |
| `tests/embodied_agent/vision/test_opencv_smoke.py` | **瘦身（可选）** | 5 | `test_smoke_no_target_returns_none` 与 `test_opencv_tracer.py::test_detect_no_target_returns_empty`（backend 层）、`test_service_opencv.py` 的无目标路径重复；完整链路冒烟 `test_smoke_vision_service_integration`（真 detector→真 backend→VisionService 世界坐标）是唯一 L2 全真装配锁，**必须保留** | 低 |

### 保留（存疑，12 个文件）

| 测试文件 | 标准 | 疑点 | 保留理由 | 风险 |
|---|---|---|---|---|
| `tests/embodied_agent/infra/test_lm_studio_lock.py` | 6 | 测的是 pytest 基建自身（`tests/conftest.py` 的 `_file_lock`/`lm_studio_online`/render_gpu 锁 fixture），非业务代码 | 守卫整套套件的 CI 串行正确性（LM Studio/GPU 互斥），有文档化私有访问豁免，成本低 | 低 |
| `tests/embodied_agent/speech/test_loop_watchdog.py` | 3 | 直测私有 `pc_service._loop_watchdog` | 锁的是真实时序行为（心跳日志+冻结栈 dump），已注释时序例外 | 低 |
| `tests/embodied_agent/speech/test_protocol.py` | 7 | 只测 pydantic 默认值 | 锁 wire 契约值（`mode="live_capture"`/`vad_threshold=0.5`），协议改动会红 | 低 |
| `tests/embodied_agent/vision/test_backend_protocol.py` | 7 | 含 config 分组（`to_groups()["视觉"]`）存在性断言 | 锁配置 schema 与 DetectBackend 签名契约，public interface | 低 |
| `tests/embodied_agent/cli/test_serve_browser.py` | 3/7 | 私有 `_open_browser_when_ready` + `web_open` 默认值 | 锁 serve 浏览器拉起真实行为；默认值断言部分可并回行为用例 | 低 |
| `tests/embodied_agent/vision/test_opencv_tracer.py` | 5 | ColorDetector 单测（angle/四角/无目标）与 `test_opencv_colors.py`/`test_opencv_detector_profile.py` 部分重叠 | 各自锁不同侧面（朝向/角点/多目标/噪声/profile），tracer 另含 backend 证据路径 | 低-中 |
| `tests/embodied_agent/vision/test_measure_placement.py` | 1 | 复检门（中心/角度/足迹/双帧空）与 `test_surface_service.py::TestMeasureBlockOnSurface` 大量同构（同用双帧复核+复检门语义） | `measure_placement` 与 `measure_block_on_surface` 是两个公开入口、门限口径不同（20mm vs 13mm 档），各需覆盖；仅当两者共享同一实现时才该合并 | 中 |
| `tests/embodied_agent/calibration/test_compensation.py` | 1 | `TestWrapYawDeviation`（L36~58）锁 `robot_protocol.placement_math.wrap_yaw_deviation_deg`，但 `tests/robot_protocol/` 无该函数专属单测——L0 锁落在了域层而非底座层 | 是单一锁（无重复），仅位置值得商榷；不是删除项 | 低 |
| `tests/embodied_agent/gui/test_speech_box_deploy.py` + `tests/embodied_agent/deploy/test_bridge_dist_log_sink.py` | 5 | 与 `speech/test_box_log_push.py` 对称，同一 `_WsLogPushSink` 概念三处验证 | 三者分别是 src 版/`speech_dist`/`bridge_dist` 三个铺平拷贝（生产侧无法 import src），各自独立实现必须各自验证，属合法分层 | 低 |
| `tests/embodied_agent/vision/test_frame_source.py` | 3 | `test_frame_source_protocol_is_runtime_checkable` 用 `inspect.signature` 锁协议签名 | public 契约锁，合法 | 低 |
| `tests/embodied_agent/speech/test_pc_service_logging.py` | 6 | 测 loguru sink 装配（`_JsonFileSink` 私有 import，已注释接线锁豁免 issue #685） | 锁 `configure_logging` 真实装配行为，文件 sink 失败不致命路径有价值 | 低 |
| `tests/embodied_agent/speech/test_health_probe.py` | 5 | speech /health 探活与 gui `test_service_status` 的 speech 探活概念重叠 | 前者是 `speech/client/health_probe.py` 独立生产实现，后者消费其装配，不同代码不同层 | 低 |

### 保留（其余 107 个文件）

全部基于以下依据之一标记**保留**，不再逐条展开（已抽查确认无违规）：

- **vision**：`test_calibration_api.py`（854 行，L2 标定 REST 全链路）、`test_surface_service.py`/`test_surface_geometry.py`/`test_surface_detection.py`（等高任务三层各自独立）、`test_color_arbitration.py`/`test_color_calib_api.py`/`test_color_profile.py`/`test_backend_color_profile.py`（仲裁 L0 + REST + 档案持久化 + 接线四层分锁）、`test_detection_service.py`（策略矩阵单点锁）、`test_grid_shapes.py`（形状体系）、`test_imaging_basis.py`（档案落盘/降级）、`test_issue141_washed_colors.py`（数据集回归，数据在场守卫）、`test_measure_placement.py`/`test_recheck_known_plane.py`/`test_origin_inspection.py`/`test_confirm_placed_double_frame.py`（落槽/视差/原位检查业务行为）、`test_review_fixes.py`（to_thread 让权/位移吸收/朝向闸/按色估高，均真实业务行为）、`test_selection_evidence.py`（消歧同源）、`test_service_opencv.py`/`test_service_pick_place_targets.py`（服务集成 + 高度语义单点）、`test_calibration_detection_disambig.py`（#1884 消歧原语 L0）、`test_image_selector.py`（收敛后唯一锁定点）、vm/ 四件（协议/客户端/重连/适配器，冒烟装配经 smoke_testkit 单点）；`test_backend_color_profile.py` 已无 find_candidates 重复（注释确认收敛到 test_detection_service）。
- **gui**：`test_routes.py`（1042 行，逐端点行为）、`test_route_contract.py`（路由集合契约 + 退役路由 404 锁）、`test_step_payload.py`（四会话共用载荷校验单源）、`test_motion_configuration_routes.py`/`test_motion_control_routes.py`（配置契约 vs 统一控制端点，分工明确）、`test_health_monitor.py`（SystemHealthMonitor 单元层）、`test_env_file_store.py`/`test_speech_env.py`/`deploy/test_eai_box_env.py`（EnvFileStore 本体 + 两现场实例分锁）、`test_speech_location_switch.py`/`test_inference_location.py`（事务服务对象 vs REST 两层）、`test_homography_intrinsics_routes.py`/`test_tool_routes.py`/`test_verticality_routes.py`（REST 接缝，业务语义在 calibration 锁）、`test_log_*.py` 四件（查看器/可见性/心跳降级/ingest 时间戳，互不重复）、`test_task_image_presentation.py`/`test_image_etag.py`/`test_camera_snapshot.py`/`test_static_files.py`/`test_precheck.py`（各自端点行为）、`*_frontend_contract.py` 五件（读源码文本锁前后端对应，含退役锁定）、`test_motion_control_routes.py` 的 `hub._debug_heartbeat_at`（L363/365/373）已标注接线锁豁免（noqa + 注释），符合纪律 2 豁免条款。
- **speech**：`test_announcer.py`/`test_speech_client.py`（替身复用 speech_testkit）、`test_kws_wakeup.py`（模型守卫收窄到真需用例，纯逻辑无条件跑）、`test_qwen3_asr.py`/`test_piper_tts.py`（模型守卫 + skipif 登记）、`test_eai_bridge.py`/`test_eai_bridge_crash_logging.py`/`test_box_speech_pipeline.py`/`test_box_log_push.py`/`test_backoff.py`/`test_gap_attribution.py`/`test_asr_debug_dump.py`/`test_asr_unload_after_decode.py`/`test_azure_wakeup.py`/`test_playback_send.py`/`test_session.py`/`test_vad.py`/`test_speech_service_manager.py`/`test_pc_service_http.py`（各自行为锁，无跨文件重复）。
- **calibration**：`test_compensation.py`（L0 数学）/`test_compensation_experience.py`（状态管家 interface）/`test_compensation_session.py`（会话行为）/`test_compensation_store.py`（schema v8 持久化）/`test_compensation_report.py`（报告渲染纯函数）/`test_compensation_centering.py`（归中双拍）六层分锁清晰；`test_homography_sweep.py`（1321 行，主会话全游标守卫）、`test_homography_selfcheck*.py`（数学 L0 + 会话 L1 分锁，CarriedBlockRobot 为物理事实 oracle 非复刻）、`test_homography_intrinsics.py`（焦距估计编排）、`test_homography_cancel.py`（取消原子性）、`test_calibration_sequence.py`（序列引擎）、`test_sweep_reachability.py`（可达性纯函数 + 现场事故复刻）、`test_plane_publish.py`（#1878 测量输入制，含触摸会话退役契约）、`test_tool_session.py`/`test_cup_eccentricity.py`（L1/L0 分锁）、`test_verticality.py`（倾斜数学+会话+失效链）。
- **camera**：`test_camera_model.py`（L0 合成几何，cv2 独立 oracle）、`test_camera_intrinsics.py`（焦距估计 L0）、`test_camera_model_store.py`（持久化 L1 + golden，除上述含键待删批外均保留）。
- **net**：`test_tcp_line_client.py`（真实 TCP 服务端契约）、`test_http_factory.py`（SSLContext 共享）、`test_speech_endpoints.py`（端点值对象单源）。
- **infra**：`test_env_edit.py`（update_env 统一语义）、`test_logging.py`（logged 装饰器 + 级别归一）、`test_runtime_shutdown.py`（退出顺序）、`test_wait_until.py`（条件等待助手）。
- **deploy**：`test_eai_deploy.py`/`test_remote_deploy.py`（一键部署器，fake SSH）、`test_speech_box_deploy.py`（deploy 目录版）。
- **debug**：`test_arm_routes.py`（调试路由 HTTP 接缝，hub 真实注入）。
- **cli**：`test_serve_browser.py`（见保留存疑）。

## 3. 每个「删/瘦身」的可执行说明

1. **test_service_status.py（瘦身）**：删 `TestDebounce`（L139~169）、`TestEaiBoxPassiveHeartbeat`（L91~108）、`TestProbeIsolation`（L171~209）三个 class 及 `TestStatusCache.test_repeated_calls_read_cache_without_reprobe`（L114~121，单飞共享已被 test_health_monitor 锁定）；保留 `TestServiceStatusAggregation`、`TestStatusCache.test_box_activity_flips_display_immediately`、`TestServiceStatusRoute`、`TestHealthSnapshotPushOnChange`。若想留一条「聚合路径防抖不回归」的接线冒烟，可把 `test_single_failure_keeps_online_display` 降级为仅断言 HTTP 200 + 仍显示 online（不重断防抖数值）。
2. **test_mvs_capture.py（瘦身）**：把 `mvs._CONVERGE_MAX_FRAMES`（L536、L542）替换为公开只读访问（若愿意可把该常量改名公开化，或测试侧用带注释字面量 40），保持 `warmup_frames == 40` 断言数值不变。
3. **test_audio_io.py（删+合并）**：删 `test_capture_audio_io_stores_config`；把两条 #1055 idle-window 回归参数化合并（单窗 vs 多轮空窗作为参数），保留「stop 后 prompt 退出」与「AudioIO 复用同一采集实现」两条独立用例。
4. **test_camera_model_store.py（待删，条件性）**：现场全部重发布（无键文件）后，删除含 `cup_eccentricity_xy` 键的 golden 用例（约 L194~220、L360~380），并同 commit 删除 `store.py` 的 `_KEY_ABSENT` 哨兵与读兼容分支（L37~46、L180~181、L318~333、L331~333），只留无键公式。
5. **test_opencv_smoke.py（可选瘦身）**：删 `test_smoke_no_target_returns_none`，保留 `test_smoke_vision_service_integration`（L2 全真装配唯一锁）。

## 4. 犹豫过但最终拍板的点

1. **test_service_status.py 是否该动**：犹豫点在于它确实覆盖 GuiServer→SystemHealthMonitor 的委托接线（若接线断了单元层测不出）。最终拍板：保留聚合/路由/快照推送三个 class 已足够覆盖委托接线，防抖/心跳/隔离的**数值语义**属于 health.py 单一拥有，按纪律 1「同一生产数学只锁一层」应瘦身。风险中，若评审担心可仅降级一条防抖用例（见上）。
2. **test_measure_placement vs test_surface_service 的复检门同构**：两者是不同公开入口、门限常量不同（20mm 中心 vs 13mm 档），且生产实现各自独立，删任一侧会放过真实回归；但若未来两入口收敛到同一实现，应立刻合并复检门用例。标保留（存疑）。
3. **test_lm_studio_lock.py（测框架本身）**：按标准 6 字面它是删除候选，但它是整套件 CI 正确性的地基（LM Studio/GPU 串行），且成本低、含一个真实子进程崩溃自愈验证——这类"测基建"的测试价值是防 CI 死锁，拍板保留。
4. **test_opencv_smoke 是否整文件删**：若只看覆盖率，其世界坐标断言与 service_opencv/tracer 高度重叠；但它用**真 detector 真 backend 全链路**装配（无 fake），是分层模型里 L2 冒烟的唯一定位，删除会丢掉「图像→检测→解算→服务」装配完整性验证。拍板保留主体、仅瘦身无目标分支。
5. **camera 含键 golden 是否现在就删**：生产 `publish` 自 #735 已停写该键，但读兼容分支仍在生产且没有现场"全部无键"的确认信号；删除时限声明为"秋季赛前复标后"，今日已临限。拍板：标"待删（到时点）"而非立即删——误删会让读兼容失去唯一回归保护，等现场确认信号或下次复标后同批执行。
