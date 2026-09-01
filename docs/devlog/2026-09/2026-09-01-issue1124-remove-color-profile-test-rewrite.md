# 2026-09-01 issue1124：remove 失效测试改写——真锁「颜色档案不受影响」契约

## 背景

issue #1124（全仓静态扫描 T05-vision 分块）发现 `tests/embodied_agent/vision/test_backend_color_profile.py`
的 `test_remove_invalidates_color_profile_cache` 与相邻 `test_reload_refreshes_color_profile`
逐行重复（同样写盘空 JSON → `store.reload("wp1")` → 断言 2 检出），全程从未调用
`backend.remove()`，其 docstring「remove(waypoint) 同步丢弃颜色档案缓存」与现行 API 语义
正好相反。复查子代理判定属实（中），给出两方向：删除重复体 或 改写为真锁现行契约（更有价值）。

## 核实（发展历史）

- `git show 608d1655^`（#590 之前）实证：该测试当时调用 `backend.remove("wp1")`
  （旧 remove 带 waypoint，确实连带清理颜色档案），锁的是真实 remove 路径。
- #590（608d1655）把 `remove` 改为无参「模型整体失效」并明确「颜色档案不受影响」
  （`opencv/backend.py` remove docstring），本测试被静默改成调 `store.reload("wp1")` 维持绿色——
  remove×颜色档案的真实契约自此零测试锁定，测试名与 docstring 停留在旧语义。
- 现行机制确认：`detect_sync` 只经 `DetectionService`（detector + ColorProfileStore）检测，
  不触碰 `_stored` 相机模型；`remove()` 仅置 `_stored = None`——两者解耦。

## 变更

`tests/embodied_agent/vision/test_backend_color_profile.py`：
- 删除与 reload 测试逐行重复的旧 `test_remove_invalidates_color_profile_cache`。
- 改写为 `test_remove_keeps_color_profile_cache`：真正调用 `backend.remove()` 后断言
  `detect_sync` 仍走档案检出 1（而非回退默认 2），docstring 改为正向语义，锁住 #590
  定稿的「颜色档案不受影响」——若未来 remove 恢复连带清档，本测试立即变红。

## 验证

- 本文件 8 个用例全部通过；vision 块 270 个用例全部通过。
- ruff check / format 通过。

## 遗留

无。同族 #1125（test_backend_protocol FakeBackend 锁 #590 前契约）已由 PR #1191 修复；
#1126~#1131 在各自复查中处理。
