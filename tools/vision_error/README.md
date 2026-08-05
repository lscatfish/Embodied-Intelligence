# vision_error — 视觉误差测量工具

- **创建时间**：2026-08-05
- **贡献人**：lscatfish

## 概述

视觉链路自一致性测量与离线重算工具：

- **issue #255**：视觉误差自一致性测量 + 离线重算 A/B 对比。
- **issue #257**：自 `src/embodied_agent/vision/` 迁移而来，是 `src/` 与 `tools/` 依赖规则翻转后首个迁入 `tools/` 的测量工具。

核心思路：色块固定不动，机械臂在观察平面内 XY 平移采样，同一色块世界坐标散差即视觉链路误差（无绝对真值）。

## 文件结构

```
tools/vision_error/
├── main.py              # argparse CLI 入口（measure / recompute 两条子命令）
├── error_analysis.py    # 纯计算分析核心：样本集 → 按色/按环带散差统计 → 报告
├── error_session.py     # VisionErrorSessionService：网格走位 → 六色同帧采样 → 落盘
├── error_recompute.py   # ErrorRecomputeService：离线重算 + SolveAlgorithm 算法注入点
└── tests/               # 三个测试文件（sys.path.insert 导入同包模块）
```

## 功能清单

- **自一致性测量**：GridShape 网格走位（默认 `grid3x3`、步长 25mm）+ 手调补点，每站位 CAPTURE 一次并六色同帧检测。
- **位姿门槛**：Z±1mm / 旋转±0.2°（比生产严），超限拒绝该站位样本。
- **落盘结构**：`data/vision_error/<时间戳>/` 下保存 `samples.json`、站位原图、`report.txt`。
- **离线重算**：对存盘会话用注入算法重新解算，输出 `report_<算法>.txt` 与 `report_compare.txt` 对比报告。
- **算法 A/B**：`SolveAlgorithm` 注入点，当前注册 `minarect`（生产 DetectionService PROFILE_THEN_DEFAULT）。

## 用法

**必须在仓库根目录下运行。**

### 视觉误差自一致性测量

现场调试用，需机械臂 + VisionMaster 在线：

```bash
uv run python tools/vision_error/main.py measure [--waypoint source_area_obs] [--shape grid3x3] [--step-mm 25] [--ring-bounds 0.333,0.667] [--min-samples 5] [--output-root data/vision_error]
```

网格走完后进入手调补点循环：jog 到位后回车拍照，输入 `q` 结束。

### 视觉误差离线重算

可离线消费 `data/vision_error/<时间戳>` 存盘会话：

```bash
uv run python tools/vision_error/main.py recompute data/vision_error/<时间戳> [--algorithm minarect] [--ring-bounds 0.333,0.667] [--min-samples 5]
```

`--algorithm` 可多次指定做 A/B 对比。

## 数据落盘说明

测量命令在 `data/vision_error/<时间戳>/` 生成：

- `samples.json`：所有站位位姿、每色样本世界坐标、掉色事件及预期像素。
- `report.txt`：按色/按环带散差统计报告（基于本次会话存盘样本）。
- 站位原图：按站位标签保存。

离线重算在同一目录追加：

- `report_<算法>.txt`：各算法单独报告。
- `report_compare.txt`：多算法对比报告。

## 测试

```bash
uv run pytest tools/vision_error/tests -q
```
