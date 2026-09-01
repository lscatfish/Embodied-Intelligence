# 2026-09-01 issue1125：test_backend_protocol 的 FakeBackend 契约同步 + 签名锁

## 背景

issue #1125（全仓静态扫描 T05-vision 分块）发现 `tests/embodied_agent/vision/test_backend_protocol.py`
的 FakeBackend 锁的是 #590 之前的旧契约：`detect(..., *, layer=None)`（生产为 `plane`）、
`reload(waypoint)/remove(waypoint)`（生产为无参）。`runtime_checkable` Protocol 的 isinstance
只检查方法名存在、不校验签名，故 fake 契约错误既不报错也不锁定真实契约——该文件作为
「DetectBackend Protocol 骨架锁」名存实亡。复查子代理判定属实（低危）。

## 核实（发展历史）

- git log --follow 实证：fake 诞生时（a802ba75）与生产 `detect(color, waypoint)` 同签名；
  批次①（ad0f9ec2）生产升格 `detect(..., *, layer)` + `reload(waypoint)/remove(waypoint)`，
  fake 同步忠实。
- #590（commit 608d1655）把生产改为 `plane` 语义 + 无参 `reload()/remove()`，但该 commit
  stat 不含本测试文件——fake 自此漂移 3 处至今。
- 生产现行契约（backend.py）与两个真实 adapter（VmDetectAdapter / OpenCVDetectBackend）确认一致：
  `async detect(color, waypoint, capture_pose, *, plane=None) -> list[VisionObject]`、
  `def reload() -> None`、`def remove() -> None`。service.py 275 行实调 `detect(..., plane=...)`、
  522/526 行实调 `reload()/remove()`。
- 全仓 grep：DetectBackend 的 isinstance/契约锁仅此文件；其余测试直用 concrete
  OpenCVDetectBackend（子类继承真实签名，无漂移风险）。

## 变更

`tests/embodied_agent/vision/test_backend_protocol.py` 的 `test_protocol_requires_detect_method`：

- FakeBackend 三处签名同步为现行契约（`plane`、无参 `reload/remove`、返回 `list[VisionObject]`），
  恢复可读规格/示例实现的定位。
- 补签名全等断言：对 detect/reload/remove 三方法逐一 `inspect.signature` 与生产协议比较。
  runtime_checkable 天然不查签名，此断言让 #590 式改名/改参回归立即变红。

## 验证

- 本文件 6 个用例全部通过；vision 块 270 个用例全部通过（44s）。
- ruff check / format 通过。
- 负向控制：把 `plane` 改回 `layer`、`reload` 加 `waypoint` 参数，签名锁均立即变红。

## 遗留

无。复盘项与 #1129 同源：退役/改名生产 API 的 PR 应顺带 `git grep` 全仓测试 fake 残留同批清理。
同族 issue #1124（test_backend_color_profile.py remove×reload 重复）仍开放，另行处理。
