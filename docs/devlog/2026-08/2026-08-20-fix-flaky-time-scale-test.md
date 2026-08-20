# 2026-08-20 修复 time_scale 时长测试在 CI 高负载下的 flaky（无关联 issue，纯测试稳定性）

## 背景

`tests/simulator/test_motion_executor.py::test_time_scale_speeds_up_wall_duration` 在 CI
高负载下偶发失败：断言 `d10 < d1 / 2`（10x 加速后墙钟明显快于 1x）被摊薄到临界
（CI 失败值 d1=2.379, d10=1.234，仅差 0.04s）。

根因：测试构造用默认 `step_hz=20.0`，该段运动 sim 时长 ≈1.65s → 插值 steps≈33。每步的
插值/碰撞计算开销（slerp、move_flange、`check_motion_collision`）与 `time_scale` **无关**，
慢 CI 机器上总计算开销 C≈1.1~1.6s；而 1x 等待 ≈1.65s、10x 等待 ≈0.165s——计算开销淹没
了 10x 的等待收益，比值被摊薄到临界。`time_scale` 只压缩墙钟
（`wall_duration = sim_duration / time_scale`），`step_hz` 只决定插值步数
（`steps = ceil(sim_duration * step_hz)`），两者正交，故降低步数不改变被测量的语义。

## 修法（不降低断言敏感度）

- `tests/simulator/test_motion_executor.py` `test_time_scale_speeds_up_wall_duration`：
  构造处两个 scale（1.0 / 10.0）都传 `step_hz=5.0`，steps 从 ≈33 降到 ≈9，计算开销显著
  下降，1x 等待 1.65s 重新主导，等待压缩可测量且可复现。
- docstring 补充使用较小 step_hz 的原因（减小步进计算开销对墙钟测量的污染，让 time_scale
  的等待压缩可测量）。
- 断言保持不变（`d1 >= 0.6` 与 `d10 < d1 / 2`），未放宽阈值、未降低敏感度。
- 生产代码 `src/simulator/motion/motion_executor.py` 零改动（`step_hz` 本就是构造参数）。

## 测试结果

- 目标用例本机实测（step_hz=5.0）：d1≈1.55s、d10≈0.22s，断言余量充足（d1/2≈0.78 vs 0.22）。
- 目标用例连续 10 次连跑全绿（10/10 passed）。
- `uv run pytest tests/simulator/test_motion_executor.py -v`：9 passed。
- `uv run pytest tests/simulator/ -q`：271 passed。
- `uv run ruff check src/ tests/`：All checks passed；`uv run ruff format src/ tests/`：349 files left unchanged。
- 单测试耗时 ≈1.8s（<5s 纪律满足）。

## 遗留问题

无。CI 高负载下若仍偶发，可再适当减小 step_hz（如 4.0/3.0），但断言保持不变；本机
10 次连跑稳定，维持 5.0。
