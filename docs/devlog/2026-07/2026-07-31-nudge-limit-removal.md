# 删除标定对齐 Z 微调 ±50mm 限幅

> 把 `POST /api/calibration/homography/nudge` 的 ±50mm 会话限幅删除，Z 方向保护收口为 RobotService 的 `z_lower_m` 目标预检一条规则（延续 issue #120「唯一限位规则」哲学）。

## 背景

用户现场发现：标定对齐环节做 Z 微调时，相对会话开始时的法兰 Z 累计超出 ±50mm（±0.05m）就被 400 拒绝（"Z 微调超程"）。该限幅是 nudge 端点自有的第二层规则，与 issue #120 收口后的"唯一限位规则 = 运动目标位姿 z ≥ `z_lower_m`"哲学冲突，本次删除。

连带删除仅为此限幅服务的代码：`gui/routes.py` 的 `_nudge_limit_m = 0.05` 常量、`homography_start` 里只为限幅基准取值的 `get_pose()` 调用、会话字段 `base_flange_z`（无其他消费者）。

## 修改文件

| 文件 | 改动 |
|------|------|
| `src/embodied_agent/gui/routes.py` | 删除 `_nudge_limit_m` 常量、nudge 里的 clamp/超程 400 块；`homography_start` 删除仅为限幅基准服务的 `get_pose()` 调用与 `base_flange_z` 会话字段。nudge 现状：取当前位姿，`new_z = pose.z + dz`，直接透传 `robot.move_to()`，Z 保护只剩 service 的 `z_lower_m` 目标预检。 |
| `tests/vision/test_homography_layers.py` | `test_nudge_over_limit_rejected` 改为 `test_nudge_large_dz_allowed`：dz=0.06（超原 ±50mm 限幅）断言 200 且透传 `move_to`。 |
| `docs/design/08-gui.md` | nudge 接口行同步现状描述，删除 ±50mm 限幅表述。 |
| `docs/calibration/nine-point-calibration-guide.md` | 标定采集（Web）行同步现状：对齐环节 Z 微调不再限幅，Z 保护只剩 `z_lower_m` 预检。 |
| `docs/devlog/2026-07/2026-07-31-nudge-limit-removal.md` | 本文档。 |

## 测试结果

- `uv run pytest tests/vision/test_homography_layers.py tests/gui/test_routes.py`：**53 passed**。
- `uv run pytest tests/`：**701 passed, 8 skipped**；`ruff check` 触及文件通过。

## 设计语义

- **限位唯一规则不变**：Z 方向唯一保护 = RobotService `_check_z_lower`（运动目标位姿 z ≥ `z_lower_m`，越界抛 ValueError 中止、不钳位），nudge 走 `move_to` 自然受此规则约束。
- **nudge 不再有自己的限幅**：对齐环节的 Z 微调量由现场操作者判断，层内不再叠加会话级累计限幅。
- **`base_flange_z` 随限幅一起删除**：该会话字段仅作为限幅基准存在，无其他消费者，不保留。

## 遗留

- 无。
