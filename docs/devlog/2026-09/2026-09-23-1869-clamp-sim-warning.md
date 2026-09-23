# 2026-09-23 #1869 钳制截停一律落 sim WARNING 日志

## 变更

- `src/simulator/net/robot_server.py` `_motion_outcome_to_response`：碰撞钳制截停（clamped）原仅
  「超 CollisionLimits 阈值」才写 sim 日志，未超限的截停无声无息——协议按 ADR 0019 决策 5
  回 OK，调用方无法区分到位与截停（#1869 静默错档根因之一）。现改为**所有 clamped 一律
  WARNING**，日志含双方实体/穿透/法向力/是否超限/截停位/仿真时间，并注明「协议按到位语义
  回 OK」。协议回执零改动（仍 OK，红线不动）。

## 测试

- 新增 `test_clamp_within_limits_also_logged`：默认阈值下侧向撞方块（over_limit=False）断言
  WARNING 含「钳制截停/双方实体/截停位/超限=False」，move 仍回 OK 且法兰未到位。
- `uv run pytest tests/simulator -q`：734 passed。

## 遗留

- #1869 建议的标定侧交叉校验（触摸确认前 GETPOSE 比对目标位姿）未做；现网标定链路均为
  旁路记录或三段式就位 + z 窗口校验，无活跃触发路径，留作新链路红线。
