# 2026-08-01 issue #188 P0 拍摄路径换序——先拍托盘区再拍物块区

> 对应 GitHub issue #188，分支 `feat/188-camera-path-reorder`。
> 本改动是 [改进方案文档](../replay/improvement-plan.md) P0-2 的落地：把单步装配循环从"先物块后托盘"改为"先托盘后物块"，削减每步一次 target↔source 往返。

## 背景与动机

装配单步循环（`src/embodied_agent/agent/tasks/assembly_step.py`）旧序固定：

```text
先拍物块区 source_area_obs → 再拍托盘区 target_area_obs → 抓 → 放 → 复测
```

复测后臂停在 `target` 侧，下一步却长途回 `source` 拍照、再去 `target` 拍照、再回 `source` 抓——每步多一次 target↔source 往返。第 4 包实测 6 步装配循环约 155s，诊断估算往返冗余约 25~30s（详见 [docs/replay/pack4-flow-and-diagnosis.md](../replay/pack4-flow-and-diagnosis.md) 阶段⑥ 与 [docs/replay/improvement-plan.md](../replay/improvement-plan.md) P0-2）。

两次拍照之间无数据依赖：块坐标供 `pick_at`、盘坐标供 `place_at`，均在抓取前就绪即可。因此把托盘拍照提前到物块拍照之前不改变业务语义，只是让机械臂在 target 侧多停留一会儿。

新序：

```text
复测后原地拍托盘（已在观察位则跳过 goto）→ 去物块区拍块 → 原地抓取 → 放置 → 复测
```

## 修改文件清单

| 文件 | 说明 |
| --- | --- |
| `src/embodied_agent/agent/tasks/assembly_step.py` | `execute()` 换序为先定位托盘再定位方块；`_goto_obs()` 新增"当前位姿与目标点位距离 `< _OBS_SKIP_TOLERANCE_M`（0.02m，与建图站位去重同口径）则跳过 goto"判断（用 `RobotService.waypoint_pose` / `get_pose` 比较），跳过记 `obs_skip` 日志；点位未示教时维持 `go_home` 回退 |
| `tools/vm_smoke_server/replay.py` | `load_replay_pool` 新增 `order` 参数（过滤后照片文件名的完整置换），业务 CAPTURE 事件序演进时按新序列重剪回放池；`order` 与过滤后集合不一致抛 `ValueError` |
| `tests/agent/test_assembly_step_order.py`（新增，9 个用例） | 新顺序断言（`find_tray` 先于 `find_block`、goto 序列）、已在观察位跳过 goto、容差边界（±0.01m）、连续两步跳过重复 target goto、未示教点位回退、失败顺序（`TRAY_NOT_FOUND` 先于 `BLOCK_NOT_FOUND`、找不到托盘不去物块区）、任务层播报"托盘识别失败"优先于"方块缺失" |
| `tests/agent/test_agent_flow.py` | `MockRobotClient` 改为位姿跟踪（`movej` / `movel` / `go_home` 更新当前位姿，`get_pose` 返回真实所在）——换序后跳过 goto 判定依赖真实位姿，静态 `get_pose` 会让区域语义失真；`test_block_missing_skipped` 改为"托盘可见而方块缺失"（`NoBlockVm`）；新增 `test_tray_missing_skipped_before_block_visit` |
| `tests/agent/test_same_color_placement_confirmation_repro.py` | `_Robot` 补 `waypoint_pose`（返回 `None`，跳过判定不适用） |
| `tests/replay/test_e2e_replay.py` | 回放池按新 CAPTURE 事件序重剪——`_reordered_capture_order()` 把抓放复测段（末尾 18 张）每步录制序 `[物块照, 托盘照, 复测照]` 重排为新业务序 `[托盘照, 物块照, 复测照]`，任务卡 + 建图段不变；`EXPECTED_CAPTURES=43` 不变 |
| `tests/replay/test_smoke_replay.py` | 新增 `order` 参数契约测试（重排生效且点位归属随照片走、非完整置换报错） |
| `tests/e2e/test_color_recognition_debug_smoke.py` | 自定义回放池 6 张图按新序列重排（每步 `[托盘, 物块, 复测]`） |

## 失败播报顺序变化（验收要点）

换序后 `TRAY_NOT_FOUND` 先于 `BLOCK_NOT_FOUND` 判断：

- 托盘找不到时不再去物块区、不定位方块，直接播报"X托盘识别失败，跳过"。
- 两者都缺时，旧序播报"X方块缺失"，新序播报"X托盘识别失败"。

语义无回归（都是跳过该步），仅播报文案顺序变化，需确认评测/演示脚本不依赖旧顺序文案。

## 测试结果

- `tests/agent/` + `tests/replay/` + `tests/e2e/`：**298 passed**（含 e2e 回放 `test_e2e_replay.py` 真实 LM Studio 全链路：43 张照片按新序全部消费、6 步 GRIP/RELEASE 各 6 次、复测全通过、`world.placed` 与录制当次一致）。
- `tools/vm_smoke_server/tests/`：**52 passed**。
- `ruff check src/ tests/` 通过；改动文件 `ruff format` 通过（仓内另有 13 个 main 上既有的 format drift 文件，未触碰）。

## 遗留问题 / 下一步

- [ ] 真机验证换序后的实际省时（预期 6 步省约 25~30s）待现场实测。
- [ ] 若 P0-1 改建图结束位置，需复核首步"复测后已在 target 侧"的零成本衔接假设。
