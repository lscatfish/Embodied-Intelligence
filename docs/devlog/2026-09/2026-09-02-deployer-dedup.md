# 2026-09-02 部署器骨架去重（issue #1074）

## 变更内容

- 核实 issue #1074 属实：`EaiBoxDeployer`（`gui/ops/eai_deploy.py`）与 `SpeechBoxDeployer`
  （`gui/ops/speech/box_deploy.py`）的 `__init__`/`steps`/`deploy()` 编排/`_run`/`_step`/
  `_prepare_pc_proxy`/`_stop_pc_proxy`/`_write_env`（仅 grep 模式差）/`install_service`
  （仅 `systemctl_cmd` 写法差、生成命令逐字相同）/`_enable_linger` 逐行重复约 90~120 行，
  模块级 `SKIP_NAMES`/`PC_PROXY_PORT` 双份；违反「同一功能禁止重复实现（强制）」。
- 收敛：`eai_deploy.py` 新增 `_SshDeployerBase` 基类承载公共骨架（SSH 连接、PC 代理探测与
  拉停、命令执行与步骤记录、transfer 的 SFTP 生命周期、写 .env、systemd 安装、linger、
  deploy() 编排、`systemctl_cmd` 方法、`_put_normalized`/`_transfer_skipped` 单点）。
  两部署器只登记差异点：
  - 模板字段：`SERVICE_NAME`/`PEER_SERVICE_NAME`/`UNIT_TEMPLATE`/`REMOTE_DIR_NAME`
    （必填），`SETUP_TIMEOUT`（600/900）、`ENV_GREP_KEYS`（HOST|PORT[|PROVIDER|ENGINE]）、
    `SUCCESS_MSG`、`TRANSFER_STEP_NAME`/`TRANSFER_COUNT_LABEL`（带缺省）；
  - 钩子：`_upload_entries()`（部署包条目枚举，必填）、`_mkdir_cmd()`（speech 扩展
    engines/模型目录）、`_sync_extras()`（模型增量同步，可选增强件）、
    `_verify_health()`（盒子 /health 验证，可选增强件）。
- 基类放 `eai_deploy.py` 的原因：`box_deploy.py` 已依赖该模块（原 `ensure_pc_proxy`
  导入），独立新模块会与 PC 代理辅助函数形成环形导入；且外部接缝零改动——
  `api/eai.py`、`ops/speech/location.py` 导入两模块 `SERVICE_NAME`，
  `deploy/linux/remote_deploy.py` 导入两模块 `UNIT_TEMPLATE`，`ops/speech/service.py`
  导入 `find_uv`/`port_open`/`spawn_with_file_log`/`tail_file`，全部原位保留。
- 删除 eai_deploy 模块级 `systemctl_cmd()`（仅测试消费），能力并入基类方法
  `systemctl_cmd(action)`；box_deploy 删除与基类重复的 `SKIP_NAMES`/`PC_PROXY_PORT`
  常量与重复骨架方法。deploy/ 部署包结构零改动（仅消费模块级 `UNIT_TEMPLATE` 常量）。
- 测试同步：`test_eai_deploy.py` 的 `test_systemctl_cmd` 改走实例方法；新增
  `test_deploy_full_flow_step_sequence` 锁 bridge 步骤序列与完成文案（防基类可选钩子
  给 bridge 加步骤）；`test_speech_box_deploy.py` 删除冗余的模块级 `ensure_pc_proxy`
  打桩（同测试已打桩 `_prepare_pc_proxy`），并补 setup.sh timeout=900 断言锁安装窗口
  差异点。
- 文档同步：`gui/AGENTS.md` ops/ 行登记 `_SshDeployerBase`（公共骨架唯一实现，禁止
  复制第三份）与 `SpeechBoxDeployer` 差异点。

## 测试结果

- `uv run ruff format --check src/embodied_agent/ src/robot_protocol/ tests/embodied_agent/ tests/robot_protocol/ tests/conftest.py`：通过（377 files already formatted）。
- `uv run ruff check`（同范围）：通过（All checks passed）。
- `uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1781 passed, 17 skipped（既有跳过项），CI 关闭期本地等效门禁全绿。
- 附带冒烟：`deploy/linux/remote_deploy.py` 导入执行验证（消费两模块 `UNIT_TEMPLATE` 接缝完好）。

## 遗留问题 / 下一步

- `deploy/linux/remote_deploy.py`（CLI）是同一部署流程的第三处实现（#1074 附注），
  是否收编进 `_SshDeployerBase` 需单独评估（它是 subprocess+scp 形态、非 paramiko，
  且 deploy/ 目录有自包含纪律），不在本票范围。
- sudo 密码内插问题（#1072）后续在基类 `_enable_linger` 单点修复即可，两部署器同享。
