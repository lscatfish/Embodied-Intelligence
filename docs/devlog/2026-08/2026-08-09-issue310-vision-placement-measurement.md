# 2026-08-09 VisionService 收编落槽测量（issue #310）

## 背景（母票 #297 候选 2，P0）

放置自动补偿的学习复检长期在 `PlacementCompensationService` 里手搓一段检测/排除/容差逻辑：

- 复检只拍单帧，没有双帧复核，单帧漏检会把真实落点误判为未放置；
- 同色排除靠本会话自己维护 `_session_placed` 并写一个 20 mm 循环，与 `VisionService` 的世界状态排除逻辑重复；
- `confirm_placed` 在 OpenCV 路径下已经升级成「块落预期槽位」判断，但补偿会话没有复用该能力，而是另起炉灶；
- 构造签名还保留 `vm`/`backend` 参数与「未注入 vision 时自建 WorldState+VisionService」的死分支，增加测试与理解成本。

issue #310 的目标是把「落槽测量」收编为 `VisionService` 的公开高阶能力，让生产放置确认与补偿学习共用同一测量，同时把同色排除状态与排除算法解耦（状态归会话，算法归 VisionService）。

## 本次修改了哪些文件

源码：

- `src/embodied_agent/vision/service.py`
- `src/embodied_agent/calibration/compensation_session.py`
- `src/embodied_agent/cli.py`

测试：

- `tests/vision/test_measure_placement.py`（新增，11 个 interface 测试）
- `tests/agent/test_compensation_session.py`（双 fake 收敛为单 FakeVision，新增超容差与证据缺失消费测试）

文档：

- `AGENTS.md`
- `docs/design/03-vision.md`
- 本日志：`docs/devlog/2026-08/2026-08-09-issue310-vision-placement-measurement.md`

## 新增/变更的功能点

### VisionService 公开 `measure_placement`

`src/embodied_agent/vision/service.py` 新增：

```python
@dataclass(frozen=True)
class PlacementMeasurement:
    measured: VisionObject | None
    distance_m: float | None
    image_path: str | None
    failure: Literal["not_detected", "out_of_tolerance"] | None

async def measure_placement(
    self, block_color, capture_pose, *, waypoint, expected_xy
) -> PlacementMeasurement: ...
```

- **块顶层用途固定为 `PURPOSE_TRAY_BLOCK_TOP`**：检测的是槽内物块顶面，不是托盘底板。
- **统一双帧复核（issue #193）**：连续拍两帧；第一帧空检不立即判失败，第二帧仍空才返回 `failure="not_detected"`。
- **最近点 + 槽位容差**：检出时取离 `expected_xy` 最近的块，距离 ≤ `_CONFIRM_SLOT_TOLERANCE_M`（20 mm）判为在槽，超过判为 `out_of_tolerance`。
- **OpenCV 专属**：VM 后端无块顶层用途层，直接调用抛 `RuntimeError`。

### `confirm_placed` 消费 `measure_placement`

OpenCV 后端且调用方提供 `block_color` 与 `expected_xy` 时，`confirm_placed` 直接返回 `measure_placement(...).failure is None`：

- 在槽 → `True`；
- 未检出或偏离期望槽位 → `False`；
- bool 语义对旧调用方保持不变。

VM 后端或未提供块色/期望位姿时维持旧口径：托盘色消失/遮挡为成功，仍清晰可见为失败。

### `find_tray_detailed` 新增 `exclude_near`

```python
async def find_tray_detailed(
    self, color, capture_pose, *, waypoint, layer=None, purpose=None, exclude_near=None
) -> VisionSelectionResult: ...
```

- `exclude_near` 与世界状态 `placed_positions` 走同一条 20 mm 就近排除（`DISAMBIGUATE_THRESHOLD_M`）。
- 补偿会话传入 `self._session_placed`，状态归会话，排除算法归 VisionService。
- 排除原因统一为 `near_placed_object`，不再区分是世界状态还是调用方传入的点。

### 补偿会话构造收编与死分支清理

`PlacementCompensationService.__init__`：

- 删除 `vm`/`backend` 参数；
- 删除「未注入 vision 时自建 `WorldState` + `VisionService`」的死分支；
- `vision` 必传，本服务只通过 `VisionService` 高阶 seam 消费视觉能力。

会话内部：

- 删除 `self._world` 及 `confirm_reset` 中的 `world.reset`、`_place_one` 中的 `mark_placed`；
- 删除手搓的 20 mm 排除循环与 `_select_nearest` / `RECHECK_TOLERANCE_M`；
- 复检改为 `self._vision.measure_placement(...)`，并在亮灯包裹内完成；
- 新增证据缺失显式失败 `fail_code="recheck_evidence_missing"`：测量成功但后端未返回图片路径时不再静默放行。

## 行为变化

### 学习路径复检升双帧

补偿学习复检现在走 `measure_placement` 的双帧复核。原来单帧空检即失败的样本，现在第二帧检出在容差内即可正常入账，降低误判。

### 失败文案细化

复检失败时，前端/日志现在能区分：

- `failure == "not_detected"` →「双帧皆空」；
- `failure == "out_of_tolerance"` →「落点偏离期望槽位 X mm」。

### 新增证据缺失显式失败

`measure_placement` 在槽但 `image_path is None` 时，补偿会话报 `recheck_evidence_missing` 失败。人工在场场景下不静默放行，方便排查后端/OpenCV 拍照异常。

### CLI 构造同步简化

`src/embodied_agent/cli.py` 实例化 `PlacementCompensationService` 时不再传 `vm=` / `backend=`。

## 测试结果

- 全量：`uv run pytest tests/ -q` → `1303 passed, 2 skipped`（含 `tests/replay` e2e）。
- `uv run ruff check src/ tests/`：通过。
- `uv run ruff format --check src/ tests/`：通过。

新增测试覆盖：

- `tests/vision/test_measure_placement.py`：容差/最近点/双帧复核/`not_detected`/非 OpenCV 显式报错/`confirm_placed` 收编/`exclude_near`，共 11 个 interface 测试。
- `tests/agent/test_compensation_session.py`：双 fake 收敛为单 `FakeVision`（复检物理闭环迁入 VisionService），新增超容差与证据缺失两个消费测试。

## 明确边界（issue #310 未触碰）

- 首页任务图片展示契约不变（issue #294）：`measure_placement` 仅在已设置 `task_image_stage` 时发布证据帧；补偿会话未设置 stage，因此不会向首页推送。
- 板位姿跟随对 `WorldState` 的半同步归属仍为 #311 范围，本票只把落槽测量与排除算法收编进 `VisionService`。
- 补偿经验状态管家的设计（issue #308）未改，本票只消费 `vision` 高阶接口。
