# 2026-08-24 fix(compensation): board_anchor 未建档框角槽（None）启动加载崩溃

对应 issue：[#849](https://github.com/lscatfish/Embodied-Intelligence/issues/849)

## 问题

`uv run embodied-agent serve` 启动即崩：`ExperienceState.from_payload` 对 `board_anchor`
槽的 `frame_angle_deg` 无条件 `float()`，而 `SlotObservation.frame_angle_deg` 类型本就是
`float | None`（`board/pose.py` docstring：「未建档为 None」）。写入端 `to_payload`
把未建档槽落成 `null`，读取端读到 null 即 `TypeError`——往返不对称，#273（b844bd3f）引入，
存档出现未建档槽前一直休眠。本机 `experience.json` 的 T_BLUE/T_PURPLE 即此状态。

## 修复

- `compensation/store.py` `from_payload`：`frame_angle_deg` 为 null 时透传 None，否则照旧 `float()`。
  下游消费方全查证过：`board/pose.py`（apply_slot / M 估计）与 `compensation/session.py`
  的锚点框角消费全部已有 `is not None` 守卫，None 语义闭环，单点修复安全。
- `tests/embodied_agent/calibration/test_compensation_store.py`：新增
  `TestBoardAnchor::test_anchor_round_trip_with_unarchived_frame_angle`——含 None 框角槽的
  save/load round-trip 保真（复现原崩溃路径，断言往返等价且 None 保留）。
- 另用本机真实损坏存档（`experience.json.disabled`）经修复代码加载验证：6 槽锚点完整恢复，
  T_BLUE 框角 None 保真。

## 测试结果

- `uv run pytest tests/embodied_agent/calibration/test_compensation_store.py -v`：18 passed
- `uv run pytest tests/ -v`：全量通过（见 PR）
- `uv run ruff format/check` 触达文件：干净

## 遗留 / 备注

- 现场数据处置：主仓库 `runtime_config/calibration/placement_compensation/experience.json`
  已改名 `experience.json.disabled`（另有 `experience.json.bak-20260824` 备份）作临时解围；
  本修复合入后可把 `.disabled` 改回原名，已学习的补偿经验（含未建档槽锚点）即可无损恢复。
