# 2026-08-22 退役 tools/aubo_smoke_server（#681 方向变更收口）

## 背景

issue #681 原定为「修复冒烟服务数学复刻 + ARM_REACH 漂移」，grilling 后方向变更为整包退役删除：
冒烟服务无现役生产依赖（仅 `debug robot` CLI 与测试引用），且 simulator robot_server
（`src/simulator/net/robot_server.py`）是其协议严格超集（13 条 + STOP），数学复刻与半径漂移随包消亡。

## 修改文件

**删除**

- `tools/aubo_smoke_server/` 整包（含 data/presets.json、Web 控制台）
- `src/embodied_agent/cli.py`：`debug robot` 子命令整段（`debug vm` 保留）
- `tests/embodied_agent/agent/test_aubo_smoke_server_v2.py`、`test_aubo_smoke_web.py`（冒烟自身测试，同生共死）
- `tests/embodied_agent/replay/` 整目录：三条 E2E 回放（pack2/pack4 运动数据已删后处于
  skipif 休眠态，执行数为 0，#573 本就要重写）+ conftest 全栈回放栈 + test_smoke_replay 契约测试

**迁移（服务端 aubo 冒烟 → simulator robot_server）**

- `tests/embodied_agent/agent/test_robot_client.py`：只保留客户端自身语义（惰性重连/探活/
  shield 取消/双发计数/挡位与运动档案解析）。基本命令真实环路（GETPOSE 解析、ERROR 路径、
  RELEASE 幂等双发）按非冗余判据交给 tests/simulator/test_robot_server.py 锁定，不重复。
  - `test_probe_error_response`：仿真服务端无故障注入面，改用最小 I/O 替身（只伪造线路响应）。
  - `test_cancel_inflight_transaction_still_completes`：VERY_SLOW 长路程 + 裸 socket STOP
    终结在途运动（取消处理器会等 shield 事务读完响应，不发 STOP 会卡到 30s 超时而留脏行）。
  - 连接槽计数断言（connection_count）放弃：仿真服务端多客户端，单连接槽语义不可鉴别，
    保留「探活建连 + 同连接服役业务」行为断言。
- `tests/embodied_agent/e2e/test_assembly_smoke.py`：stack fixture 换 `default_world` +
  `create_robot_server`（time_scale=100）；GETPOSE 断言改为对仿真世界法兰真值。

**文档同步**（同 commit）：根 AGENTS.md、tools/AGENTS.md、tools/README.md、CONTEXT.md
（冒烟服务/回放式测试管线/管线测试集三条目）、docs/design/00-architecture.md、03-vision.md、
04-robot.md、src/simulator/README.md（「两者并存」段改写为退役说明）、.gitignore 死规则清理。
历史文档（ADR/archive/旧 devlog）不动。

## 测试结果

- `uv run ruff check src/ tests/`：通过；ruff format：通过。
- 迁移两文件：27 passed（6.5s）。
- 全量 `uv run pytest tests/`：1796 passed, 16 skipped（59s）。
- 期间 `tests/simulator/test_e2e_assembly.py::test_assembly_six_blocks_into_matching_slots`
  在 16 并发全量跑时偶发失败一次（subprocess 读线程 UnicodeDecodeError，GBK 字节），
  单跑与复跑全量均通过，与本改动无关（本分支未动 simulator 源码）——已开 issue 登记脆性。

## 遗留问题 / 下一步

- vm_smoke_server 的回放池契约测试随 replay/ 删除而消亡；vm 回放池代码保留（一 PR 一主题），
  未来 Agent ↔ 仿真世界联动测试落地时再定其去留（方向票见新开 issue）。
- #573 方向变更：不再重采数据集重建回放套件，加 wontfix 关闭。
- 偶发脆性： simulator e2e 在 xdist 高并发下的 subprocess 编码异常，已单独开 issue。
