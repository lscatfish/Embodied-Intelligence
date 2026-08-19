# 2026-08-19 测试目录三块重组：tests_simulator 并入 tests/（issue #528）

分支 `refactor/528-tests-reorg`，7 笔功能提交 + 本日志。

## 背景

- 用户规划测试只保留一个根 `tests/`，按 src 三大顶层包分块；#526 已在 tests/protocol 落子，#527（simulator 子包重组）已落地，本 issue 时机成熟
- 用户烤共识四项裁决：彻底三块下移（现有 tests/ 子目录全部进 `tests/embodied_agent/`）、sim 开发后 sync 到 building、CI 拆四个 job（Agent Python / Agent 前端 / 仿真 Python / 仿真前端）、protocol 改名 `robot_protocol` 并收编 infra 直测

## 修改文件（分支 refactor/528-tests-reorg，7 笔提交）

- 目录移动（git mv 保历史）：`tests/{agent,ai,cli,data,debug,deploy,e2e,gui,infra,net,replay,speech,vision}` → `tests/embodied_agent/` 同名子目录；`tests/protocol/test_pose.py` + `tests/infra/test_robot_protocol.py` → `tests/robot_protocol/`；`tests_simulator/` 全部（16 个测试 + panel_js/ + README.md）→ `tests/simulator/`，tests_simulator 退役
- 测试代码路径修正：35 处 `__file__` parents 引用（`parents[2]`→`parents[3]` 指仓库根；`parents[1]` 语义分类处理——replay/vision 对 data 的引用因同层下移保持 `parents[1]`、infra 对根 conftest 的引用改 `parents[2]`）
- panel_js 4 个 .mjs 相对导入 `../../`→`../../../`（node 单测隐藏断点）
- `.gitignore`：`!tests/data/` → `!tests/embodied_agent/data/`；`.gitattributes`：三条 tests/data LFS 规则路径同步（62 个照片/wav LFS 指针）
- `.github/workflows/ci.yml`：四 job 重构——python job（ruff + pytest tests/embodied_agent + tests/robot_protocol，tests/conftest.py 显式纳入 lint）、sim job（ruff + pytest tests/simulator）、frontend 不变、panel_node 改路径；robot_protocol 为共用底座，其 src/tests 变更双跑 python+sim
- 文档同步 19 个 .md：tests/AGENTS.md 三块地图 + timeout 陈旧值修正（120→220）、根 AGENTS.md 目录表、src/simulator/AGENTS.md 测试段、deploy/AGENTS.md、calibration/AGENTS.md、box-inference-plan.md、deploy/linux/README.md 等（历史文档 docs/archive、docs/devlog、docs/adr、CHANGELOG、docs/handoff 不改）
- src 注释 3 处 + tools 注释 1 处测试路径引用同步；CONTEXT.md 管线测试集条目路径一行

## 测试结果

- 全量 `uv run pytest tests/ -q`：1777 passed / 16 skipped（collect 1793 = tests 原 1537 + simulator 块 256，其中 8 个为 sim 分支 #504 畸变测试）
- ruff check + format --check：345 文件全过
- `node --test "tests/simulator/panel_js/*.test.mjs"`：37/37
- LFS 验证：`git check-attr filter=lfs` 生效、62 个指针全部在新前缀下；`git log --follow` 历史贯通抽查通过
- 双轴评审（spec/standards）发现 1 major（deploy/linux/README.md 旧路径）+ 8 minor，已全部修复或论证关闭，复验全绿

## 遗留问题 / 下一步

- 本 PR 合入 sim 后需 sync sim→building（沿 #532 先例），building 侧无 504 段故合并方向干净
- sim 分支 fb14806 上 test_mount_config.py / test_renderer.py 本就不满足 ruff format --check（既有遗留，实测 Would reformat），本 PR 顺带归位格式化
- CI 新路径规则首次生效于本 PR，合入后观察四个 job 触发是否符合预期
