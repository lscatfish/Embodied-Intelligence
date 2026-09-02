# 2026-09-02 CLI 部署器收编对齐 + sudo 密码 stdin 通道（issue #1294）

## 变更内容

### GUI 侧（src/embodied_agent/gui/ops/）

- `eai_deploy.py`：
  - #1072 修复：`_run` 不再丢弃 `exec_command` 的 stdin 通道（支持 `stdin_data` 经通道写入并关闭写方向）；`_enable_linger` sudo 分支命令串只留 `sudo -S loginctl enable-linger <user>`，密码经 stdin 写入——含 `$`/`;`/引号等元字符的密码不再破坏命令语义。root 分支与 `show-user` 验证不动。
  - 提取 CLI 复用的模块级共享件：`normalize_crlf`（CRLF→LF 归一单源）、`iter_dist_entries`（部署包条目范围唯一来源：顶层 + engines/，跳过 venv/logs/pycache/pid/pyc/pyo）、`stop_proxy_proc`（代理进程关闭，基类与 CLI 共用）；删除失去调用方的 `_transfer_skipped`。
- `model_sync.py`：`sync_models` 传输后端参数化（duck-typed 协议 read_json/ensure_dir/upload/write_text），编排（decoder 哈希校验 → diff → 传输收集失败 → 全部成功才回写 manifest）单源；新增 `SftpSyncBackend`；删除 `read_remote_manifest`/`_ensure_remote_dir`（容错收进编排层 `_read_manifest_safe`）。
- `speech/box_deploy.py`：`_upload_entries`/`_sync_extras` 改用共享件；健康验证输出渲染提取为 `render_health_step_output`（GUI 步骤与 CLI 输出共用）。

### CLI 侧（deploy/linux/remote_deploy.py，对齐不并类）

- 网络策略（行为变更）：删除 `--proxy` 选项，deploy 一律强制走 PC 代理（:18080 单源）；自动拉起（复用 `ensure_pc_proxy`）、部署结束（finally）只关本次拉起的进程；代理拉不起直接中止，不回退直连。
- 流程对齐基类：补互斥步骤（`disable --now` 对端 `|| true`，#237）；linger 保持终端交互 sudo 但执行后验证 `show-user` 生效（不再静默，软失败退出码 1）；speech 健康验证从盒子本机 curl 改为 PC 侧 `probe_speech_health_sync`（#410 单一来源）。
- 传输对齐：`scp -r` 整目录直传改为按 `iter_dist_entries` 条目范围 + `normalize_crlf` 归一暂存后整树 scp（保留权限位）。
- 模型同步：自拼 ssh/scp 循环收编为 `ScpSyncBackend`（协议对齐 `SftpSyncBackend`），复用 `sync_models` 编排，CLI 由此补上此前缺失的 decoder 哈希校验。
- deploy 改为 `DeployTask` 任务对象（软失败收集 + finally 关代理）；status/logs/start/stop/restart/uninstall 运维子命令不变。

### 顺手修复的两个存量 bug

- CLI 模型目录双层拼接：`sync_models_cli` 旧实现拼出 `~/MyProj/MyProj/speech_models`（与文档/GUI 的 `~/MyProj/speech_models` 不符），收编后自然消除。
- CLI 模型增量从未生效：旧 `_remote_manifest` 用未捕获输出的 `subprocess.run`，`proc.stdout` 恒 `None` → 恒判空 manifest → 恒全量重传（~1GB）；`ScpSyncBackend.read_json` 捕获输出后增量真正生效。

### 文档

- `deploy/linux/README.md`：一键部署章节改为强制 PC 代理口径（删"远程有外部网络直连"示例与 `--proxy` 说明）。
- `deploy/AGENTS.md`、`src/embodied_agent/gui/AGENTS.md`、`tests/embodied_agent/deploy/AGENTS.md` 同步条目。

## 测试

- 新增 `tests/embodied_agent/deploy/test_remote_deploy.py`（importlib 按路径加载，4 用例）：强制代理注入/互斥/linger 验证/代理生命周期/暂存归一与过滤、speech 模型后端与单层目录 + PC 侧健康探测 URL、linger 软失败退出码、`ScpSyncBackend` 协议与目录去重。
- `test_eai_deploy.py` 新增 `test_deploy_sudo_linger_password_via_stdin_not_command`（锁命令串不含密码 + stdin 收到 `b"p\n"`）。
- `tests/embodied_agent/gui/test_speech_box_deploy.py`：`_fake_paramiko` stdin 打桩 None → MagicMock；`sync_models` 调用适配 backend 参数。
- CI 等效本地全量：`ruff format --check` / `ruff check` 通过；`pytest tests/embodied_agent/ tests/robot_protocol/ -n 4` → **1841 passed, 17 skipped**。

## 遗留

- 真机（EAI_BOX）端到端验证未做（本会话无盒子环境）；重点验证项：强制代理路径下 setup.sh、linger 交互 sudo、PC 侧 /health 探测。
- `--no-start` 路径未单独单测（低价值，行为简单跳过启动与验证）。
