# 2026-09-30 测试修剪：删 trivial/重复锁定 + 私有直测改写 + 旋钮样板收敛

关联 issue：#1972（本工作）、#1973（附带发现：前端 fov 默认 60° vs 服务端 47.896°，待裁决）。
分析依据：docs/research/2026-09-30-test-pruning-A.md / 2026-09-30-test-pruning-B.md（两区 241 文件扫描决策表）。

## 耗时基线（先于修剪测量，回应「测试跑得太久」）

- 全量 `uv run pytest tests/ -q`：**2838 passed / 232.20s**（留档 test-runs/测试修剪基线-全量耗时.md）
- 快速通道 `-m "not webgl_gpu and not optix_gpu"`：**2804 passed / 76.00s**（留档 test-runs/测试修剪基线-快速通道耗时.md）
- 结论：GPU 串行组（render_gpu，独占一个 worker）约 150~200s，是全量墙钟关键路径；
  日常迭代用快速通道（~1 分钟）。留档中 `test_optix_renderer.py` 六测各 ~23s 为 xdist
  8 路争用放大（单跑 3.9s），非真实回归点。逐测试粒度提速空间小（2037 条 <0.1s）。

## 变更内容（issue #1972）

1. **删 trivial 用例**（2 个）：
   - `test_panel_mount.py::test_busy_defaults_false`——busy 语义由同文件真实运动用例覆盖
   - `test_audio_io.py::test_capture_audio_io_stores_config`——纯 getter 断言零逻辑
2. **跨层重复锁瘦身**：`gui/test_service_status.py` 删 TestDebounce / TestEaiBoxPassiveHeartbeat /
   TestProbeIsolation 三 class + 单飞缓存用例（防抖/心跳超龄/探活隔离数值语义归
   SystemHealthMonitor 单一拥有，test_health_monitor.py 已锁；聚合层保留聚合装配/路由/
   快照推送门控/盒子推送接线四个锁）
3. **锁私有改写为公开接口断言**（`ai/test_ai_mock.py`）：
   - 删 `test_rotate_180_file_swaps_halves`（180° 语义公开路径已等价覆盖）
   - `test_inverted_temporary_file_removed` 改为 analyze_scene + 系统临时目录无残留断言
   - `_quadrant_parts` 旋转语义 / 1080P 压缩预算两直测改写为经公开 parse_assembly 调用载荷断言
4. **参数化合并**：意图 5 连测 → 1 条参数化；场景描述 4 连测 → 1 条参数化（raw 原文断言保留）；
   audio_io 两条 #1055 idle-window 回归 → 1 条参数化（单窗批投/连续多窗）
5. **mvs 私有常量访问**：`test_mvs_capture.py` 两处 `mvs._CONVERGE_MAX_FRAMES` → 带注释字面量 40
6. **opencv_smoke 删重复分支**：删 `test_smoke_no_target_returns_none`（与 tracer/service_opencv
   无目标路径重复；L2 全真装配主用例保留）
7. **旋钮样板收敛**：新增 `test_panel_knob_contract.py`（Knob 参数表 × 5 旋钮 × 4 组契约 =
   20 条），五端点文件各删 2~4 条同构样板；tray-print 顺带补齐原缺的「无指针补档」与
   「reload 还原默认」覆盖

净效果：11 文件改动 + 1 新文件，-491/+110 行。

## 测试结果

- 受影响批次 1（panel_mount/audio_io/mvs_capture/opencv_smoke/service_status/health_monitor）：
  **57 passed**（留档 test-runs/测试修剪-受影响批次1.md）
- test_ai_mock.py：**52 passed**（-n 0 单跑）
- 旋钮六文件（共享契约 + 五端点）：**39 passed**（留档 test-runs/测试修剪-旋钮样板收敛.md）
- 全量验证：见 test-runs/测试修剪-全量验证.md（结果回填于本节/PR 描述）

## 评审修订（PR #1974 双轴评审）

- **P1 补守卫**：service_status 瘦身删除 TestProbeIsolation 时，报告称探活异常隔离已被
  test_health_monitor 等价覆盖——评审发现该依据有误（保留用例锁的是观察者推送失败分支）。
  已在 `test_health_monitor.py` 补 `test_probe_exception_degrades_only_that_service`
  （单路探活抛异常 → 该项报"无响应"离线、其余照常、快照不整轮丢弃，锁 `_timed` except 分支）。
- **P2 补守卫**：同文件补 `test_stale_eai_box_heartbeat_is_offline`（超龄心跳 >10s 判失联 +
  「超过 10s 未收到盒子推送」文案）。
- 验证：gui 两文件 18 passed（留档 test-runs/测试修剪-评审P1P2补守卫.md）。

## 遗留

- #1973：前端 CAMERA_FOV_UI.defaultDeg=60 与服务端 47.896° 不一致，待 owner 裁决
- camera `cup_eccentricity_xy` 含键 golden（到期删）：等现场确认旧格式全重发布后，
  与 store.py `_KEY_ABSENT` 兼容分支同批删（B 区报告决策 2）——已落 issue #1976
- `test_mount_config.py` 的 migrate_legacy_knobs 四测、`test_layout_store.py` 的
  `_migrate_v1` 用例：src AGENTS.md 登记「profile 系统合入后第二个版本」到期再删——已落 issue #1977
- `test_debug_vm_cli.py` 私有函数直测：保留，建议随 CLI 重构改走 CliRunner 断言
