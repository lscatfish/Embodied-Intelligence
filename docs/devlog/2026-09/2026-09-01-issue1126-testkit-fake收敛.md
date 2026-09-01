# 2026-09-01 issue1126：test_calibration_api 本地替身收敛 calibration_session_testkit

## 背景

issue #1126（全仓静态扫描）判定 `tests/embodied_agent/vision/test_calibration_api.py` 自建
`_FakeRobot`/`_FakeWaypoints` 与 `calibration_session_testkit.py` 同名替身逐行同构（同文件
已 sys.path.insert 导入该 testkit 的几何常量），违反「同一功能禁止重复实现」与
tests/AGENTS.md「共享替身收敛 testkit」纪律。

## 核实（发展历史）

- testkit 由 #682 批 1（27013134）专建，收敛了 test_homography_sweep/test_plane_session 的
  会话装配替身；#672 期 3 PR-A（c024b329）再把 sweep 场景几何收敛进 testkit 并改了
  test_calibration_api.py（100 行）——常量侧已收敛，本地 `_FakeRobot`/`_FakeWaypoints`
  被保留至今，属同一收敛的遗漏残留。
- 实测两处差异均处于休眠窗口：REST 全链路（homography/plane 路由 + 会话服务 + 真实
  MotionManager）只消费 `robot.get_pose/move_to` 与 `waypoints.get/list_all`，从不调用
  `robot.goto_waypoint`（该路径只在任务级 motion flow 使用）；缺省位姿差异由测试侧显式
  传 `pose=SWEEP_ANCHOR_POSE` 抹平。当前无活跃行为错误。
- plane 服务 `_find_observation_waypoint` 的 `list_all` 调用在生产侧有 `hasattr` 守卫，
  本地旧替身无 `list_all` → 走短路；收敛后 testkit `FakeWaypoints` 带 `list_all`，但
  SWEEP_WAYPOINTS 中无点位落在 `flange_pose()`（reference_pose）的 1mm/1° 容差内 →
  仍返回 None 走 TARGET_AREA_OBS 兜底，行为等价（plane REST 测试已实证）。

## 变更

`tests/embodied_agent/vision/test_calibration_api.py`：
- 删除本地 `_FakeRobot`/`_FakeWaypoints`，改 import testkit `FakeRobot`/`FakeWaypoints`；
  夹具用 `FakeRobot(pose=SWEEP_ANCHOR_POSE)` + `FakeWaypoints(mapping=SWEEP_WAYPOINTS)`
  （与 test_homography_sweep.py 同式，list_all 为无害超集）。
- 顺带清理同一收敛残留的四个死别名：`_SWEEP_OBS`/`_SOURCE_OBS`（早已无人引用）、
  `_ANCHOR_POSE`/`_WAYPOINTS`（删替身后成死码），及随之不再使用的 `SOURCE_OBS`/`SWEEP_OBS` import。

## 验证

- test_calibration_api.py 21 用例通过；calibration 域 + vision 全目录 + 标定相关 gui 契约
  （frontend_contract/route_contract/step_payload）共 648 用例全部通过。
- ruff check 通过。

## 遗留

- testkit `FakeRobot.goto_waypoint` 走模块级缺省映射（plane 语义）、不随注入 mapping——既有
  休眠面（T03 记录），全标定测试无调用路径；未来若出现消费 goto_waypoint 且依赖 SWEEP 观察位的
  测试路径，应在 testkit 侧演进（可注入 mapping），不在本票扩面。
