# 2026-08-23 部署器构造注入公开化（#805）

## 背景

#805 承接 #790 波 3（deploy-seams）的插拔化治理：两部署器（`EaiBoxDeployer` /
`SpeechBoxDeployer`）的 SSH 客户端改构造注入（duck-typed `ssh_client=None`），
并把仍为私有的 `_SKIP_NAMES` / `_ensure_pc_proxy` / `_install_service` / `_transfer`
公开化，测试按 tests/AGENTS.md 核心纪律 2「断言只走公开接口」同 PR 解锁
（规范锚点 4）。文件面零重叠，不触碰 vision 等其他 worktree。

## 修改文件

- `src/embodied_agent/gui/ops/eai_deploy.py` — 构造注入 + close 只关自建 + 四名公开化
- `src/embodied_agent/gui/ops/speech_box_deploy.py` — 构造注入 + close 只关自建 +
  import/调用点同步改名（`_ensure_pc_proxy` / `_SKIP_NAMES` / `_install_service`）
- `tests/embodied_agent/deploy/test_eai_deploy.py` — 2 处 `_client` 清零改注入 +
  `_install_service` / `_transfer` 公开化 + `_SKIP_NAMES` / `_ensure_pc_proxy` 公开名
- `tests/embodied_agent/deploy/test_speech_box_deploy.py` — 1 处 `_client` 清零改注入 +
  `_install_service` 公开化
- `tests/embodied_agent/gui/test_speech_box_deploy.py` — 仅 :247 一行 monkeypatch 目标
  `_ensure_pc_proxy` → `ensure_pc_proxy`
- `docs/devlog/2026-08/2026-08-23-deployer-injection.md` — 本文档

## 新增/变更的功能点

### 生产：eai_deploy.py / speech_box_deploy.py（语义零变化）

- 两部署器构造新增 keyword-only `ssh_client=None`（duck-typed），存入 `self._client`；
  `deploy()` 仅当 `self._client is None` 时自建 paramiko + connect（SSH 连接失败早退分支
  保留在自建路径，`import paramiko` 随之收进自建路径——注入路径不依赖 paramiko）。
- **close 语义（定死）**：`deploy()` finally 只关自建客户端；注入客户端生命周期归调用方。
  注释写明裁决理由——deployer 一次性对象，与 #788 monitor 长生命周期"连注入也关"不同。
- `_install_service` → `install_service()`（两部署器）、`_transfer` → `transfer()`
  （仅 `EaiBoxDeployer`；`SpeechBoxDeployer` 的 `_transfer_code` / `_sync_models` 不动）；
  `deploy()` 内调用点同步。
- `_SKIP_NAMES` → `SKIP_NAMES`、`_ensure_pc_proxy` → `ensure_pc_proxy` 公开化
  （speech_box_deploy.py:19 import 同步，域内调用点同步）。

### 测试改写（8 处，敏感度不降）

- 3 处 `deployer._client = ...` → 构造注入 `ssh_client=...`（test_eai_deploy ×2、
  deploy/test_speech_box_deploy ×1）
- 2 处 `deployer._install_service()` → `deployer.install_service()`；1 处 `deployer._transfer()`
  → `deployer.transfer()`
- `_SKIP_NAMES` / `_ensure_pc_proxy` import 与调用点、gui :247 monkeypatch 目标 → 公开名
- 断言零删减；`_fake_ssh_client` / FakeSftp / MagicMock 假件保留

### 明确不做（已登记 #805 评论）

`_fake_ssh_client` 重复收敛 testkit；gui 目录 test_speech_box_deploy 的
`_prepare_pc_proxy` / `_verify_health` patch；文档不对称；结构分化收敛。

## 测试结果

- `uv run pytest tests/ -v` 全绿（重点 deploy/gui 两域相关测试）
- `uv run ruff format src/ tests/` / `uv run ruff check src/ tests/` 全过

## 遗留问题

- `src/embodied_agent/gui/ops/speech_service.py:28` 注释仍提及旧私有名 `_ensure_pc_proxy`
  （不在 #805 文件面白名单内，未改动）；建议随 #805 收尾或另开小票把注释名改公开。
