# 2026-07-31 PR136 后审核修复与 Lua 脚本改名

## 修改文件

- `src/embodied_agent/robot/lua/robot_tcp_server.aubo`（由 `0731LYX_SuperCode.aubo` 改名）
- `src/embodied_agent/robot/speed.py`
- `src/embodied_agent/robot/client.py`
- `src/embodied_agent/robot/service.py`
- `tests/agent/test_robot_tcp_server_script.py`（由 `test_0731_lyx_supercode_script.py` 改名）
- `tests/agent/test_robot_service.py`
- `docs/design/04-robot.md`
- `AGENTS.md`

## 功能变更

PR #136 后审核（Standards / Spec 双轴）发现的修复项，全部在本分支 `fix/pr136-review-followups` 落地：

- Lua 脚本改名 `0731LYX_SuperCode.aubo` → `robot_tcp_server.aubo`：稳定功能名，不再随日期/人员变动；
  `AGENTS.md` 原有引用随之恢复准确，并补充「运动命令含可选速度挡位字段」。
- `speed.py` 新增 `PickPlaceSpeeds` 冻结数据类（hover/descend/ascend 三挡 + `normalized()`），
  `pick_at()`/`place_at()` 签名由三个独立挡位参数收拢为 `speeds: PickPlaceSpeeds | None = None`，
  消除三参数结伴与三行 `normalize_speed_gear` 重复（Data Clumps）。
- `client.py` 七个运动方法的「normalize + 拼 `,{gear}`」收拢为私有 `_send_motion(args, speed_gear)`，
  协议格式不变（Duplicated Code）。
- Lua `normalize_speed_gear` 增加 strip：CRLF 直连客户端挡位字段带 `\r` 等空白不再被误判非法。
- 测试补齐 `place_at` 自定义三挡传递与非法挡位预校验用例（规格验收项 8 的 `place_at` 半边）；
  `pick_at` 对应用例适配新签名。
- `docs/design/04-robot.md` 文件结构树补入 `speed.py`（本 PR 遗漏）与 `waypoint.py`（更早遗漏），
  现役脚本名、pick/place 签名同步更新。

## 测试结果

- 聚焦回归：
  `.venv/Scripts/python.exe -m pytest tests/agent/test_robot_client.py tests/agent/test_robot_service.py tests/agent/test_robot_tcp_server_script.py tests/agent/test_aubo_smoke_server_v2.py tests/agent/test_agent_flow.py -q`
  — `104 passed`。
- 静态检查：
  `ruff check src/embodied_agent/robot/ tests/agent/test_robot_service.py tests/agent/test_robot_tcp_server_script.py`
  — `All checks passed!`。

## 遗留

- 业务层（`agent/`、`cli.py`）尚无调用方传挡位，全部走默认 MEDIUM；业务接线见 issue #138。
- `docs/superpowers/specs/` 与历史 devlog 中的旧脚本名属 dated 历史记录，不回改。
- `SPEED` 命令语义自 PR #136 起为临时覆盖：下一条运动命令会按挡位重设速度。
