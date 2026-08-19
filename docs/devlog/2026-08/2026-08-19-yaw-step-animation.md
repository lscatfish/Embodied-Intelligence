# 2026-08-19 仿真器面板旋转步进过程动画（issue #553 / spec #561）

## 背景

#553（#549 收口遗留项）：面板旋转按钮（±5°/±45°，rotate_yaw）原子瞬移、无转动过程。经
grilling 达成共识（spec #561）：**后端分步真实推进**（中间帧即真实世界状态，agent 中途拍照
可见自洽半程位姿）、tray/block/card 三种 target 统一路径、恒角速度 90°/s + 0.15s 下限、
打断续转、复用 10Hz REST 轮询呈现（不上 Socket.IO，前端零改动）；拖拽平滑明确不做。

## 修改文件

- `src/simulator/world/world.py`：`rotate_yaw` 拆出 `validate_yaw_rotation`（档位 + 目标前置
  校验，失败零触碰）、`_resolve_yaw_rotation`（目标解析单一源）、`apply_yaw_delta`（任意小步
  施加原语：不档位校验、不沉降；持有拒绝/骑板随动/翻倒保持每小步生效）——`rotate_yaw` 对外
  签名与语义不变（校验 → 施加 → 沉降一次）。
- `src/simulator/web/yaw_animator.py`（新增）：`YawAnimator` 旋转步进动画执行器——停止事件 +
  墙钟步进 + 串行锁（仿 motion_executor 先例）；`rotate()` 打断续转（新请求先停在途、从当前
  真实 yaw 续转）；`stop_and_wait()` 场景级写入前置让位；常量 `YAW_ANIM_SPEED_DPS=90` /
  `YAW_ANIM_MIN_DURATION=0.15` / `YAW_ANIM_STEP_HZ=30`。
- `src/simulator/web/app.py`：`POST /api/panel/rotate_yaw` 改走 YawAnimator（请求内推进完整
  动画后返回 = 返回即到位契约不变，响应加 `interrupted` 字段）；拖拽提交（blocks/tray/cards/
  workbench move）、randomize、reset、layouts/load、扶正、重物化调参（mount POST 吸盘分支与
  reload）写世界前先 `stop_and_wait`；模块 docstring 同步（通信方案注脚改为「动画已走分步 +
  轮询呈现，Socket.IO 保留给未来更高帧率」+ 新增动画语义段）。
- `tests/simulator/test_yaw_animator.py`（新增 11 用例）：终态与原子逐字段等价、节奏实测、
  中间帧真实可读 + 每采样点骑板随动不变量（issue #553 备注「每小步保持随动不变量」）、打断
  续转（顺序 stop 与并发 rotate 两路）、busy、stop_and_wait 让位计时、校验零触碰、持有骑板
  全程不随动、block/card target。
- `tests/simulator/test_panel_ux.py`：增补「返回即到位 + interrupted:false」端点用例。

## 测试结果

- `uv run pytest tests/simulator/test_yaw_animator.py -v` → 11 passed（3.4s）
- 世界/面板回归（test_world_ops / test_panel_ux / test_panel_app / test_panel_layouts /
  test_panel_mount / test_motion_executor）→ 91 passed
- `uv run pytest tests/simulator/` 全量 → 271 passed
- `uv run ruff check` + `ruff format --check`（改动文件）→ 通过

## 遗留问题 / 下一步

- 10Hz 轮询呈现 45°/500ms ≈ 5 帧、每帧 9° 的定格感是 spec #561 已知取舍；现场观感不满意再议
  前端渲染层平滑（对轮询快照插值），Socket.IO 通道维持「未来需求」预留。
- 拖拽平滑（松手补间轨迹）spec #561 明确 out of scope。
- 动画中途吸走正被旋转的目标方块：下一小步按既有「持有中拒绝」约束抛错（端点回 ok:false），
  属明确报错语义，不静默吞掉。

## 评审修订（code-review 双轴后）

- 修复让位竞态（Spec 轴发现）：`rotate()` 原「set 停止事件 → 排队等锁 → 进锁 clear」
  序列下，已排队的旋转会清掉停止事件开播，把后到的 `stop_and_wait`（拖拽提交等场景
  写入）挡在锁外等满整段动画——改为打断代际标记：每个打断请求自增代际，已排队未
  开播的旋转被超越代际时进锁即放弃；补回归用例 `test_queued_rotate_yields_to_stop_and_wait`。
- 沉降语义收敛（Standards 轴 Duplicated Code）：「任务卡非物理实体不沉降」规则与
  `RELEASE_SETTLE_STEPS` 收敛到 `SimWorld.settle_yaw_rotation` 单一处，rotate_yaw 原子
  路径与动画结束路径共用，web 层不再携带 world 内幕。
- 移除 speculative 接口（Standards 轴 Speculative Generality）：`busy` 属性与 `stop()`
  零生产调用，删除（测试改用 `stop_and_wait` 打断）。
- spec 偏差透明记录在 #561 评论：HTTP 层「动画中读视图」断言以世界 seam 等价验证
  （TestClient 同步无法并发请求）；`interrupted` 响应字段为 `{ok,...}` 家族加法；
  `stop_and_wait` 覆盖面宽于 spec 枚举（同类场景级/对象级写入，意图一致）。

复跑：`uv run pytest tests/simulator/` 全量 271 passed；ruff check/format 通过。
