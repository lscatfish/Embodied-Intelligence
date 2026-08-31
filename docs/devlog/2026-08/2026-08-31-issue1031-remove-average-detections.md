# 2026-08-31 issue #1031：删除生产零引用的 average_detections 死代码及背书测试

## 变更点

- `src/embodied_agent/vision/models.py`：删除模块级 `average_detections`——全仓仅测试引用、生产链路（VisionService/两后端）零调用的死代码；且对规范角 `[-45°,45°)` 直接算术平均，在 ±45° 回绕处数学错误（+44.9 与 −44.9 代表同一物理朝向，平均却得 0°）。规范角均值的唯一正确实现是 `robot_protocol/placement_math.mean_frame_angle_deg`（4θ 圆平均）。
- `tests/embodied_agent/agent/test_core_modules.py`：按「测试与模块同生共死」删除两个背书测试（`test_average_detections`/`test_average_empty`）及 import 行——`VisionObject` 仅被被删测试使用，整行删除避免未使用 import（与票面「保留 VisionObject」建议的偏差，grep 实证）。

## 测试结果

- `ruff check` + `ruff format --check` 通过。
- `test_core_modules.py`：34/34 通过；`tests/embodied_agent/vision/`：270/270 通过。
- 全量：2182 通过 / 21 跳过 / 2 失败（`e2e/test_assembly_smoke.py` GPU 渲染冒烟测试，本机无对应服务的环境性失败，与本次改动无关）。

## 遗留

- 无生产调用方受影响。未来若确需「多次检测取平均降噪」，按复查建议在 VisionService 上新增方法：x/y 算术平均、angle 复用 `placement_math.mean_frame_angle_deg`，不新写角度数学。
