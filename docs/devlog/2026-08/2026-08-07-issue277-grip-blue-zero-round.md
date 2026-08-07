# 2026-08-07 BLUE 复检全盲、吸盘物理不动作与 0 样本轮告警（issue #277）

## 背景

第二组学习会话同时出现三个异常现象，初看相互独立：

1. 轮 1 几乎瞬间结束，用户观感像“被跳过”。
2. 吸盘在 Lua 侧 IO 已置位的情况下物理不动作。
3. BLUE 复检持续失败，即使开灯也无法检出目标块。

## 根因

1. **BLUE 复检全盲：颜色档案采错对象**
   - `target_area_obs/BLUE` 颜色档案的 6 个样本中位色相全部落在 112–114，对应蓝托盘的藏青；而实际蓝块的色相稳定在 106–107（亮蓝）。
   - 换言之，档案从未收录过蓝块，只收录了托盘面板。
   - 用户 10:50 采样原图（`data/real/00_20260807105042886.jpg`）证实画面只有托盘面板、无块，因此开灯复检时系统对蓝块全盲。
   - 修复方式：操作工在 `target_area_obs` 视野内放入蓝块后重新采样；无代码改动。

2. **吸盘物理不动作：指令层 OK ≠ 物理生效**
   - 用户实机观察到 Lua 侧 IO 已置位，但吸盘物理不动作。
   - PC 日志中 `grip`/`release` 全部指令层 OK，但当前链路为盲发，指令成功返回不能代表 IO 真实执行（与 issue #207 同族的间歇性 IO 不执行）。
   - 用户决定按机械故障现场排查硬件，软件侧不做 GRIP 双发或 Lua 回读加固。

3. **整轮 0 样本静默过轮**
   - 补偿会话轮末统计有效样本数（learn 模式要求 `status=ok` 且 `accepted`；verify 模式要求 `status=ok`）。
   - 当日会话 2 轮 1 因托盘未就位，6 块全部失败，空转 6.9 s 即静默进入下一轮，用户观感等同“轮次被跳过”。
   - 此为 issue #277 唯一代码变更：0 样本时写 `compensation_zero_sample_round` warning 日志，并经 `session_view.last_round`（`{round, total, accepted}`）暴露给前端，在 `waiting_reset` 面板以醒目红色提示用户检查现场。

## 修改文件

- `src/embodied_agent/calibration/compensation_session.py`：新增 `_record_round_stats()`，0 有效样本时以 `warning` 级别写 `compensation_zero_sample_round`；`session_view` 新增 `last_round` 字段。
- `src/embodied_agent/gui/frontend/src/views/PlacementCompensationView.vue`：`waiting_reset` 阶段根据 `last_round` 渲染红色 0 样本告警条。
- `src/embodied_agent/gui/frontend/src/locales/zh.json`、`en.json`：新增 `compensation.zeroSampleRound` 提示文案。
- `tests/agent/test_compensation_session.py`：`FakeVision` 新增 `not_found` 旋钮，`test_zero_sample_round_exposed_and_warned` 回归断言。

## 测试结果

- `uv run pytest tests/ tools/place_verify/tests/`：1136 通过、2 跳过。
- `ruff check src/ tests/` 干净。
- 前端 `npm run build` 成功。

## 遗留 / 下一步

- 用户需在 `target_area_obs` 视野内重新采集 BLUE 块样本，确保档案包含 H≈106–107 的块样本。
- 吸盘物理不动作按机械故障现场排查：电磁阀、气源、IO 输出、杯体。
