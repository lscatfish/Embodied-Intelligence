# 2026-08-24 deploy 收敛：bridge_dist 内联 `_WsLogPushSink` 旧版漂移修复（issue #800）

分支：`fix/800-bridge-dist-sink-drift`

## 背景

issue #800（#790 波 2 施工发现）：`deploy/linux/bridge_dist/eai_bridge.py` 内联的
`_WsLogPushSink` 仍是旧版实现——0.1s 忙轮询、无 sender task 引用、无显式 `stop()` 生命周期，
与 `src/embodied_agent/speech/eai_bridge.py`、`deploy/linux/speech_dist/log_push.py` 两处
新版 sink（#420 内联退避对齐）不一致，属 #420 之前的漂移残留。

## 修改点

### `deploy/linux/bridge_dist/eai_bridge.py`

`_WsLogPushSink` 升级为与新版一致实现：

- 消除 0.1s 忙轮询：新增 `_new_entry` / `_stop_event` 事件信号，`next_entry()` 空队列时
  挂起等待（可被新条目或停止信号唤醒），取代旧版 `get_nowait` + `sleep(0.1)` 轮询；
- 补 sender task 引用：`start()` 记录 `self._sender_task`，新增 `started` / `queue_size`
  只读快照与显式 `stop()`（set 停止事件 + 唤醒 + cancel + 等待退出，幂等）；
- 退避语义对齐：`_sender` 断线指数退避（1.0 起步、翻倍、10.0 封顶）内联展开，与
  `backoff.py::Backoff` 默认值及 speech_dist/log_push.py 完全一致；退避等待可被停止信号打断；
- `__call__` 入队后 set `_new_entry` 唤醒 sender。

保持自包含（不 import src/）：与 speech_dist/log_push.py 同款内联退避，仅 source 字段
（`"eai_box"`）与类名（`_WsLogPushSink`）不同。

另：import 块按 ruff isort 排序修正（裸本地 import 归类 third-party，与 numpy/loguru 同区
字母序）——基线上该文件即存在 I001 报错，随本次改动一并机械修正（deploy/ 常规被 ruff
`exclude`，仅显式路径检查时暴露）。

### 测试：`tests/embodied_agent/deploy/test_bridge_dist_log_sink.py`（新增）

与 `test_box_log_push.py` 对称的 box 测试，锁 #800 新语义：

- `next_entry` 空队列挂起（wait_for 短超时应超时，锁"非忙轮询"）；
- 新条目唤醒挂起中的 `next_entry` 并返回（source=eai_box）；
- `stop` 后 `next_entry` 返回 None（停止信号打断挂起）；
- `stop` 释放 sender：`started` True→False、幂等（start 后 stop 打断空队列挂起中的 sender）；
- 推送语义：sender 经 WS 推 JSON（source=eai_box）+ 队列满丢弃不阻塞。

加载隔离：bridge_dist 与 speech_dist 共享裸模块名（config/audio_io/protocol），直接
`sys.path.insert` + import 会把裸名注册进全局 sys.modules，与同 worker 的 speech_dist 测试
（test_box_speech_pipeline 等）冲突（实测 6 error）。改用 importlib 按文件路径加载
bridge_dist 模块，finally 中恢复 sys.modules/sys.path，杜绝跨测试污染。

### `deploy/AGENTS.md`

同步纪律条目补充：`bridge_dist/eai_bridge.py` 内联 `_WsLogPushSink` 同款内联退避对齐
（issue #800）。

## 三处 sink 实现对齐核对

- `src/embodied_agent/speech/eai_bridge.py::_WsLogPushSink`：用 `Backoff` 类（1.0/10.0，reset/wait）；
- `deploy/linux/speech_dist/log_push.py::WsLogPushSink`：内联退避，source=speech；
- `deploy/linux/bridge_dist/eai_bridge.py::_WsLogPushSink`（本次升级）：内联退避，source=eai_box。

speech_dist 与 bridge_dist 两处经归一化（去类名/source 值/注释）逐行对比完全一致；
src 侧差异仅为 Backoff 类 vs 内联展开（语义等价，默认值与节拍已人工核对）。

## 测试结果

- `uv run pytest tests/embodied_agent/deploy tests/embodied_agent/speech -q`：133 passed, 16 skipped；
- 全量 `uv run pytest tests/ -q`：**2003 passed, 21 skipped**；
- `uv run ruff check src/ tests/ deploy/`：All checks passed。

## 遗留问题 / 下一步

- deploy/ 常规被 ruff `exclude = ["deploy"]` 排除，本次仅因显式路径检查暴露 pre-existing
  format 债务：`deploy/linux/remote_deploy.py`、`deploy/linux/speech_dist/session.py` 两文件
  `ruff format` 不通过（非本次改动引入，也不在本次白名单内），建议另开 issue 收口。
