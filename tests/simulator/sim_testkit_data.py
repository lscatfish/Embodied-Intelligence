# SPDX-License-Identifier: Apache-2.0
"""simulator 测试数据单一事实来源（#576 手法，issue #607）。

仿真世界无航点概念：下列航点名是 building 侧 embodied_agent.robot.waypoint
生产常量值的仿真镜像（保真对齐用），受依赖方向约束（simulator 不依赖
embodied_agent）不做 import，改名时人工对齐。

命名说明：不沿用 agent 侧的 `testkit_data` 名（tests/AGENTS.md 的 step_testkit
先例）——tests/ 是扁平 sys.path（非包）；agent 目录 `tests/embodied_agent/agent/`
含空 `__init__.py`（包内模块），其 `testkit_data` 能被裸名解析靠的是多个 agent
测试文件收集期 `sys.path.insert` 挂载到共享 sys.path（非 pytest basedir prepend，
那会挂到 `tests/embodied_agent/`），而 simulator 测试模块由 pytest prepend 其
basedir——两处同为 `testkit_data` 模块名，解析完全由 sys.path 收集序决定，全量
收集时同名冲突真实存在，故加 `sim_` 前缀唯一化。
"""

SOURCE_AREA_OBS = "source_area_obs"
TARGET_AREA_OBS = "target_area_obs"
