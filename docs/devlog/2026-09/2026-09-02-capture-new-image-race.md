# 2026-09-02 issue #1282：test_capture_returns_new_image 并行下偶发失败修复

## 问题核实（真问题，根因与 issue 描述不同）

`uv run pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`（及单文件 `-n 8`，
本仓 addopts 默认 8 workers）偶发失败：

```
E  assert Path(path).name.startswith("00_")
E   +  where '' = WindowsPath('.').name      ← capture_task_card 返回 ""
```

issue 归因"VmClient timeout=2.0 超时过紧"**不成立**：插桩复现（6 个烧核进程模拟
并行 + 40 轮循环）稳定复现 8/40 失败，抓到的判定数据显示——`SUCCESS` 回执收到、
新图确实落盘，但**新图 mtime 反而比参考图小 200ns**：

```
before_mtime=1788334810.601129      ← stale 图 mtime
latest_mtime=1788334810.6011288     ← 本次新拍图 mtime，反向小 200ns
```

根因：`_wait_for_new_image` 用严格 `st_mtime > before_mtime` 判定"出现新图"。
Windows 文件时间戳粒度/时钟偏斜（`time.time()` 与 NTFS mtime 时钟相差 ~0.5ms）下，
后写入文件 mtime 可能 ≤ 参考图 mtime，200ns 反向差使 3s 轮询永不命中 → 超时返回 ""。
放宽超时治不了：等再久 mtime 也不会变。

## 改动

- `src/embodied_agent/vision/vm/client.py` `_wait_for_new_image`：判定从 mtime 严格
  比较改为**名字差异**（目录按名字最新的文件 ≠ 参考图）。拍照文件名
  `00_YYYYMMDDhhmmssXXXX.jpeg` 时间编码且单调递增（秒级 stamp 递增、同秒内 100µs
  级 suffix 递增、撞名 while 循环自增），名字即时序，不受 mtime 平手/反序影响。
  `before` 仍是发命令前的 `_latest_image()` 锚点不变；`capture_task_card` 对外
  契约（超时返回 ""、防悬空旧图 #1026、无新图落盘超时）原样保留。
- `tests/embodied_agent/vision/vm/test_vm_client.py`：新增确定性回归用例
  `test_capture_returns_new_image_mtime_inverted`——把 stale 图 mtime 用 `os.utime`
  拨到未来 1 小时，确定性构造"新图 mtime ≤ 参考图"，断言仍返回本次新图（走公开
  接口 `capture_task_card`，不碰私有方法）。反向验证：旧 mtime 逻辑下该用例必红，
  新逻辑下首轮轮询即命中。

## 测试

- 单跑 `test_vm_client.py`：11 passed（含新用例）。
- `-n 8` 连跑 6 轮：11 passed × 6，0 失败（修复前复现条件 8/40 失败）。
- `tests/embodied_agent/vision/` 全量：290 passed。
- CI 等效全量 `pytest tests/embodied_agent/ tests/robot_protocol/ -n 4`：1844 passed,
  17 skipped。
- `ruff format --check` + `ruff check`（CI 全 scope）：通过。

## 遗留

无。issue #1059（speech 侧）与本次无关，未动。
