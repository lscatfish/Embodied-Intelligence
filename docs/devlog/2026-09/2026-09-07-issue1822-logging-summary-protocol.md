# 2026-09-07 日志摘要协议化：`__log_summary__` 显式协议 + 恢复 inspect_source_origin 结构化日志（issue #1822）

## 背景

工包C（#1813）施工遗留：`logging_utils._fmt_value` 的 PickTarget 摘要启发式
（`hasattr(v, "angle_deg") and hasattr(v, "capture_pose")`）与 `OriginReference`
规格字段撞车——OriginReference 同有这两个字段但无 `x/y/z`，摘要格式化抛
`AttributeError`。若给 `inspect_source_origin` 挂 `@logged`，成功调用返回后打结果
日志即崩，成功变异常。因此现状靠 service.py 注释绕行（不加装饰器），该方法的
调用/结果/异常完全无结构化日志（工包C 交付报告偏离清单记账）。

## 变更点

- `logging_utils.py`：`_fmt_value` 三条鸭子类型启发式（to_command_args / angle_deg
  +capture_pose / camera_x 或 x+color）整体删除，改为显式协议 `LogSummary`
  （`@runtime_checkable`，契约方法 `__log_summary__()`）；未实现协议的类型回退
  repr 截断兜底。`camera_x` 本已无人使用（死分支），随启发式一并退场。
- 各业务类型自实现 `__log_summary__`，格式与旧启发式逐字一致（`test_logging.py`
  既有三个格式断言原样通过即锁住）：
  - `robot_protocol/pose.py::RobotPose`：`(x,y,z q=…)` 坐标+四元数。
  - `robot/placement/math.py::PickTarget`：`Type(x,y,z @angle)`。
  - `vision/models.py::VisionObject`（覆盖 BlockObject/TrayObject）：`Type(color x,y @angle)`。
  - `vision/surface_geometry.py::OriginReference`（冻结 dataclass）：颜色/原位中心/
    规范角 + 基准帧与指纹前缀（证据可追溯）。
  - `vision/opencv/origin_inspection.py::OriginInspection`/`CarriedInspection`
    （冻结 dataclass）：四态/携带判定 + 证据帧。
- `vision/service.py`：`inspect_source_origin` 恢复 `@logged("vision")`，删除
  「不加 @logged」的绕行注释——issue #1822 的偏离账销账。
- 测试：`tests/embodied_agent/infra/test_logging.py` 新增 `OriginReference`（曾崩溃）
  与 `OriginInspection` 结果摘要两例回归（走装饰器公开面，不碰私有 `_fmt_value`）。
- 文档：`src/embodied_agent/AGENTS.md` logging_utils 条目补 `__log_summary__` 协议；
  `vision/AGENTS.md` 删 inspect_source_origin 不挂 @logged 的旧口径。

## 测试结果

- `test_logging.py` + `test_origin_inspection.py` + `test_surface_service.py`：57 通过。
- infra + vision + robot_client/robot_service + robot_protocol 全量：597 通过。
- `ruff format` + `ruff check`（改动文件）：通过。

## 遗留

- 无。历史注释/文档（service.py 绕行注释、vision/AGENTS.md 旧口径）已同步删除；
  issue #1822 待关。
