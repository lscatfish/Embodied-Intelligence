"""simulator 测试数据单一事实来源（#576 手法，issue #607）。

仿真世界无航点概念：下列航点名是 building 侧 embodied_agent.robot.waypoint
生产常量值的仿真镜像（保真对齐用），受依赖方向约束（simulator 不依赖
embodied_agent）不做 import，改名时人工对齐。

命名说明：不沿用 agent 侧的 `testkit_data` 名（tests/AGENTS.md 的 step_testkit
先例）——tests/ 是扁平 sys.path（非包），与 tests/embodied_agent/agent/testkit_data.py
同名会被 pytest 全量收集时后者遮蔽（裸模块按收集序取先者），故加 `sim_` 前缀唯一化。
"""

SOURCE_AREA_OBS = "source_area_obs"
TARGET_AREA_OBS = "target_area_obs"
