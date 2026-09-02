# 2026-09-02 修正象限断言失败消息标签镜像（issue #1141）

## 改动点

`tests/simulator/render_testkit.py` 的 `assert_card_quadrant_orientation` 四条失败消息中「局部 (±X,±Y)」象限标签与真实象限映射相比 X 符号整体镜像（red 实为 (-X,+Y) 却写 (+X,+Y)，其余三条同理），Y 符号正确。断言逻辑本身无误（与 `card_quadrant_pixels` 投影 offsets 一致），仅失败文案误导排障——左右 UV 镜像故障时标签与采样值恰好自洽，会把调查方向从渲染链路带偏到几何/摆位侧。

修复（#1141）：

- 四象限中心偏移自 `card_quadrant_pixels` 内部字面量提为模块级常量 `CARD_QUADRANT_OFFSETS`（唯一数据源）；
- 失败消息的象限符号由该常量派生（`+`/`-` 按 dx/dy 符号生成），消除消息文案与 offsets 两份字面量各自漂移的可能；
- 采样像素坐标 `(ui,vi)` 随失败消息给出（对齐 native 闸 `test_native_gate.py::_assert_quadrants` 的形态）；
- 断言逻辑、margin（40.0）、投影 oracle、fixture 排布均不动；`card_quadrant_pixels` 签名与返回结构不变（唯一外部消费方 `test_webgl_renderer.py::card_center_pixel` 只取 `.values()`，零影响）。

## 测试结果

- `uv run ruff format tests/simulator/render_testkit.py` + `uv run ruff check src/ tests/`：通过；
- `uv run pytest tests/simulator -v -k "orientation or quadrant or render"`：163 passed（含 WebGL raster/pathtrace 方向锁、OptiX 契约等 GPU 用例）。

## 遗留问题

无。
