# place_verify / 放置后复检测量工具

- **创建时间**：2026-08-05
- **贡献人**：lscatfish
- **关联 issue**：#258

## 概述

`place_verify` 是执行端误差量化工具：机械臂自动往返「抓块 → 放托盘槽 → 复检 → 抓回 → 放源区 → 复检」，每轮产生一个**槽内放置**样本与一个**空区放置**样本，按方向分组统计放置偏差。

本工具是“依赖规则翻转后”`tools/` 目录下的首个测量形态工具：复用 `src/embodied_agent/` 的检测、单应目录、task2 运动边界、放置校正等公共能力；`src/` 与配置文件零改动，工具本身独立成包。

## 文件结构

```
tools/place_verify/
├── __init__.py
├── main.py              # argparse CLI + 组合根装配（RobotService / OpenCVDetectBackend / Task2Motion / ΔT_mean provider）
├── verify_session.py    # PlaceVerifySessionService：往返循环、复检采样、失败处理、落盘
├── analysis.py          # 纯计算：PlaceSample + 分组统计 + report.txt 渲染，零 I/O
├── tests/
│   ├── test_analysis.py # 纯计算测试
│   └── test_session.py  # 组合根 fake 测试
└── README.md
```

## 功能清单

- **往返循环复检**：每轮 `target_area_obs` 现测托盘框中心（托盘底板层）→ `source_area_obs` 检测块 → 源区抓块 → 放槽（槽内物块顶层 `anchor_z` + ΔT_mean 生效值）→ 回 target 块+框同帧复检（槽内物块顶层解算）→ 从槽抓回 → 放源区（首轮实测原始位，固定）→ 回 source 复检。
- **双测量口径 = 生产口径**：task2 三段抓放挡位（`MotionConfigurationRepository` 快照）、亮灯拍照、观察位门槛 Z±5mm/旋转±1°（backend 内部）、ΔT_mean 生效值（`PlacementCorrectionStore` + 三类标定指纹绑定，每次放置现算）。
- **双保险交互**：
  1. 启动前打印目标位清单（槽位/源区目标、Z、task2 挡位、ΔT_mean、轮数等），等回车确认后才动臂。
  2. 第一轮在每次下降/释放前回车确认，之后自动运行。
- **失败停止语义**：复检未检出块 / 抓放失败 / 位姿门槛拒绝 → 当轮标记为 `failed` 样本（含原因与已知指令），循环停止，已采样本与报告照常落盘，等待人工处理；不自动重试。
- **数据落盘**：`data/place_verify/<时间戳>/` 下生成：
  - `samples.json`：meta + 逐样本（轮次/方向/颜色/指令/实测/偏差向量/yaw 差/块-框相对偏差/位姿/照片/状态）。
  - `report.txt`：按槽内/空区分组统计（n、均值向量、均值模、标准差、最大模、yaw 差、逐轮明细、判定树提示）。
  - 每轮每方向复检 JPEG，如 `r01_into_tray.jpeg`、`r01_onto_source.jpeg`。
- **判定树**：
  - 槽内 ≈ 空区 → 吸盘/释放通用扰动；
  - 槽内 ≫ 空区 → 框壁交互；
  - 均值向量显著非零 → 系统偏置，可通过补偿参数调整；均值 ≈ 0 但散布大 → 随机扰动。

## 用法

在仓库根目录运行，需机械臂 + VisionMaster 在线：

```powershell
uv run python tools/place_verify/main.py --block-color RED --tray-color BLUE [--rounds 10] [--output-root data/place_verify]
```

- `--block-color` / `--tray-color`：必填，被测块颜色与托盘框颜色，中英文均可（如 `红` / `RED`）。
- `--rounds`：往返轮数，默认 `10`；一轮 = 一次放槽 + 一次放源区 = 2 个样本。
- `--output-root`：输出根目录，默认 `data/place_verify`。

运行时会先打印目标位清单并要求回车确认；第一轮每次下降/释放前也会暂停等回车。按 `Ctrl+C` 可中止。

## 测试

```powershell
# 本工具测试
uv run pytest tools/place_verify/tests -q
# → 23 passed

# 全量回归
uv run pytest tests/ -q
# → 996 passed, 8 skipped
```
