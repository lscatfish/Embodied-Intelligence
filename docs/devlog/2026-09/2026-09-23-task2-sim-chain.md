# 2026-09-23 任务二「实机数据 + Sim」e2e 仿真链路（#1892 后续）

## 功能点

- **新 e2e 测试模块** `tests/embodied_agent/e2e/test_task2_sim_chain.py`（7 场景全绿，
  ~129s）：基于真机 runtime_config（waypoints / observation_stations / camera_model）
  结合 Sim，在**真实挂载点位**（source/target 主位 + wide 子站位，**不重示教到全可见**）
  下跑任务二真实业务管线（AssemblyTaskRunner.execute_one + 消歧/跨帧拼板/板位姿跟随/
  抓放/复检全生产实现）——只调用业务管线，不修改 src、不加探针隐藏问题。
- **testkit 扩展（缺省行为零改动）**：
  - `linked_rig_testkit.start_linked_rig(fov_deg=)`：渲染 RenderState.camera_fov_deg
    与真值模型合成同参注入（实机 FOV 47.9° → 合成焦距 fx≈3458 与实机
    camera_model.json 0.3px 对齐）。
  - `camera_ground_truth_testkit.synthesize_ground_truth_model(fov_deg=)`：合成投影
    相机水平视场角可配。
- **登记**：e2e AGENTS.md 文件词典（新测试 + testkit fov_deg 参数）、tests/AGENTS.md
  skipif 登记（webgl_gpu + runtime_config 本地资产守卫）。

## 位置核对结论（设计前置确认）

1. **相机 FOV 错配（关键）**：实机 camera_model.json fx≈3458px → HFOV≈47.9°；sim 默认
   60°（fx≈2660）。现有一切 rig 以 60° 渲染，视野比真机宽 ~12°。链路以实机 FOV
   渲染 + 同参合成模型，2/3 槽可见性几何对真机成立。
2. **rig 用内部默认 mount 而非 simulator.yaml**：`default_world(mount=None)` 用内置
   `CAMERA_DX_DEFAULT=0.10`（camera_dx=0.10, dy=0），而 simulator.yaml 是
   camera dx=0/dy=0.056（占位）。两者相机落点差 (0.056, −0.10)m——**现有 e2e 全部
   基于内部默认 mount**（自洽），simulator.yaml 的 mount 值未被 linked_rig 消费。
3. **实机数据异常（报告不修复，用户域）**：experience.json board_anchor 中 T_PURPLE
   与 T_BLUE 坐标完全相同（应 ≈(−0.2495,−0.2570)）——真机放置补偿数据 bug。
4. **waypoints 与托盘几何脱同步**：真机托盘（fixture/board_anchor 基系 ≈(−0.207,−0.172)）
   距当前 target_area_obs 相机落点 ~0.4m——「挪桌重教」历史的正常结果，重锚机制处理。
5. **平面存档不可直用实机值**：实机 slot_floor_touch_z=0.2166/table=0.2135 是实机基系
   法兰 Z（含台面高差）；sim 用 sim 自洽值（0.0665/0.06）。
6. **三自由度核对锚点一致**：槽心 2×3 网格 pitch 0.085（实机 board_anchor 反算与 sim
   几何一致，除 PURPLE bug）；bj1-tg z=0.0663=板厚+吸盘、bj1-tg-down-up z=0.0958=板+块高+吸盘。

## 场景矩阵（7 场景，几何配置经生产 VirtualCamera 投影断言锁死）

| 场景 | 托盘设置 | 结果 | 验证点 |
|---|---|---|---|
| S0 基线 | 重锚居中 yaw=0 | 全成 | 真实挂载点位端到端；检测 vs 世界真值 xy/rz；放置三自由度 |
| S1a 旋转-建图前 | 居中 yaw=45° | 全成 | 槽角检出 + 放置 rz 对正槽角（#1892） |
| S1b 旋转-步间 | judge +45° | 全成 | FRAME_ANGLE_JUMP 跟随 |
| S2 物块旋转 | 六块各异 rz | 全成 | find_block 角度检出 vs 真值 |
| S3 三槽可见 | judge 偏移(0,+0.110) yaw=0 | 全成 | 跨帧拼板恢复隐藏槽 + 可见槽跟随 |
| S4 两槽可见 | judge 偏移(−0.09,+0.110) yaw=0 | 诚实行为 | 短基线/双站不可见诚实中止 + 跨帧恢复；无静默误放 |
| S5 同色消歧 | judge 移紫块近托盘 | 消歧通过 | find_tray 两候选 hint 择真 + AMBIGUITY；蓝块落紫槽、诱饵留台面 |

## 实测发现（偏离计划，如实留档）

1. **托盘小角度旋转下角落槽复检/深查诚实 halted**：实机 FOV 下托盘板几乎充满目标位
   视野（板 297mm vs 视场 ~0.16/0.107m），角落槽（紫/黄等）已放块的**块顶**（z≈0.05）
   在目标站帧内贴近/越过帧缘（色块 z=0.0065 尚在帧内，块顶更高被裁切）。复检归中精拍
   多数可通过，但粗拍「候选离期望超先验门」+ 深查双帧（主位/wide 位）裁切 → 复检失败
   → 深查「携带状态无法确认」诚实 halted。**+45° 旋转（四分之一转）下块顶 mod-90 对正
   帧缘，复检稳定通过**；小角度 3~5° 复检脆弱。这是真机 FOV 下的固有几何特征（也是
   parsed_flow 当年重示教到全可见的动因）——按诚实行为断言，不降级、不探针跳过。
2. **托盘槽位归中机位颜色补丁**：source 侧块顶 nadir 样本覆盖不到托盘面光照（复检
   归中在托盘面上）——补「托盘槽位归中」第四组颜色采样后，复检/深查的角落槽检测恢复。
3. **worktree 首次 `uv sync` 版本解析失败**：'evidence/1889-20260921' 等证据标签不解析
   为版本（setuptools_scm），fresh worktree 构建失败（主仓库 .venv 为缓存旧产物不受
   影响）——需 `SETUPTOOLS_SCM_PRETEND_VERSION=1.0.3 uv sync` 首建（repo 级问题，
   建议后续处理证据标签或 pin 版本）。

## 测试结果

- `test_task2_sim_chain.py`：7 passed（129s；rig 冷启动归首个测试）。每测试 timeout 220。
- 回归：`tests/embodied_agent/vision` + `tests/embodied_agent/agent` 非 GPU 986 passed；
  `test_bj1_layout_rig.py` A 层 5 passed（testkit 扩展零回归）。
- ruff：全过。

## 遗留问题（均已开 issue，needs-triage）

- **实机数据 bug**：experience.json board_anchor T_PURPLE == T_BLUE（真机放置补偿
  数据，用户域，报告不修复）→ **#1902**。
- **simulator.yaml mount 未被 linked_rig 消费**：rig 用内部默认 mount
  （camera_dx=0.10）；simulator.yaml camera dx/dy 为占位值，与真机 .env
  camera_to_suction（0/0）数值未对齐 → **#1903**。
- **sim 默认 FOV 60° 与实机 47.9° 不符**：现有 e2e rig 渲染视野比真机宽 ~12%，
  实机 FOV 下场景几何无法在 60° sim 复现 → **#1904**。
- **小角度旋转复检脆弱**：真机 FOV 下角落槽块顶帧缘裁切致复检诚实 halted（安全
  机制行为）；建议真机主观察位再示教/加高 → **#1905**。
- **证据标签破坏 fresh worktree 构建**：建议清理 'evidence/*' 标签或配置
  setuptools_scm 忽略非版本标签 → **#1906**。
