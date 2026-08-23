# 2026-08-23 speech 域插拔化治理：C 类模块函数 + manager 实例私有公开化（#790 波 3）

## 背景

#790 按 #685 长线解锁工程切 3 波。本波（波 3，与其他波文件面零重叠）处理
`gui/ops/eai_deploy.py` 与 `gui/ops/speech_service.py` 的 C 类模块函数 patch
（`_port_open`×7/`_find_uv`×4/`_spawn_with_file_log`×3/`_tail_file`×1，全部是 I/O
边界行为替身、无装配接线锁）与 manager 实例私有访问（`_proc`×2/`_find_pid_by_port`×2/
`_health_ready`×2/`_health_status`×1），按 tests/AGENTS.md 核心纪律 2「断言只走公开接口」
同 PR 解锁（规范锚点 4）。两文件无 deploy 副本，零同步风险。

## 修改文件

- `src/embodied_agent/gui/ops/eai_deploy.py` — 四模块函数去下划线公开化 + 内部调用点同步
- `src/embodied_agent/gui/ops/speech_service.py` — 三方法公开化 + `proc` 只读 property
- `tests/embodied_agent/speech/test_speech_service_manager.py` — 15 处 C 类 patch 改公开名
  + 5 处实例私有改公开（敏感度不降）
- `tests/embodied_agent/deploy/test_eai_deploy.py` — patch 路径与 import/调用点改公开名
  （断言逻辑不动）
- `docs/devlog/2026-08/2026-08-23-deploy-seams.md` — 本文档

## 新增/变更的功能点

### 生产：eai_deploy.py 四函数公开化（语义零变化）

- `_spawn_with_file_log` → `spawn_with_file_log`
- `_tail_file` → `tail_file`
- `_port_open` → `port_open`
- `_find_uv` → `find_uv`
- 全部内部调用点同步改名：`_ensure_pc_proxy` 内 `port_open`×2/`find_uv`/
  `spawn_with_file_log`/`tail_file`×2
- `_systemctl_cmd`/`_ensure_pc_proxy`/`_SKIP_NAMES`/类私有方法保持私有（不在公开化清单内）

### 生产：speech_service.py 公开化（语义零变化）

- `_find_pid_by_port` → `find_pid_by_port()`（netstat/lsof 反查，含 #711 GBK 容错逻辑不变）
- `_health_ready` → `health_ready()`（就绪判定唯一实现仍是 health_probe.py，#410）
- `_health_status` → `health_status()`（内部单源 health_probe 逻辑零变化）
- `_proc` → `proc` 只读 property（getter + setter，消费者只读；写入经 start/stop 生命周期，
  测试经 setter 注入——对齐 speech/bridge.py `ws`/`bridge_ws` 同款先例）
- 内部 `_stop_proc`/`_kill_by_port` 保持私有
- 既有公开面 `start/stop/status/is_running/url` 签名语义零变化

## 测试改写（22 处，敏感度不降）

### test_speech_service_manager.py

- C 类 15 处 patch 目标改公开名：`...speech_service.port_open`×7/`find_uv`×4/
  `spawn_with_file_log`×3/`tail_file`×1
- 实例私有 5 处改公开：`manager._proc`×2 → `manager.proc`（注入 + 断言清空）、
  `manager._find_pid_by_port` 替换/直调×2 → `find_pid_by_port`、
  `patch.object(manager, "_health_ready")`×2/`"_health_status"`×1 → 公开名
- 既有豁免注释按新名目更新措辞：`test_stop_terminates_and_kills` docstring 的
  `_find_pid_by_port` I/O 边界桩说明改 `find_pid_by_port`（桩仍是 I/O 边界替身）；
  `test_find_pid_by_port_tolerates_gbk_bad_bytes` 的 gbk 容错锁注释保留
  （#711/#700/#714 语义注释、透传生产 kwargs 不变）；#685 登记的豁免条目随 PR 核销

### test_eai_deploy.py

- L189-190 patch 路径 `eai_deploy._port_open`/`_find_uv` → 公开名
- import/调用点跟随改名（`_spawn_with_file_log`/`_tail_file`/`_port_open` 的引用），
  断言与测试逻辑一律不动

## 测试结果

- 交付前全量：`uv run ruff format` → `ruff check` → `uv run pytest tests/ -v` 全绿
- 相关文件 `tests/embodied_agent/speech/`、`tests/embodied_agent/deploy/`、
  `tests/embodied_agent/gui/` 均绿

## 遗留问题或下一步计划

- `docs/design/08-gui.md`（:327/:336）、`docs/design/05-speech.md`（:197/:330）仍以旧名
  `_spawn_with_file_log` 描述当前接口，属白名单外文档、本波未改，建议后续文档同步或评审裁定；
  历史 devlog（2026-07、2026-08-14/22）中的旧名引用为历史记录，不回改
- `remote_deploy.py` 仅 import `UNIT_TEMPLATE`，未消费本批函数，确认零牵动
- 波 2（SpeechPipeline 双副本 + 音频面）由其他代理负责，本波不做
