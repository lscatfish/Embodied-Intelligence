# 2026-09-01 issue1129：清理 #590 已退役 place_anchor_z 的两处测试 fake 残留

## 背景

issue #1129（全仓静态扫描 T05-vision 分块）发现 `place_anchor_z` 在 #590 全局相机模型重构
（commit 608d1655）中随层模型一并从生产移除，但两处测试 fake 各自残留一份复刻，全仓零调用方。
复查子代理判定属实（低危），建议最小改动删除。

## 核实

- 全仓 `grep -rn "place_anchor_z" --include=*.py`：仅两处定义，零调用；生产 `OpenCVDetectBackend`
  现行协议已无该方法（高度语义收敛至 `slot_floor_touch_z` / 逐检测估高）。
- 两处残留签名已漂移（`test_measure_placement.py` 返回 `0.244` 带类型标注 vs
  `test_mapping_single_station.py` 返回 `0.24`），坐实契约残骸。
- 额外排查两个 fake 无同类死方法：`detect_with_evidence` 仍为现行生产协议方法
  （`service.py` 消费），非残留；无 `layer`/`purpose` 旧语义残留。

## 变更

- `tests/embodied_agent/vision/test_measure_placement.py`：删除
  `_ScriptedMeasureBackend.place_anchor_z`
- `tests/embodied_agent/agent/test_mapping_single_station.py`：删除
  `FakeMultiColorBackend.place_anchor_z`

## 验证

- 受影响测试 14 个全部通过（test_measure_placement 11 + test_mapping_single_station 3）。
- `ruff check` 通过；全仓再无 `place_anchor_z` 引用。

## 遗留

无。复盘项已记于 issue #1129：退役生产 API 的 PR 应顺带 `git grep` 全仓测试 fake 残留同批清理。
