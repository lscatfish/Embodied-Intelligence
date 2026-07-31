# 2026-08-01 修复硬件全离线时 Web GUI 卡死（连接冷却 + 探活 httpx.Client 复用）

## 背景与根因

现场硬件全离线（机械臂 / VM / 语音服务均不可达）时，GUI 页面 F5 刷新极慢，"重新检测" 等按钮点击后几十秒到几分钟无反馈。

根因 1：**Windows 上 asyncio TCP connect 到不可达 IP 时 `wait_for` 封顶不生效**（IOCP connect 不可取消），每次重连实际等内核 21s 超时。`ArmMovePanel` 以 250ms 周期轮询位姿，且基类使用锁内惰性重连、无连接冷却，结果请求按 21s/个 串行消化、无界积压，实测单请求排队时长从 21s 线性涨到 567s。

根因 2：**语音健康检查（`gui/server.py`）与大模型探活（`ai/client.py`）每次新建 `httpx.Client`**，`ssl.create_default_context()` 会枚举 Windows 证书存储，本机实测单次约 700ms，多线程并发劣化至 1s+。状态条看门狗 3~6s 一轮持续消耗线程池，进一步拖慢请求响应。

## 修改文件

- `src/embodied_agent/net/tcp_line_client.py`
  - 新增连接冷却常量 `_CONNECT_COOLDOWN_S = 5.0`。
  - 新增 `_connect_blocked_reason()`：锁外预检 / 锁内复检，连接中或冷却中返回原因文案，否则 `None`。
  - `_open()` 失败或被取消时记录冷却时间戳；连接成功时清空冷却。
  - `_send_locked()` 在进锁前先做锁外快速失败，避免冷却期请求排队。
  - `disconnect()` 与 `apply_config` 换地址时调用 `_clear_cooldown()`：手动断开 / 新地址不背旧地址的冷却。
- `src/embodied_agent/robot/client.py`、`src/embodied_agent/vision/vm_client.py`
  - `apply_config` 切换 host/port 时显式调用 `_clear_cooldown()`。
- `src/embodied_agent/ai/client.py`、`src/embodied_agent/gui/server.py`
  - 探活 / 语音健康检查改为实例级 lazy 复用 `httpx.Client`（URL 与 timeout 逐请求指定），不再每次新建 Client。
- `tests/net/test_tcp_line_client.py`
  - 新增 `TestConnectCooldown` 6 个用例。
  - 既有 `test_lazy_reconnect_inside_lock` 显式调用 `_clear_cooldown()`。
- `tests/agent/test_robot_client.py`
  - 两个重连用例显式调用 `_clear_cooldown()`。
- `tests/ai/test_ai_probe.py`
  - mock 断言探活 `get` 调用使用逐请求参数 `timeout=2.0`。

## 功能变更

- 离线后 5s 冷却期内，所有请求在锁外即快速失败，不再触发真实 TCP connect。
- 并发请求共享"连接中"结论：任意时刻最多只有一次真连（单飞），其余请求快速失败。
- 连接成功、手动 `disconnect()`、`apply_config` 换地址时清除冷却。
- 大模型 / 语音健康检查复用同一个 `httpx.Client`，消除高频重建带来的证书枚举开销。

## 验证结果

- 全量测试：`790 passed, 8 skipped`；`ruff check` / `ruff format` 通过。
- 重启 serve 实测（硬件全离线）：
  - `POST /api/precheck` 2.2s（修复前几十秒到几分钟）。
  - 并发 10 个位姿请求：9 个 0.2s 快速失败，仅 1 个 21s 单飞真连（修复前排队 21s×N）。
  - 首页 API 均在 ~0.2s 返回。
- 日志确认新行为：轮询报错变为 `离线冷却中（5s 后重试） (0ms)` / `连接进行中 (0ms)`，每个冷却周期仅出现一次 21s 内核超时。

## 遗留问题

- 硬件全离线时启动 `establish` 仍会一次性等待 21s 内核超时（首次真连不可避免；硬件在线时秒连）。
- 修复前 serve 进程曾出现 8080 停止监听但进程仍存活的僵死态（疑似请求积压拖垮后 uvicorn 内部关闭的次生现象），修复后需现场持续观察是否复现。
