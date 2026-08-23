# 2026-08-24 speech/health 骨架层反向依赖清零（#815 / #814）

## 背景

2026-08-23 全量盘点发现两处规范 §6 反向 import：`config.py:10` 静态 import
`speech.endpoints`（顶层骨架层 import 领域服务层）、`health.py:17` 静态 import
`speech.health_probe`（顶层骨架层 import 领域服务层）。本日志对应两张子票：

- #815「插拔迁移：SpeechEndpoints 值对象下沉 net/——清除 config→speech 反向 import」；
- #814「插拔迁移：health 探活描述符注册表化——清除 health→speech 反向 import，加服务=登记一行」。

## 修改文件

#815：
- `src/embodied_agent/net/speech_endpoints.py`（新增）— `SpeechEndpoints` / `PC_SPEECH_HOST` /
  `SPEECH_HTTP_PORT` / `DEFAULT_SPEECH_ENDPOINTS` 下沉骨架层 net/；8765 字面量在此定义
- `src/embodied_agent/speech/endpoints.py`（删除）— 不留 re-export 转发层（ADR 0017 前例）
- `src/embodied_agent/speech/config.py` — `pc_http_port` 字段默认值改引用
  `net.speech_endpoints.SPEECH_HTTP_PORT`（speech→net 合法向下，服务绑定侧端口唯一来源语义不变）
- `src/embodied_agent/config.py`、`speech/client.py`、`gui/api/speech.py`、
  `gui/ops/speech_box_deploy.py`、`gui/ops/speech_location.py` — 消费方 import 直连新位置
- `tests/embodied_agent/net/test_speech_endpoints.py`（新增）/
  `tests/embodied_agent/speech/test_speech_endpoints.py`（删除）— 测试随模块归属迁移（#815 裁决点①）
- `tests/embodied_agent/gui/test_speech_location_switch.py` — import 改直连新位置
- `deploy/` — grep 核对无 `endpoints` 同名引用（仅 .env/README 的 8765 字面量，属部署侧不同概念），零改动

#814：
- `src/embodied_agent/speech/health_probe.py` — 新增 `make_speech_probe` 适配器工厂与
  `SpeechProbe`（WS 已连接捷径 + HTTP 兜底两段式语义整体自 health.py 迁入，httpx client 生命周期随迁入）
- `src/embodied_agent/health.py` — 定义 `ProbeDescriptor`；构造改收 `probes: Mapping[ServiceId, ProbeDescriptor]`；
  删 speech import、删 `health_client`/`config` 参数；`_refresh_once` 按 `SERVICE_ORDER` 遍历描述符表；
  `close()` 连带关闭描述符声明的资源；防抖/decisive 轮隔离/看门狗/被动心跳/transition 日志逐位保持
- `src/embodied_agent/gui/server.py` — 组合根装配 probes 表（`_build_health_probes`），
  `set_health_probes` 覆写 seam 语义保持（键即 service_id，迟绑定求值不动）
- `tests/embodied_agent/gui/test_health_monitor.py` — 改经描述符表装配断言（接口断言，不锁 `_refresh_once` 分支）
- `tests/embodied_agent/speech/test_health_probe.py` — 新增 `TestMakeSpeechProbe` 锁适配器两侧
  （WS 捷径不发 HTTP / 未连接走 sync 探活 / 惰性建 client / close 释放且幂等）

文档（同批 commit）：
- `src/embodied_agent/speech/AGENTS.md` — endpoints 条目摘除、health_probe 补适配器条目、端口约定改指 net
- `src/embodied_agent/AGENTS.md` — net 新增 speech_endpoints 条目、health.py 条目补描述符注册表说明
- 根 `AGENTS.md` — 顶层骨架行补 net/health 两票说明
- `src/embodied_agent/gui/AGENTS.md` — 装配面说明更新（描述符表 / make_speech_probe / 新增服务两步骤）
- `docs/devlog/2026-08/2026-08-24-speech-health-骨架依赖清零.md`（本文件）

## 新增/变更的功能点

### #815 值对象下沉（依赖方向合法化）

- `SpeechEndpoints` 零 I/O 纯值对象随依赖方向下沉到骨架层 `net/speech_endpoints.py`，
  与 tcp_line_client/http 同层；speech 与 config 均**向下**消费。
- 端口单源方向翻转：字面量 `SPEECH_HTTP_PORT = 8765` 住进 net 模块，
  `SpeechConfig.pc_http_port` 字段默认值引用它（类元数据，不读 .env，语义不变）。
- 不留 re-export：`speech/endpoints.py` 整文件删除，`grep "speech\.endpoints|speech/endpoints" src/ tests/` 零残留。

### #814 探活描述符注册表化

- `ProbeDescriptor`（evidence_source: Literal["active_probe","connection"] + async probe callable
  + 可选 close 钩子）；monitor 构造改收 `probes` 映射表，不再逐服务列参数，
  组合根给全 robot/vision/speech/ai 四项（eai_box 维持 `record_heartbeat` 被动心跳特例，无描述符）。
- speech 两段式探活（WS 已连接捷径 + HTTP 兜底）整体迁入 `make_speech_probe` 适配器：
  `connected` 注入 + `url` 注入，httpx client 惰性创建（共享 SSLContext，issue #355）并随
  `close()` 释放；monitor 不再持 `_health_client`。
- `_refresh_once` 的 `_active` 三处调用与 speech 专用分支统一为按描述符执行：
  active_probe 型返回 bool（消息随描述符 ok/fail 文案走），自持消息型返回 `(ok, message)`
  元组（speech）；异常口径逐位保持（active_probe 型「无响应（{exc}）」、connection 型「探活异常: {exc}」）。
- 新增服务 = `SERVICE_ORDER` 一行 + 组合根登记一个描述符（两步骤说明写入 src/embodied_agent/AGENTS.md 与 gui/AGENTS.md）。

## 测试结果

- `uv run pytest tests/embodied_agent/net/test_speech_endpoints.py tests/embodied_agent/gui/test_speech_location_switch.py tests/embodied_agent/gui/test_inference_location.py`：31 passed
- `uv run pytest tests/embodied_agent/gui/test_health_monitor.py tests/embodied_agent/speech/test_health_probe.py tests/embodied_agent/gui/test_service_status.py tests/embodied_agent/gui/test_precheck.py`：42 passed
- 全量：`uv run pytest tests/` 全绿（见下）
- `uv run ruff check src/ tests/` 通过、`uv run ruff format src/ tests/` 无改动

## 遗留问题或下一步计划

- `docs/design/13-pluggable-agent-remaining.md` 的盘点表与 `2026-08-14` 历史 devlog 仍含旧
  `speech/endpoints` 引用（历史记录，非活引用；不在本次白名单内，未改）。
- 9000 WS / 8081 日志 ingest / 部署包 .env 模板占位值不在 `SpeechEndpoints` 收编边界内（ADR 0008 不变）。
- eai_box 被动心跳不改为主动探活（架构事实，非 #814 范围）。
