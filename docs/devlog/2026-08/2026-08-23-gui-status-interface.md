# 2026-08-23 GuiServer 状态面板接口化（issue #788）

#685 长线第三块：将 gui 域状态面板相关私有接口公开化，随同 PR 解锁 7 个测试文件
的生产 `._` 私有断言。前两块先例：PR #779 公开化+构造注入、PR #787 序列化+additive 公开面。

## 修改文件

### 生产

| 文件 | 要点 |
| --- | --- |
| `src/embodied_agent/gui/server.py` | `run_precheck()`（原 `_run_precheck`）、`probe_services_once()`（原 `_probe_services_once`）公开化；新增 `service_status_items()` 只读快照并**删除冗余 `_status_items` 缓存**（monitor 单一事实源），原三处写点（投影/预检/单轮探活）改为经 monitor 快照同源可见；新增构造参数 `emit=None`（缺省 = 内部 sio 调度，`TaskImagePresentationService` 同源接线）；新增 `set_health_probes(...)` 探活覆写 seam（经 `_health_probe_overrides` 迟绑定求值，未覆写项保持 ctx 适配的 issue #398 语义）；新增 `record_eai_box_heartbeat(seen_at)` 公开 seam |
| `src/embodied_agent/health.py` | `SystemHealthMonitor.__init__` 新增 `health_client=None` 参数（注入 http client；None 时首次语音 HTTP 检查惰性 `new_client()`，原 :184 语义保留）；仅此一处，防抖/decisive/幂等语义零改动 |
| `src/embodied_agent/gui/log_ingest.py` | 新增模块级公开纯函数 `parse_ingest_message()`（提取自 `LogIngestServer._parse`：bytes 解码 + JSON 解析 + normalize_entry + 坏消息降级纯文本）；`_handler`→`handle_ws`、`_persist`→`persist`、`_path`→`current_log_path` 公开只读属性，`handle_ws` 复用 `parse_ingest_message` 变薄 |
| `src/embodied_agent/gui/log_tail.py` | 新增模块级公开纯函数 `latest_log_file(log_dir, prefix)`（原 `FileLogTail._latest_file`：glob + mtime + 文件名 tie-break + 排 console_*）；`FileLogTail._tick` 改调模块函数，删 `_latest_file` 不留转发层 |
| `src/embodied_agent/gui/log_reader.py` | `_infer_agent_level` → `infer_agent_level` 公开纯函数，调用点同步 |
| `src/embodied_agent/gui/api/agent.py` | `/precheck` 路由 `gui._run_precheck()` → `gui.run_precheck()`（跨文件生产消费方之一） |
| `src/embodied_agent/gui/api/speech.py` | C 类 `_box_health` → `box_health`（保留「可补丁 seam」docstring 与注释） |
| `src/embodied_agent/gui/api/eai.py` | C 类 `_ssh` → `ssh`（4 处调用点同步） |

### 测试（7 个文件，生产私有断言归零）

`test_service_status.py`、`test_precheck.py`、`test_log_viewer.py`、`test_health_monitor.py`、
`test_log_heartbeat.py`、`test_log_ingest_timestamp.py`、`test_inference_location.py`。

### 文档

`src/embodied_agent/gui/AGENTS.md`（状态面板公开接口面 + 日志域公开函数描述同步，事件表零变化）、
本开发日志。

## 功能点

- 状态条读取统一走 `service_status_items()`（monitor 快照），「预检与状态条同源」测试保持绿。
- 测试探活注入从 `gui._orchestrator.ctx.*.probe` 换绑改为 `set_health_probes(...)` 公开 seam；
  「重复调用读缓存不重探」两断言落到注入 probe 上，`assert_awaited_once` 与文案/计数全保留。
- Socket.IO 事件名/字段零变化（health.snapshot/state.update/log.entry/task_image.* 载荷不变）；前端零改动。

## 测试结果

- 7 个受影响测试文件：73 passed。
- gui 域全量：304 passed。
- 全量验证见交付报告（ruff + pytest tests/ 全量）。

## 遗留问题 / 下一步

- 已登记 #789 不做：休眠 Socket 事件清理、box_health/_ssh 组合根注入化、`persist` 句柄显式关闭。
- 偏离清单见交付报告：为消除 `gui._health_monitor` 私有访问（test_stale_heartbeat_is_offline），
  新增公开 Facade 方法 `record_eai_box_heartbeat(seen_at)`（`note_eai_box_activity` 委托它）。
