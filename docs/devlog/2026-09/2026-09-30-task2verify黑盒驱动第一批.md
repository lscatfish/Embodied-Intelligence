# 2026-09-30 task2_verify 黑盒驱动第一批（生产双进程 + 注入式命令）

## 决策链（用户裁决）

1. 注入式命令：任务清单直给、**零 AI/语音**（决赛任务卡拍照/语音链路在验证中裁掉）
2. 形态：**拉起生产服务**（embodied-sim 三件套 + embodied-agent serve 生产组合根），验证器只做 spawn/注入/断言——业务动验证自动跟随，零影子装配
3. 配置按场景分体系：`fixtures/rigs/<场景>/` 每场景独立 runtime + sim_profiles + 可选 env.overlay.json

## 交付

- 生产：`POST /api/task/direct`（agent.py 端点 + orchestrator.handle_direct_task + runner preset_steps 跳过拍照解析）；闸语义与文字通道同款；测试 7 例 + agent 目录回归 521 passed
- 验证器：`blackbox_driver.py`（spawn 双进程 → 面板布场 → 注入 → 轮询出图/报告 → 断言 evidence 报告 → 进程树清理）+ 19 套场景 fixtures
- commits：b9a8e6bf（生产直注）/ 47526340（gitignore .env.bak*）/ 9b9336ea（黑盒第一批+场景 fixtures）/ 0e7d413e（去闸死锁）/ 后续布场与目录对齐 fix

## 五次迭代实录（排障留档）

1. 一跑：卡 60s——面板无 `/api/health`（那是 Agent GUI 端点），探针改 `/api/panel/view`
2. 二跑：注入 409——端点挂 `require_motion_module` 闸，但 agent 模块激活在 `_start_task` 内部，注入前必未激活=死锁，去闸（占用仲裁 orchestrator 本就全权）
3. 三跑：注入成功但卡开场——误判为 TTS 502 死等；实际客户端失败兜底正常（502 后 2.5s 放行）
4. 四跑（业务日志落盘后定位）：`拍照后未等到新图片`——sim 写图目录（sim_captures/）与 agent IMAGE_DIR（images/）**不对齐**，VmClient 等新图永远超时；对齐为同一 run_dir/images
5. 五跑：**端到端打通**——注入→建图→逐步执行→生产 report_task2 报告产出；但 6 步全 `skipped/tray_not_found`（黑盒 sim 起默认世界，未加载 bj2 布局）
6. 六跑：加布场（随库布局 fixture 同步 + 面板 `/api/layouts/load` bj2）——结果见 test-runs/blackbox-s0-run6.md

## 关键口径（黑盒 env）

- 来源 `.env.bak-real-20260928`（实机备份），剔除 AI/语音键；连接类指向本机三件套（18888/18000/18090 + agent GUI 18080），`VISION_CAPTURE_BACKEND=vm`
- `EMBODIED_RUNTIME_CONFIG`/`WAYPOINT_FILE`/`OBSERVATION_STATIONS_FILE` 指向场景 fixtures runtime 绝对路径

## 遗留

- s0 场景调绿（六跑后视 tray 检出情况继续）
- 其余 18 场景迁移（进程内 rig 影子装配届时整体退役）
- 驱动断言目前只打印报告，逐步 status 断言（completed 全绿判定）待补
