# 2026-08-27 架构重构 #935：gui/api placement_* 前缀对收编 placement/ 域子包

## 新增/变更功能点

纯位置迁移（issue #935，母票：agent 模块目录收编与去重）：`gui/api/` 平铺 16 路由
adapter 中的 `placement_correction.py` 与 `placement_compensation.py`（共享
`placement_` 前缀、与生产侧 `calibration/placement/`、`calibration/compensation/`
域子包一一对应）收编为 `gui/api/placement/` 域子包，16 文件平铺减 2，gui/api 放置域
与 calibration 域结构对齐。

目录树 before/after：

```
before                                  after
gui/api/                                gui/api/
  placement_correction.py (151 行)        placement/
  placement_compensation.py (116 行)        __init__.py      # 零转发层
                                            correction.py    # 原 placement_correction.py 原样
                                            compensation.py  # 原 placement_compensation.py 原样
```

- 两个路由文件 `git mv` 迁移，内容零改动；REST 契约零变化（路由路径由
  `APIRouter(prefix=...)` 决定，`/api/placement-correction`、
  `/api/placement-compensation` 不变，前后端零改动）。
- `placement/__init__.py` 零 re-export（零转发层）。
- import 更新四处：`api/router.py` 两条；`tests/embodied_agent/gui/payloads.py`
  三符号一条；`test_placement_correction_routes.py`、
  `test_placement_compensation_routes.py` 各一条。
- `gui/AGENTS.md` 结构地图 `api/` 行领域清单措辞同步
  （`placement_correction、placement_compensation` → `placement（correction/compensation）`）。

## 测试结果

- `uv run ruff format src/ tests/`：427 files left unchanged
- `uv run ruff check src/ tests/`：All checks passed
- `uv run pytest tests/embodied_agent/gui/ -v`：317 passed（17.84s）
- `uv run pytest tests/ -v`（全量）：2044 passed, 21 skipped（142.88s）
- 残留扫描 `grep -rn "gui.api.placement_correction\|gui.api.placement_compensation"
  src/ tests/ tools/`：零残留（grep 无命中）

## 遗留问题/下一步

无。motion/motion_control 同前缀但语义正交，母票已明确排除收编。
